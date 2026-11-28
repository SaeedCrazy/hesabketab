"""سلامت فرایند (۰۱ §۶): زنده بودن و آمادگی.

- `GET /api/v1/system/health/live` و نام کوتاه probe آن `GET /healthz`: فقط زنده بودن فرایند؛ هیچ وابستگی بیرونی.
- `GET /api/v1/system/health/ready` و `GET /readyz`: پایگاه دادهٔ همین صفحه پاسخ می‌دهد و head اسکیما برابر head همین
  نسخهٔ برنامه است (صفحهٔ داده از `core.deployment_info`؛ صفحهٔ کنترل از `platform.alembic_version`). Valkey و تازگی
  نمای مسیریابی با آمدن آن‌ها در فاز ۱ افزوده می‌شوند.

هر دو فقط برای شبکهٔ داخلی‌اند و Caddy از بیرون می‌بندد. نام‌های کوتاه در OpenAPI نمی‌آیند (ADR 0002).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Literal, Protocol

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from hesabketab.kernel.http.errors import ErrorCode
from hesabketab.kernel.http.problem import PROBLEM_MEDIA_TYPE, Problem, problem_response
from hesabketab.kernel.modules import Plane

__all__ = ["DatabaseReadiness", "ReadinessProbe", "router"]

CheckState = Literal["ok", "unavailable", "missing", "mismatch", "unknown", "not_configured"]


class ReadinessProbe(Protocol):
    async def check(self) -> dict[str, CheckState]: ...


_SCHEMA_HEAD_SQL = {
    Plane.DATA: (
        "core.deployment_info",
        "SELECT schema_head FROM core.deployment_info",
    ),
    Plane.CONTROL: (
        "platform.alembic_version",
        "SELECT version_num FROM platform.alembic_version",
    ),
}


@dataclass(slots=True)
class DatabaseReadiness:
    engine: AsyncEngine
    plane: Plane
    expected_head: str | None
    timeout_s: float = 2.0

    async def check(self) -> dict[str, CheckState]:
        relation, head_sql = _SCHEMA_HEAD_SQL[self.plane]
        try:
            async with asyncio.timeout(self.timeout_s), self.engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
                present = (await conn.execute(text("SELECT to_regclass(:r)"), {"r": relation})).scalar_one()
                heads = (await conn.execute(text(head_sql))).scalars().all() if present is not None else []
                await conn.rollback()
        except (TimeoutError, OSError, SQLAlchemyError):
            return {"database": "unavailable", "schema": "unknown"}
        if not heads:
            schema: CheckState = "missing"
        elif self.expected_head is not None and heads == [self.expected_head]:
            schema = "ok"
        else:
            schema = "mismatch"
        return {"database": "ok", "schema": schema}


class Liveness(BaseModel):
    status: Literal["ok"] = "ok"


class Readiness(BaseModel):
    status: Literal["ready"] = "ready"
    plane: Plane
    checks: dict[str, CheckState]


router = APIRouter(tags=["system"])


async def _live() -> Liveness:
    return Liveness()


async def _ready(request: Request) -> Response:
    plane: Plane = request.app.state.hk_plane
    probe: ReadinessProbe | None = getattr(request.app.state, "hk_readiness", None)
    checks: dict[str, CheckState] = await probe.check() if probe is not None else {"database": "not_configured"}
    if all(state == "ok" for state in checks.values()):
        return JSONResponse(Readiness(plane=plane, checks=checks).model_dump(mode="json"))
    return problem_response(
        request, ErrorCode.SERVICE_NOT_READY, params={"checks": checks}, headers={"Retry-After": "5"}
    )


_NOT_READY = {503: {"model": Problem, "content": {PROBLEM_MEDIA_TYPE: {}}, "description": "Not ready"}}

router.add_api_route(
    "/api/v1/system/health/live", _live, methods=["GET"], operation_id="system_health_live", response_model=Liveness
)
router.add_api_route(
    "/api/v1/system/health/ready",
    _ready,
    methods=["GET"],
    operation_id="system_health_ready",
    response_model=Readiness,
    responses=_NOT_READY,  # type: ignore[arg-type]
)
router.add_api_route("/healthz", _live, methods=["GET"], include_in_schema=False)
router.add_api_route("/readyz", _ready, methods=["GET"], include_in_schema=False)
