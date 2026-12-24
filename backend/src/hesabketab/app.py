"""ریشهٔ ترکیب ASGI: `create_app(plane, role)` (۰۱ D-08، §۵-۵).

یک ایمیج، چند نقش: هر نقش فقط ماژول‌هایی را بار می‌کند که `ModuleSpec.enabled_in_roles` آن را دارد، و روترهای ماژول
با مسیر نقطه‌ای (`ModuleSpec.routers`) و به‌صورت پویا بار می‌شوند تا ریشهٔ ترکیب یال import ایستا به لایه‌های خصوصی
ماژول‌ها نداشته باشد. پیکربندی در lifespan خوانده و اعتبارسنجی می‌شود؛ پیکربندی نامعتبر یعنی شروع نشدن (D-18). همان‌جا
engineها، درگاه‌ها، GUCها و مجوزسنج به kernel داده می‌شوند (`registry.wire`، `configure_db_router`). زنجیرهٔ middleware در
`kernel.http.edge` است (ADR 0012).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI
from sqlalchemy import text

from hesabketab import __version__
from hesabketab.kernel.context import TenantRef, TenantStatus
from hesabketab.kernel.db.engine import DbRouter, async_engine
from hesabketab.kernel.db.migrate import expected_head
from hesabketab.kernel.db.uow import configure_db_router
from hesabketab.kernel.http.edge import edge_middleware
from hesabketab.kernel.http.health import DatabaseReadiness
from hesabketab.kernel.http.health import router as health_router
from hesabketab.kernel.http.meta import data_router as data_meta_router
from hesabketab.kernel.http.meta import router as meta_router
from hesabketab.kernel.http.openapi import install_openapi
from hesabketab.kernel.http.problem import install_problem_handlers
from hesabketab.kernel.http.runtime import http_runtime_of
from hesabketab.kernel.http.settings import HttpSettings
from hesabketab.kernel.http.surface import check_surface
from hesabketab.kernel.http.tenancy import slug_of, tenant_router
from hesabketab.kernel.modules import PLANE_ROLES, ModuleSpec, Plane, Role
from hesabketab.kernel.observability.logging import configure_logging
from hesabketab.kernel.settings import Settings
from hesabketab.registry import load_specs, resolve_ref, wire

__all__ = ["DevTenantRouter", "create_app", "create_app_from_env", "modules_for"]

API_PREFIX = "/api/v1"  # روترهای ماژول‌ها مسیر نسبی دارند: `/core/jobs`
_TITLES = {Plane.DATA: "Hesabketab data-plane API", Plane.CONTROL: "Hesabketab control-plane API"}


def modules_for(plane: Plane, role: Role) -> tuple[ModuleSpec, ...]:
    return tuple(s for s in load_specs() if s.plane is plane and role in s.enabled_in_roles)


def _load_router(dotted: str) -> APIRouter:
    router = resolve_ref(dotted)
    if not isinstance(router, APIRouter):
        raise TypeError(f"{dotted} is not an APIRouter")
    return router


class DevTenantRouter:
    """فقط `deployment` = `dev` یا `test`: مستأجر را با slug میزبان از `core.tenant` همین پایگاه می‌خواند.

    نقش `hk_dispatcher` لازم است، چون `hk_app` بی زمینهٔ مستأجر هیچ مستأجری نمی‌بیند. محصول نمای امضاشدهٔ مسیریابی را از
    درگاه `tenant_router` می‌گیرد (ماژول core).
    """

    _BY_SLUG = text("SELECT id, slug, status FROM core.tenant WHERE slug = :slug")

    def __init__(self, router: DbRouter, app_domain: str) -> None:
        self._router = router
        self._app_domain = app_domain

    async def by_host(self, host: str) -> TenantRef | None:
        slug = slug_of(host, self._app_domain)
        if slug is None:
            return None
        async with self._router.dispatcher.connect() as conn:
            row = (await conn.execute(self._BY_SLUG, {"slug": slug})).one_or_none()
        return TenantRef(row.id, row.slug, self._router.cell_id, TenantStatus(row.status)) if row else None


def create_app(
    plane: Plane | str = Plane.DATA,
    role: Role | str = Role.API,
    *,
    settings: Settings | None = None,
) -> FastAPI:
    """بی `settings` فقط برای خواندن مسیرها و سند OpenAPI است و سرویس نمی‌دهد."""
    plane, role = Plane(plane), Role(role)
    if role not in PLANE_ROLES[plane]:
        raise ValueError(f"role {role} does not run on the {plane} plane")
    if settings is not None and (settings.plane, settings.role) != (plane, role):
        raise ValueError("settings.plane/settings.role differ from create_app(plane, role)")
    modules = modules_for(plane, role)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if (cfg := settings) is None:
            raise RuntimeError("an app without settings only describes the API: create_app(..., settings=Settings())")
        configure_logging(cfg.log_level, cfg.log_format)
        wire(modules)
        router = DbRouter(cfg)
        previous = configure_db_router(router)
        # اتصال جدا: پر بودن استخر کار، فرایند سالم را از مدار بیرون نمی‌برد و بارش را روی بقیه نمی‌ریزد
        probe = async_engine(
            cfg.runtime_dsn(),
            prepare_threshold=cfg.database.prepare_threshold,
            pool_size=1,
            application_name=f"hk-{role}-readiness",
        )
        app.state.hk_readiness = DatabaseReadiness(engine=probe, plane=plane, expected_head=expected_head(plane))
        app.state.hk_settings = cfg
        local = cfg.deployment in {"dev", "test"} and not any(tenant_router.name in s.provides for s in modules)
        dev_tenants = DevTenantRouter(router, cfg.public.app_domain or "localhost") if local else None
        try:
            async with http_runtime_of(cfg, router, tenant_router=dev_tenants) as runtime:
                app.state.hk_http = runtime
                yield
        finally:
            configure_db_router(previous)
            await probe.dispose()
            await router.dispose()

    app = FastAPI(
        title=_TITLES[plane],
        version=__version__,
        openapi_url=f"{API_PREFIX}/meta/openapi.json",
        docs_url=None,  # صفحه‌های Swagger و ReDoc فایل از CDN می‌خوانند (INV-ARCH-10)
        redoc_url=None,
        # مسیر با `/` اضافه ۴۰۴ است؛ تغییر مسیر پشت پراکسی به http:// می‌رود و گواهی و بدنه را بی‌رمز می‌فرستد
        redirect_slashes=False,
        lifespan=lifespan,
        middleware=edge_middleware(settings.http if settings is not None else HttpSettings(), plane),
    )
    app.state.hk_plane = plane
    app.state.hk_role = role
    app.state.hk_modules = tuple(s.name for s in modules)
    install_problem_handlers(app)
    app.include_router(health_router)
    app.include_router(meta_router, prefix=API_PREFIX)
    if plane is Plane.DATA:
        app.include_router(data_meta_router, prefix=API_PREFIX)
    for spec in modules:
        for dotted in spec.routers:
            app.include_router(_load_router(dotted), prefix=API_PREFIX)
    install_openapi(app)
    check_surface(app, plane)  # lint پیش از ادغام می‌سنجد؛ این آخرین سد است: برنامه با مسیر بی‌سیاست ساخته نمی‌شود
    return app


def create_app_from_env() -> FastAPI:
    """کارخانهٔ uvicorn (`hk serve`): صفحه، نقش و بقیهٔ پیکربندی از HK_*."""
    settings = Settings()
    configure_logging(settings.log_level, settings.log_format)  # پیش از نخستین سطر uvicorn (hk serve: log_config=None)
    return create_app(settings.plane, settings.role, settings=settings)
