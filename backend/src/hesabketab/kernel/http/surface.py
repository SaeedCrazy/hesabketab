"""سطح HTTP برنامه: هیچ مسیری بی سیاست باز نمی‌ماند (INV-ARCH-13؛ ADR 0012 §۲).

`create_app` برنامه‌ای را که مسیر بی `hk_route` دارد نمی‌سازد و `hk lint routes` همان را پیش از ادغام می‌گیرد. همهٔ
`app.routes` دیده می‌شود، نه فقط آنچه در OpenAPI است: مسیر پنهان، Mount و WebSocket هم درِ ورود هستند.
"""

from __future__ import annotations

from collections.abc import Iterator

from fastapi import FastAPI
from fastapi.routing import APIRoute
from starlette.routing import BaseRoute

from hesabketab.kernel.http.route import Idem, policy_of
from hesabketab.kernel.modules import Plane

__all__ = ["OPEN_PATHS", "check_surface", "surface_problems"]

# تنها مسیرهایی که سیاست ندارند: probeهای زیرساخت و خود قرارداد
OPEN_PATHS = frozenset(
    {
        "/healthz",
        "/readyz",
        "/api/v1/system/health/live",
        "/api/v1/system/health/ready",
        "/api/v1/meta/openapi.json",
    }
)


def surface_problems(app: FastAPI, plane: Plane) -> Iterator[str]:
    for route in app.routes:
        path = getattr(route, "path", "")
        policy = policy_of(route.endpoint) if isinstance(route, APIRoute) else None
        if policy is None:
            if path not in OPEN_PATHS:
                yield f"{_name(route)}: the route is not declared with hk_route"
        elif plane is Plane.CONTROL and policy.idempotency is Idem.REQUIRED:
            # `core.idempotency_key` در صفحهٔ داده است؛ کلیدی که جایی ثبت نشود اثر دوم را نمی‌گیرد
            yield f"{_name(route)}: the control plane has no idempotency store, so a key cannot be required"


def _name(route: BaseRoute) -> str:
    named = isinstance(route, APIRoute) and route.operation_id
    return str(named or f"{type(route).__name__} {getattr(route, 'path', '')}")


def check_surface(app: FastAPI, plane: Plane) -> None:
    if problems := sorted(surface_problems(app, plane)):
        raise RuntimeError("the application does not start: " + "; ".join(problems))
