"""بخش `http` پیکربندی از محیط و TOML، درگاه‌های S02 و کلید cursor (ADR 0012)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from hesabketab.app import create_app
from hesabketab.kernel.http.runtime import cursor_key, digest_key
from hesabketab.kernel.http.settings import HttpSettings
from hesabketab.kernel.modules import PLANE_ROLES, Plane, Role
from hesabketab.kernel.ratelimit import RateClass, RatePolicy
from hesabketab.kernel.settings import DbSettings, SecretRef, Settings


def settings_of(dsn: str, **values: Any) -> Settings:
    base = {"deployment": "test", "plane": Plane.DATA, "role": Role.API}
    return Settings(**(base | {"db": DbSettings(url_primary=SecretRef.parse(dsn))} | values))


def test_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    values = {
        "TRUSTED_PROXIES": '["10.0.0.0/24"]',
        "CORS_ORIGINS": '["https://app.example", "capacitor://localhost"]',
        "MIN_CLIENT_VERSIONS": '{"web": "2027.1", "pos/psp-sep": "2027.3.1"}',
        "RATE_LIMITS": '{"read": [[1000, 60]], "auth.login": [[5, 60], [10, 300]]}',
    }
    for name, value in values.items():
        monkeypatch.setenv(f"HK_HTTP__{name}", value)
    http = settings_of("env://HK_X").http
    assert [str(n) for n in http.trusted_proxies] == ["10.0.0.0/24"]
    assert http.cors_origins == ("https://app.example", "capacitor://localhost")
    policies = http.policies()
    assert policies[RateClass.READ] == (RatePolicy(1000, 60),)
    assert policies[RateClass.AUTH_LOGIN] == (RatePolicy(5, 60), RatePolicy(10, 300))
    assert policies[RateClass.WRITE] == (RatePolicy(120, 60),)


def test_from_the_file_and_the_environment_wins(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """نصب محلی پیکربندی‌اش را در TOML دارد (۰۱ D-18)؛ پراکسی و سقف‌ها هم همان‌جا هستند."""
    file = tmp_path / "hesabketab.toml"
    file.write_text(
        '[http]\ntrusted_proxies = ["10.0.0.4/32"]\nbuild_sha = "0123abc"\n[http.rate_limits]\nread = [[7, 60]]\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("HK_CONFIG_FILE", str(file))
    monkeypatch.setenv("HK_HTTP__BUILD_SHA", "fedcba9")
    http = settings_of("env://HK_X").http
    assert [str(n) for n in http.trusted_proxies] == ["10.0.0.4/32"]
    assert (http.build_sha, http.policies()[RateClass.READ]) == ("fedcba9", (RatePolicy(7, 60),))


@pytest.mark.parametrize(
    "values",
    [
        {"cors_origins": ("https://app.example/",)},
        {"cors_origins": ("*",)},
        {"cors_origins": ("app.example",)},
        {"trusted_proxies": ("10.0.0.1/24",)},
        {"trusted_proxies": ("0.0.0.0/0",)},
        {"trusted_proxies": ("10.0.0.0/8", "::/0")},
        {"min_client_versions": {"Web": "1"}},
        {"min_client_versions": {"web": "latest"}},
        {"rate_limits": {"read": ()}},
        {"rate_limits": {"read": ((0, 60),)}},
        {"rate_limits": {"nothing": ((1, 60),)}},
        {"build_sha": "not-a-sha"},
        {"unknown": 1},
    ],
)
def test_a_wrong_setting_stops_the_start(values: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        HttpSettings(**values)  # type: ignore[arg-type]


def test_a_real_installation_names_its_proxies(monkeypatch: pytest.MonkeyPatch) -> None:
    """بی آن همهٔ کاربران نشانی پراکسی را دارند: ده ورود نادرست یک نفر، ورود همهٔ مشتریان را می‌بندد."""

    def start(role: Role = Role.API, **values: Any) -> Settings:
        return settings_of("file:///run/secrets/dsn", deployment="onprem", role=role, **values)

    with pytest.raises(ValidationError, match="HK_HTTP__TRUSTED_PROXIES"):
        start()
    start(Role.WORKER)  # درخواستی نمی‌پذیرد
    assert start(http=HttpSettings(trusted_proxies=())).http.trusted_proxies == ()
    monkeypatch.setenv("HK_HTTP__TRUSTED_PROXIES", '["10.0.0.4/32"]')
    start()


def test_the_digest_key_is_shared_by_workers_and_differs_from_the_cursor_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HK_X", "host=db password=p1")
    monkeypatch.setenv("HK_Y", "a-separate-secret")
    settings = settings_of("env://HK_X", http=HttpSettings(cursor_key=SecretRef.parse("env://HK_Y")))
    key = digest_key(settings)
    assert (len(key), key) == (32, digest_key(settings))
    assert key != cursor_key(settings)
    monkeypatch.setenv("HK_X", "host=db password=p2")  # با راز جدا، تعویض رمز پایگاه داده درهم‌سازها را عوض نمی‌کند
    assert digest_key(settings) == key


def test_the_cursor_key_is_shared_by_workers_and_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HK_X", "host=db password=p1")
    monkeypatch.setenv("HK_Y", "a-separate-secret")
    settings = settings_of("env://HK_X")
    derived = cursor_key(settings)
    assert (len(derived), derived) == (32, cursor_key(settings))
    assert cursor_key(settings_of("env://HK_X", http=HttpSettings(cursor_key=SecretRef.parse("env://HK_Y")))) != derived
    assert b"p1" not in derived
    monkeypatch.setenv("HK_X", "host=db password=p2")
    assert cursor_key(settings) != derived


def test_the_ports_are_known_wherever_the_app_is(monkeypatch: pytest.MonkeyPatch) -> None:
    """`registry.wire` نام درگاه را از PORTS می‌شناسد؛ بار شدن app برای ثبت آن‌ها بس است، بی هیچ آزمون یا import دیگر."""
    code = (
        "from hesabketab.app import create_app; from hesabketab.kernel.ports import PORTS;"
        " assert {'credential_resolver', 'tenant_router', 'feature_source'} <= set(PORTS), sorted(PORTS)"
    )
    subprocess.run([sys.executable, "-I", "-c", code], check=True)  # noqa: S603 — مفسر و متن ثابت


@pytest.mark.parametrize(("plane", "has"), [(Plane.DATA, True), (Plane.CONTROL, False)])
def test_each_plane_has_its_meta_routes(plane: Plane, has: bool) -> None:
    role = sorted(PLANE_ROLES[plane])[0]
    paths = {getattr(route, "path", "") for route in create_app(plane, role).routes}
    assert {"/api/v1/meta/errors", "/api/v1/meta/client-compat", "/api/v1/system/version"} <= paths
    assert ({"/api/v1/meta/client-config", "/api/v1/meta/event-types"} <= paths) is has
