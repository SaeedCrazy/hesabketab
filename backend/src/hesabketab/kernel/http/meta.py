"""`/api/v1/meta/*` و `/api/v1/system/version` (۰۱ §۶): آنچه کلاینت پیش از هر کار دیگر لازم دارد."""

from __future__ import annotations

import importlib
import pkgutil
from collections.abc import Iterator, Mapping, Sequence
from functools import lru_cache
from typing import Annotated, Any, Protocol

from fastapi import APIRouter, Path, Query, Request, Response
from sqlalchemy import text

from hesabketab import __version__
from hesabketab.contracts import events
from hesabketab.contracts.dto import Dto
from hesabketab.contracts.events import DomainEvent
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ALIASES, CATALOG, Category, ErrorCode, ErrorDef, ProblemError
from hesabketab.kernel.http.route import Uow, hk_route
from hesabketab.kernel.http.state import http_runtime, request_context
from hesabketab.kernel.ports import Port, declare_port

__all__ = ["FeatureSource", "data_router", "event_models", "feature_source", "router"]

_PUBLIC_CACHE = "public, max-age=300"  # کاتالوگ فقط با نسخهٔ تازهٔ برنامه عوض می‌شود
_SETTING = text("SELECT core.setting_effective(:key, NULL, NULL, :user_id) #>> '{}'")


class FeatureSource(Protocol):
    """ویژگی‌های فعال مستأجر از `core.tenant_entitlement`؛ core با `provides["feature_source"]` می‌بندد."""

    async def features(self, uow: UnitOfWork) -> Sequence[str]: ...


feature_source: Port[FeatureSource] = declare_port("feature_source")


class Texts(Dto):
    fa: str
    en: str


class ErrorEntry(Dto):
    code: str
    module: str
    status: int
    category: Category
    retryable: bool
    title: Texts
    detail: Texts
    params: dict[str, str]  # نام ← نوع
    since: str


class ErrorCatalogOut(Dto):
    data: list[ErrorEntry]


class ClientCompatOut(Dto):
    min_client_versions: dict[str, str]  # «app» یا «app/flavor» ← کمینهٔ نسخه


class VersionOut(Dto):
    app_version: str
    schema_head: str | None
    api_versions: list[str]
    deployment: str
    min_client_versions: dict[str, str]
    build_sha: str | None


class ClientConfigOut(Dto):
    glitchtip_dsn: str | None
    modules: list[str]
    features: list[str] | None  # None: این نصب هنوز منبع حق استفاده ندارد؛ کلاینت چیزی را باز فرض نمی‌کند
    amount_display_unit: str


class EventTypeOut(Dto):
    type: str
    version: int
    payload_schema: dict[str, Any]


class EventTypesOut(Dto):
    data: list[EventTypeOut]


router = APIRouter(tags=["meta"])
data_router = APIRouter(tags=["meta"])  # فقط صفحهٔ داده


def _entry(definition: ErrorDef) -> ErrorEntry:
    return ErrorEntry(
        code=definition.code,
        module=definition.module,
        status=definition.status,
        category=definition.category,
        retryable=definition.retryable,
        title=Texts(fa=definition.title_fa, en=definition.title_en),
        detail=Texts(fa=definition.detail_fa, en=definition.detail_en),
        params=dict(definition.params),
        since=definition.since,
    )


@router.get("/meta/errors", operation_id="meta_error_list")
@hk_route(permission=None, tx=TxMode.READ, public=True)
async def list_errors(
    response: Response, module: Annotated[str | None, Query(max_length=40, pattern=r"^[a-z_]+$")] = None
) -> ErrorCatalogOut:
    response.headers["Cache-Control"] = _PUBLIC_CACHE
    return ErrorCatalogOut(data=[_entry(d) for d in CATALOG.values() if module in {None, d.module}])


@router.get("/meta/errors/{code}", operation_id="meta_error_get")
@hk_route(permission=None, tx=TxMode.READ, public=True)
async def get_error(code: Annotated[str, Path(max_length=120)], response: Response) -> ErrorEntry:
    """کد منسوخ سند کد کنونی را می‌دهد، چون لاگ و کلاینت قدیمی هنوز آن را نشان می‌دهند."""
    current = ALIASES.get(code) or next((c for c in ErrorCode if c.value == code), None)
    if current is None:
        raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
    response.headers["Cache-Control"] = _PUBLIC_CACHE
    return _entry(CATALOG[current])


@router.get("/meta/client-compat", operation_id="meta_client_compat")
@hk_route(permission=None, tx=TxMode.READ, public=True)
async def client_compat(request: Request) -> ClientCompatOut:
    return ClientCompatOut(min_client_versions=dict(http_runtime(request.scope).settings.min_client_versions))


@router.get("/system/version", operation_id="system_version_get")
@hk_route(permission=None, tx=TxMode.READ, personal=True)
async def version(request: Request) -> VersionOut:
    runtime, state = http_runtime(request.scope), request.app.state
    return VersionOut(
        app_version=__version__,
        schema_head=await state.hk_readiness.schema_head(),
        api_versions=["v1"],
        deployment=state.hk_settings.deployment,
        min_client_versions=dict(runtime.settings.min_client_versions),
        build_sha=runtime.settings.build_sha,
    )


@data_router.get("/meta/client-config", operation_id="meta_client_config")
@hk_route(permission=None, tx=TxMode.READ, personal=True)
async def client_config(request: Request, uow: Uow) -> ClientConfigOut:
    user_id = request_context(request).principal.user_id
    unit = await uow.session.scalar(_SETTING, {"key": "core.amount_display_unit", "user_id": user_id})
    return ClientConfigOut(
        glitchtip_dsn=http_runtime(request.scope).settings.client_glitchtip_dsn,
        modules=sorted(request.app.state.hk_modules),
        features=await _features(uow),
        amount_display_unit=unit,
    )


async def _features(uow: UnitOfWork) -> list[str] | None:
    try:
        source = feature_source.get()
    except ProblemError:  # فرایندی که core در آن سیم‌کشی نشده است
        return None
    return sorted(await source.features(uow))


@data_router.get("/meta/event-types", operation_id="meta_event_type_list")
@hk_route(permission="core.webhook.read", tx=TxMode.READ)
async def list_event_types() -> EventTypesOut:
    models = event_models()
    return EventTypesOut(
        data=[
            EventTypeOut(type=name, version=model.VERSION, payload_schema=model.model_json_schema())
            for name, model in sorted(models.items())
            if model.SUBSCRIBABLE
        ]
    )


@lru_cache(maxsize=1)
def event_models() -> Mapping[str, type[DomainEvent]]:
    """نوع رویداد ← مدل payload، از همهٔ ماژول‌های `contracts.events`. نوع تکراری یعنی فرایند جواب نمی‌دهد."""
    for info in pkgutil.iter_modules(events.__path__):
        importlib.import_module(f"{events.__name__}.{info.name}")
    models: dict[str, type[DomainEvent]] = {}
    for model in _concrete(DomainEvent):
        if (
            model.__module__.startswith(f"{events.__name__}.")
            and models.setdefault(model.EVENT_TYPE, model) is not model
        ):
            raise RuntimeError(f"two payload models for the event {model.EVENT_TYPE}")
    return models


def _concrete(base: type[DomainEvent]) -> Iterator[type[DomainEvent]]:
    for model in base.__subclasses__():
        if "EVENT_TYPE" in vars(model):
            yield model
        yield from _concrete(model)
