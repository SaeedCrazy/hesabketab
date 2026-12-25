"""سلامت فرایند (۰۱ §۶): زنده بودن و آمادگی.

- `GET /api/v1/system/health/live` و نام کوتاه probe آن `GET /healthz`: فقط زنده بودن فرایند؛ هیچ وابستگی بیرونی.
- `GET /api/v1/system/health/ready` و `GET /readyz`: پایگاه دادهٔ همین صفحه پاسخ می‌دهد و head اسکیما برابر head همین
  نسخهٔ برنامه است (صفحهٔ داده از `core.deployment_info`؛ صفحهٔ کنترل از `platform.alembic_version`). `valkey` فقط وقتی
  پیکربندی شده گزارش می‌شود و قطعی آن فرایند را از مدار خارج نمی‌کند: برنامه بی آن هم درست کار می‌کند (۰۱ §۸ ردیف ۳) و
  بیرون رفتن همهٔ workerها با هم، کندی را به قطعی کامل تبدیل می‌کرد. `routing` نسخهٔ نمای مسیریابی همین فرایند است.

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
from hesabketab.kernel.http.state import HttpRuntime
from hesabketab.kernel.http.tenancy import ReportsRouting, RoutingHealth, tenant_router
from hesabketab.kernel.modules import Plane

__all__ = ["DatabaseReadiness", "ReadinessProbe", "router"]

CheckState = Literal["ok", "unavailable", "missing", "mismatch", "unknown", "not_configured", "stale"]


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

    async def _heads(self) -> list[str]:
        relation, head_sql = _SCHEMA_HEAD_SQL[self.plane]
        async with asyncio.timeout(self.timeout_s), self.engine.connect() as conn:
            present = (await conn.execute(text("SELECT to_regclass(:r)"), {"r": relation})).scalar_one()
            heads = (await conn.execute(text(head_sql))).scalars().all() if present is not None else []
            await conn.rollback()
        return list(heads)

    async def schema_head(self) -> str | None:
        """head واقعی پایگاه داده، نه آنچه برنامه انتظار دارد؛ None وقتی migration اجرا نشده است."""
        heads = await self._heads()
        return ",".join(sorted(heads)) or None

    async def check(self) -> dict[str, CheckState]:
        try:
            heads = await self._heads()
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
    routing_version: int | None = None  # نسخهٔ نمای مسیریابی این فرایند؛ ثبت‌نام منتظر رسیدن نسخهٔ خودش می‌ماند


router = APIRouter(tags=["system"])


async def _live() -> Liveness:
    return Liveness()


async def _ready(request: Request) -> Response:
    plane: Plane = request.app.state.hk_plane
    probe: ReadinessProbe | None = getattr(request.app.state, "hk_readiness", None)
    checks: dict[str, CheckState] = await probe.check() if probe is not None else {"database": "not_configured"}
    edge: HttpRuntime | None = getattr(request.app.state, "hk_http", None)
    routing = _routing(edge)
    if routing is not None:
        checks["routing"] = routing.state
    # نمای کهنه از کار نمی‌اندازد؛ فرایندی که هرگز نمایی نداشته هیچ میزبانی را نمی‌شناسد و در مدار نمی‌آید
    ready = all(state in {"ok", "stale"} for state in checks.values())
    if edge is not None and edge.valkey is not None:
        checks["valkey"] = "ok" if await edge.valkey.ping() else "unavailable"
    if ready:
        version = routing.version if routing is not None else None
        return JSONResponse(Readiness(plane=plane, checks=checks, routing_version=version).model_dump(mode="json"))
    return problem_response(
        request, ErrorCode.SERVICE_NOT_READY, params={"checks": checks}, headers={"Retry-After": "5"}
    )


def _routing(edge: HttpRuntime | None) -> RoutingHealth | None:
    if edge is None or edge.plane is not Plane.DATA:
        return None
    router: object = edge.tenant_router or tenant_router.bound()
    return router.routing_health() if isinstance(router, ReportsRouting) else None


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
