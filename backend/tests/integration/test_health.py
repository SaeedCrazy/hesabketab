"""سلامت روی پایگاه دادهٔ واقعی با نقش زمان اجرا (۰۱ §۶): readyz پایگاه داده و head اسکیما را می‌سنجد."""

from __future__ import annotations

from collections.abc import Callable, Iterator

import pytest
from fastapi.testclient import TestClient

from hesabketab import app as app_module
from hesabketab.app import create_app
from hesabketab.kernel.modules import Plane, Role
from hesabketab.kernel.settings import DbSettings, SecretRef, Settings

pytestmark = pytest.mark.db


def _client(monkeypatch: pytest.MonkeyPatch, plane: Plane, dsn: str) -> TestClient:
    monkeypatch.setenv("HK_T_RUNTIME_DSN", dsn)
    db = DbSettings(url_primary=SecretRef.parse("env://HK_T_RUNTIME_DSN"))
    if plane is Plane.DATA:
        settings = Settings(deployment="test", plane=plane, role=Role.API, db=db)
    else:
        settings = Settings(deployment="test", plane=plane, role=Role.PLATFORM_API, platform_db=db)
    return TestClient(create_app(plane, settings.role, settings=settings), raise_server_exceptions=False)


@pytest.fixture
def data_client(
    monkeypatch: pytest.MonkeyPatch, data_plane_db: tuple[str, str], runtime_dsn: Callable[[str, str], str]
) -> Iterator[TestClient]:
    with _client(monkeypatch, Plane.DATA, runtime_dsn(data_plane_db[0], "hk_app")) as client:
        yield client


def test_data_plane_ready_as_hk_app(data_client: TestClient) -> None:
    for path in ("/readyz", "/api/v1/system/health/ready"):
        resp = data_client.get(path)
        assert resp.status_code == 200, resp.text
        assert resp.json() == {
            "status": "ready",
            "plane": "data",
            "checks": {"database": "ok", "schema": "ok"},
            "routing_version": None,  # بی مسیریاب امضاشده
        }


def test_control_plane_ready_as_platform_app(
    monkeypatch: pytest.MonkeyPatch, control_plane_db: tuple[str, str], runtime_dsn: Callable[[str, str], str]
) -> None:
    with _client(monkeypatch, Plane.CONTROL, runtime_dsn(control_plane_db[0], "hk_platform_app")) as client:
        resp = client.get("/readyz")
    assert resp.status_code == 200, resp.text
    assert resp.json()["checks"] == {"database": "ok", "schema": "ok"}


def test_not_ready_before_migrate(
    monkeypatch: pytest.MonkeyPatch, make_database: Callable[[str], tuple[str, str]]
) -> None:
    _, dsn = make_database("bare")
    with _client(monkeypatch, Plane.DATA, dsn) as client:
        resp = client.get("/readyz")
    assert resp.status_code == 503
    assert resp.json()["params"] == {"checks": {"database": "ok", "schema": "missing"}}


def test_not_ready_when_schema_head_differs(
    monkeypatch: pytest.MonkeyPatch, data_plane_db: tuple[str, str], runtime_dsn: Callable[[str, str], str]
) -> None:
    """برنامهٔ نسخهٔ دیگر (head دیگر) روی این اسکیما آماده اعلام نمی‌شود."""
    monkeypatch.setattr(app_module, "expected_head", lambda plane: "209901010000")
    with _client(monkeypatch, Plane.DATA, runtime_dsn(data_plane_db[0], "hk_app")) as client:
        resp = client.get("/readyz")
    assert resp.status_code == 503
    assert resp.json()["params"]["checks"]["schema"] == "mismatch"
