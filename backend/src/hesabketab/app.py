"""ریشهٔ ترکیب ASGI: `create_app(plane, role)` (۰۱ D-08، §۵-۵).

یک ایمیج، چند نقش: هر نقش فقط ماژول‌هایی را بار می‌کند که `ModuleSpec.enabled_in_roles` آن را دارد، و روترهای ماژول
با مسیر نقطه‌ای (`ModuleSpec.routers`) و به‌صورت پویا بار می‌شوند تا ریشهٔ ترکیب یال import ایستا به لایه‌های خصوصی
ماژول‌ها نداشته باشد. پیکربندی در lifespan خوانده و اعتبارسنجی می‌شود؛ پیکربندی نامعتبر یعنی شروع نشدن (D-18). همان‌جا
engineها، درگاه‌ها، GUCها و مجوزسنج به kernel داده می‌شوند (`registry.wire`، `configure_db_router`).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI

from hesabketab import __version__
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.migrate import expected_head
from hesabketab.kernel.db.uow import configure_db_router
from hesabketab.kernel.http.health import DatabaseReadiness
from hesabketab.kernel.http.health import router as health_router
from hesabketab.kernel.http.middleware import RequestContextMiddleware
from hesabketab.kernel.http.problem import install_problem_handlers
from hesabketab.kernel.modules import PLANE_ROLES, ModuleSpec, Plane, Role
from hesabketab.kernel.observability.logging import configure_logging
from hesabketab.kernel.settings import Settings
from hesabketab.registry import load_specs, resolve_ref, wire

__all__ = ["create_app", "create_app_from_env", "modules_for"]

_TITLES = {Plane.DATA: "Hesabketab data-plane API", Plane.CONTROL: "Hesabketab control-plane API"}


def modules_for(plane: Plane, role: Role) -> tuple[ModuleSpec, ...]:
    return tuple(s for s in load_specs() if s.plane is plane and role in s.enabled_in_roles)


def _load_router(dotted: str) -> APIRouter:
    router = resolve_ref(dotted)
    if not isinstance(router, APIRouter):
        raise TypeError(f"{dotted} is not an APIRouter")
    return router


def create_app(
    plane: Plane | str = Plane.DATA, role: Role | str = Role.API, *, settings: Settings | None = None
) -> FastAPI:
    plane, role = Plane(plane), Role(role)
    if role not in PLANE_ROLES[plane]:
        raise ValueError(f"role {role} does not run on the {plane} plane")
    if settings is not None and (settings.plane, settings.role) != (plane, role):
        raise ValueError("settings.plane/settings.role differ from create_app(plane, role)")
    modules = modules_for(plane, role)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        cfg = settings if settings is not None else Settings(plane=plane, role=role)
        configure_logging(cfg.log_level, cfg.log_format)
        wire(modules)
        router = DbRouter(cfg)
        previous = configure_db_router(router)
        app.state.hk_readiness = DatabaseReadiness(
            engine=router.primary, plane=plane, expected_head=expected_head(plane)
        )
        try:
            yield
        finally:
            configure_db_router(previous)
            await router.dispose()

    app = FastAPI(
        title=_TITLES[plane],
        version=__version__,
        openapi_url="/api/v1/meta/openapi.json",
        docs_url=None,  # صفحه‌های Swagger و ReDoc فایل از CDN می‌خوانند (INV-ARCH-10)
        redoc_url=None,
        lifespan=lifespan,
    )
    app.state.hk_plane = plane
    app.state.hk_role = role
    app.state.hk_modules = tuple(s.name for s in modules)
    install_problem_handlers(app)
    app.add_middleware(RequestContextMiddleware)
    app.include_router(health_router)
    for spec in modules:
        for dotted in spec.routers:
            app.include_router(_load_router(dotted))
    return app


def create_app_from_env() -> FastAPI:
    """کارخانهٔ uvicorn (`hk serve`): صفحه، نقش و بقیهٔ پیکربندی از HK_*."""
    settings = Settings()
    configure_logging(settings.log_level, settings.log_format)  # پیش از نخستین سطر uvicorn (hk serve: log_config=None)
    return create_app(settings.plane, settings.role, settings=settings)
