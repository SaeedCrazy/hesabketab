"""شنوندهٔ داخلی `/internal/v1`: پیش‌فرض خاموش، جدا از برنامهٔ عمومی و فقط با TLS دوطرفه (برنامهٔ فاز ۱ §۴.۲)."""

from __future__ import annotations

import ssl
from pathlib import Path

import pytest
import typer
from fastapi import APIRouter

from hesabketab.app import create_app
from hesabketab.cli import _base, serve
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.http.openapi import api_routes
from hesabketab.kernel.http.route import Idem, hk_route
from hesabketab.kernel.http.surface import INTERNAL_PREFIX, OPEN_PATHS, surface_problems
from hesabketab.kernel.modules import Plane, Role
from hesabketab.kernel.settings import DbSettings, InternalListenerSettings, SecretRef, Settings


@pytest.fixture
def offline() -> Settings:
    """`create_app` پیش از lifespan به هیچ سرویسی وصل نمی‌شود."""
    dsn = SecretRef.parse("env://HK_X")
    return Settings(deployment="test", plane=Plane.DATA, role=Role.API, db=DbSettings(url_primary=dsn))


def switched_on(settings: Settings, **files: Path) -> Settings:
    return settings.model_copy(update={"support_access_enabled": True, "internal": InternalListenerSettings(**files)})


def test_support_access_is_off_by_default_and_the_internal_app_does_not_exist(offline: Settings) -> None:
    assert Settings.model_fields["support_access_enabled"].default is False
    assert offline.support_access_enabled is False
    with pytest.raises(ValueError, match="switched off"):
        create_app(Plane.DATA, Role.API, settings=offline, internal=True)


@pytest.mark.parametrize("enabled", [False, True])
def test_the_public_app_never_has_an_internal_route(offline: Settings, enabled: bool) -> None:
    settings = switched_on(offline) if enabled else offline
    paths = {route.path for route, _ in api_routes(create_app(Plane.DATA, Role.API, settings=settings))}
    assert paths
    assert not [path for path in paths if path.startswith(INTERNAL_PREFIX)]


def test_the_internal_app_has_nothing_public(offline: Settings) -> None:
    app = create_app(Plane.DATA, Role.API, settings=switched_on(offline), internal=True)
    paths = {route.path for route, _ in api_routes(app)} - set(OPEN_PATHS)
    assert all(path.startswith(INTERNAL_PREFIX) for path in paths)
    assert app.openapi_url is None
    assert not list(surface_problems(app, Plane.DATA, internal=True))


def test_a_route_on_the_wrong_listener_stops_the_app(offline: Settings) -> None:
    router = APIRouter()

    @router.get("/internal/v1/leak", operation_id="core_leak_read")
    @hk_route(public=True, permission=None, tx=TxMode.READ, idempotency=Idem.NONE)
    async def leak() -> None: ...

    app = create_app(Plane.DATA, Role.API, settings=offline)
    app.include_router(router)
    assert any("wrong listener" in problem for problem in surface_problems(app, Plane.DATA))


def test_the_listener_demands_a_client_certificate(
    offline: Settings, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(typer.Exit) as off:
        serve.internal_tls(offline)
    assert off.value.exit_code == _base.EXIT_CONFIG
    with pytest.raises(typer.Exit):
        serve.internal_tls(switched_on(offline, certificate_file=tmp_path / "a"))
    said = capsys.readouterr().err
    assert "HK_SUPPORT_ACCESS_ENABLED" in said
    assert "internal.certificate_key_file, internal.client_ca_file" in said
    files = {name: tmp_path / name for name in InternalListenerSettings.model_fields}
    tls = serve.internal_tls(switched_on(offline, **files))
    assert tls["ssl_cert_reqs"] == ssl.CERT_REQUIRED
    assert tls["ssl_ca_certs"] == tmp_path / "client_ca_file"
