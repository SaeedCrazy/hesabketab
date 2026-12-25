"""`hk serve`: فرایند ASGI یک نقش HTTP."""

from __future__ import annotations

import importlib.util
import os
import ssl
from typing import TYPE_CHECKING, Annotated, Any

import typer

from hesabketab.cli._base import EXIT_CONFIG, fail, load_settings
from hesabketab.kernel.modules import HTTP_ROLES, Plane, Role

if TYPE_CHECKING:
    from hesabketab.kernel.settings import Settings

__all__ = ["internal_tls", "register"]


def internal_tls(settings: Settings) -> dict[str, Any]:
    """پارامترهای TLS دوطرفهٔ uvicorn: کلاینت بی گواهی CA صفحهٔ کنترل پیش از هر بایت HTTP رد می‌شود."""
    if not settings.support_access_enabled:
        fail("the internal listener is switched off; it needs HK_SUPPORT_ACCESS_ENABLED=true", EXIT_CONFIG)
    if missing := settings.internal.missing():
        fail(f"the internal listener needs mutual TLS: set internal.{', internal.'.join(missing)}", EXIT_CONFIG)
    return {
        "ssl_certfile": settings.internal.certificate_file,
        "ssl_keyfile": settings.internal.certificate_key_file,
        "ssl_ca_certs": settings.internal.client_ca_file,
        "ssl_cert_reqs": ssl.CERT_REQUIRED,
    }


def serve(
    role: Annotated[Role, typer.Option(help="process role (D-08)")] = Role.API,
    plane: Annotated[Plane, typer.Option(help="data or control plane")] = Plane.DATA,
    host: Annotated[str, typer.Option()] = "0.0.0.0",  # noqa: S104  # داخل کانتینر؛ Caddy جلوی آن است
    port: Annotated[int, typer.Option()] = 8000,
    workers: Annotated[int, typer.Option(min=1, max=8)] = 1,
    grace: Annotated[int, typer.Option(min=1, max=600, help="seconds an open request gets after SIGTERM")] = 20,
    internal: Annotated[bool, typer.Option(help="only /internal/v1, for the control plane, with mutual TLS")] = False,
) -> None:
    """Run the ASGI server (uvicorn) for an HTTP role."""
    if role not in HTTP_ROLES:
        fail(f"hk serve does not run role {role}; use `hk worker` or `hk scheduler`", EXIT_CONFIG)
    settings = load_settings(plane=plane, role=role)  # شروع نکردن با پیکربندی نامعتبر (D-18)
    tls = internal_tls(settings) if internal else {}
    os.environ["HK_PLANE"] = plane.value
    os.environ["HK_ROLE"] = role.value
    import uvicorn

    from hesabketab.kernel.observability.logging import configure_logging

    configure_logging(settings.log_level, settings.log_format)
    loop = "uvloop" if importlib.util.find_spec("uvloop") else "asyncio"
    http = "httptools" if importlib.util.find_spec("httptools") else "h11"
    uvicorn.run(
        f"hesabketab.app:{'create_internal_app_from_env' if internal else 'create_app_from_env'}",
        **tls,
        factory=True,
        host=host,
        port=port,
        workers=workers,
        loop=loop,
        http=http,
        # نشانی کلاینت را فقط لبهٔ خودمان از HK_HTTP__TRUSTED_PROXIES می‌خواند؛ uvicorn هم به loopback اعتماد می‌کرد
        proxy_headers=False,
        server_header=False,
        # پس از SIGTERM یک اتصال مانده (کلاینتی که نمی‌خواند یا بدنه‌اش نیمه‌کاره است) فرایند را زنده نگه نمی‌دارد
        timeout_graceful_shutdown=grace,
        # لاگ uvicorn (از جمله نشانی کامل با query در access log) از handler ریشه با RedactingFormatter می‌گذرد
        log_config=None,
    )


def register(app: typer.Typer) -> None:
    app.command()(serve)
