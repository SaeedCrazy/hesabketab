"""پیکربندی (۰۱ D-18، §۵-۲۰؛ INV-SEC-01، INV-ARCH-11)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from hesabketab.kernel.modules import Plane, Role
from hesabketab.kernel.settings import (
    DbSettings,
    InsecureDatabaseConnectionError,
    SecretRef,
    SecretResolutionError,
    Settings,
    check_dsn_transport,
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import os

    for key in list(os.environ):
        if key.startswith("HK_") and not key.startswith(("HK_TEST_", "HK_DESIGN_SQL_DIR", "HK_BACKEND_ROOT")):
            monkeypatch.delenv(key)
    monkeypatch.setenv("HK_CONFIG_FILE", str(tmp_path / "absent.toml"))


def _db(ref: str = "env://HK_T_DSN", **kw: Any) -> DbSettings:
    return DbSettings(url_primary=SecretRef.parse(ref), **kw)


def _saas(tmp_path: Path, dsn: str) -> Settings:
    secret = tmp_path / "db_dsn"
    secret.write_text(dsn + "\n", encoding="utf-8")
    return Settings(
        deployment="saas",
        role=Role.API,
        cell_id="cell-01",
        db=_db(f"file://{secret}"),
        valkey_url=SecretRef.parse("openbao://kv/cells/cell-01/valkey#url"),
        kms={"kind": "openbao"},  # type: ignore[arg-type]
        object_store={"kind": "s3"},  # type: ignore[arg-type]
    )


def test_loads_from_env_with_nested_delimiter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HK_DEPLOYMENT", "dev")
    monkeypatch.setenv("HK_ROLE", "api")
    monkeypatch.setenv("HK_DB__URL_PRIMARY", "env://HK_DEV_DSN")
    monkeypatch.setenv("HK_DB__PREPARE_THRESHOLD", "7")
    monkeypatch.setenv("HK_TEST_SOMETHING_ELSE", "ignored")  # HK_* ناشناخته نادیده گرفته می‌شود
    settings = Settings()
    assert settings.plane is Plane.DATA
    assert settings.database.url_primary == SecretRef("env", "HK_DEV_DSN")
    assert settings.database.prepare_threshold == 7


def test_prepare_threshold_fallback_none_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR 0001: گزینهٔ پشتیبان «بی prepared statement» با HK_DB__PREPARE_THRESHOLD=none (۰۱ §۵-۱۲-۱)."""
    monkeypatch.setenv("HK_DEPLOYMENT", "dev")
    monkeypatch.setenv("HK_ROLE", "api")
    monkeypatch.setenv("HK_DB__URL_PRIMARY", "env://HK_DEV_DSN")
    assert Settings().database.prepare_threshold == 5
    monkeypatch.setenv("HK_DB__PREPARE_THRESHOLD", "none")
    assert Settings().database.prepare_threshold is None


def test_toml_file_is_overridden_by_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    toml = tmp_path / "hesabketab.toml"
    toml.write_text(
        'deployment = "dev"\nrole = "api"\nlog_level = "DEBUG"\n[db]\nurl_primary = "env://HK_X"\n', encoding="utf-8"
    )
    monkeypatch.setenv("HK_CONFIG_FILE", str(toml))
    monkeypatch.setenv("HK_LOG_LEVEL", "WARNING")
    settings = Settings()
    assert settings.deployment == "dev"
    assert settings.log_level == "WARNING"


@pytest.mark.parametrize(
    "raw",
    [
        "postgresql://hk_app:pw@db/hk",
        "hunter2",
        "env://lower_case",
        "file://relative/path",
        "openbao://kv/x",
        "s3://b/k",
    ],
)
def test_secret_ref_never_accepts_literal_secrets(raw: str) -> None:
    with pytest.raises(ValueError, match=r"secret|reference|scheme"):
        SecretRef.parse(raw)


@pytest.mark.parametrize(
    "raw",
    [
        "openbao://a//#_",  # مثال یافتهٔ Hypothesis: مسیر فقط از «/»
        "openbao://kv//cells#dsn",  # بخش تهی میانی (پیش‌تر پذیرفته می‌شد)
        "openbao:///kv/cells#dsn",  # mount تهی (پیش‌تر پذیرفته می‌شد)
        "openbao://kv/cells/#dsn",  # بخش تهی پایانی
        "openbao://kv/cells#",  # field تهی
        "openbao://kv/cells#a/b",  # field با «/»
        "openbao://kv/ce lls#dsn",  # فاصله
        "openbao://kv/cells#dsn#x",  # دو «#»
    ],
)
def test_openbao_ref_rejects_empty_segments_and_junk(raw: str) -> None:
    with pytest.raises(ValueError, match="openbao reference"):
        SecretRef.parse(raw)


@pytest.mark.parametrize(
    "raw", ["openbao://kv/x#f", "openbao://kv/cells/cell-01/db#dsn", "openbao://kv-v2/a.b/c_d#url"]
)
def test_openbao_ref_accepts_well_formed(raw: str) -> None:
    assert str(SecretRef.parse(raw)) == raw


def test_secret_ref_resolution(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HK_T_SECRET", "s3cr3t")
    assert SecretRef.parse("env://HK_T_SECRET").resolve() == "s3cr3t"
    secret = tmp_path / "token"
    secret.write_text("abc\n", encoding="utf-8")
    assert SecretRef.parse(f"file://{secret}").resolve() == "abc"
    with pytest.raises(SecretResolutionError) as missing:
        SecretRef.parse("env://HK_T_ABSENT").resolve()
    assert "s3cr3t" not in str(missing.value)
    with pytest.raises(SecretResolutionError, match="phase 1"):
        SecretRef.parse("openbao://kv/cells/cell-01/db#dsn").resolve()


def test_data_plane_requires_db() -> None:
    with pytest.raises(ValidationError, match="data plane requires db"):
        Settings(deployment="dev", role=Role.API)


def test_platform_has_no_dataplane_credentials() -> None:
    """INV-ARCH-11: صفحهٔ کنترل هیچ DSN یا اعتبار صفحهٔ داده ندارد."""
    with pytest.raises(ValidationError, match="INV-ARCH-11"):
        Settings(deployment="saas", plane=Plane.CONTROL, role=Role.PLATFORM_API, platform_db=_db(), db=_db())
    ok = Settings(deployment="dev", plane=Plane.CONTROL, role=Role.PLATFORM_API, platform_db=_db())
    assert ok.db is None


def test_data_plane_holds_no_control_plane_credentials() -> None:
    with pytest.raises(ValidationError, match="control-plane database"):
        Settings(deployment="dev", role=Role.API, db=_db(), platform_db=_db())


@pytest.mark.parametrize(
    ("plane", "role"), [(Plane.DATA, Role.PLATFORM_API), (Plane.CONTROL, Role.API), (Plane.CONTROL, Role.EDGE)]
)
def test_role_must_belong_to_plane(plane: Plane, role: Role) -> None:
    kwargs: dict[str, Any] = {"db": _db()} if plane is Plane.DATA else {"platform_db": _db()}
    with pytest.raises(ValidationError, match="does not run on"):
        Settings(deployment="dev", plane=plane, role=role, **kwargs)


def test_control_plane_never_on_prem() -> None:
    with pytest.raises(ValidationError, match="never runs on-prem"):
        Settings(deployment="onprem", plane=Plane.CONTROL, role=Role.PLATFORM_API, platform_db=_db("file:///run/s/x"))


def test_saas_requires_cell_valkey_openbao_s3() -> None:
    with pytest.raises(ValidationError) as exc:
        Settings(deployment="saas", role=Role.API, db=_db("file:///run/secrets/db"))
    text = str(exc.value)
    for need in ("cell_id", "valkey_url", "kms.kind = openbao", "object_store.kind = s3"):
        assert need in text


@pytest.mark.parametrize("deployment", ["saas", "onprem", "edge"])
def test_env_secret_refs_only_in_dev_and_test(deployment: str) -> None:
    with pytest.raises(ValidationError, match="env:// which is allowed only in dev and test"):
        Settings(deployment=deployment, role=Role.API, db=_db("env://HK_T_DSN"))  # type: ignore[arg-type]


@pytest.mark.parametrize("deployment", ["onprem", "edge"])
def test_onprem_and_edge_never_use_pgbouncer(deployment: str) -> None:
    with pytest.raises(ValidationError, match="never via PgBouncer"):
        Settings(deployment=deployment, role=Role.API, db=_db("file:///run/secrets/db", via_pgbouncer=True))  # type: ignore[arg-type]


def test_reject_insecure_db_tls_in_saas(tmp_path: Path) -> None:
    """INV-SEC-01: در SaaS هیچ اتصال پایگاه داده‌ای بدون sslmode=verify-full پذیرفته نمی‌شود."""
    for dsn in ("host=db.cell-01 dbname=hk user=hk_app", "postgresql://hk_app@db.cell-01/hk?sslmode=require"):
        with pytest.raises(InsecureDatabaseConnectionError, match="verify-full"):
            _saas(tmp_path, dsn).runtime_dsn()
    good = "postgresql://hk_app@db.cell-01/hk?sslmode=verify-full&sslrootcert=/run/ca.pem"
    assert _saas(tmp_path, good).runtime_dsn() == good


@pytest.mark.parametrize(
    ("dsn", "ok"),
    [
        ("host=/var/run/postgresql dbname=hk", True),
        ("postgresql://hk_app@postgres/hk", True),  # سرویس داخلی Docker
        ("postgresql://hk_app@localhost/hk", True),
        ("postgresql://hk_app@db.example.ir/hk", False),
        ("postgresql://hk_app@10.0.0.5/hk", False),
    ],
)
def test_onprem_db_only_local_or_internal(dsn: str, *, ok: bool) -> None:
    if ok:
        check_dsn_transport(dsn, "onprem")
    else:
        with pytest.raises(InsecureDatabaseConnectionError):
            check_dsn_transport(dsn, "onprem")


def test_migrate_never_goes_through_pgbouncer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HK_T_DSN", "postgresql://hk_migrator@pgbouncer:6432/hk")
    via_bouncer = Settings(deployment="dev", role=Role.MIGRATE, db=_db(via_pgbouncer=True))
    with pytest.raises(ValueError, match="url_direct"):
        via_bouncer.migrate_dsn()
    monkeypatch.setenv("HK_T_DIRECT", "postgresql://hk_migrator@postgres:5432/hk")
    direct = Settings(
        deployment="dev",
        role=Role.MIGRATE,
        db=DbSettings(
            url_primary=SecretRef.parse("env://HK_T_DSN"),
            url_direct=SecretRef.parse("env://HK_T_DIRECT"),
            via_pgbouncer=True,
        ),
    )
    assert direct.migrate_dsn().endswith("postgres:5432/hk")


def test_rejects_bad_timezone_and_egress_host() -> None:
    with pytest.raises(ValidationError) as exc:
        Settings(
            deployment="dev", role=Role.API, db=_db(), timezone="Mars/Olympus", egress_allowlist=frozenset({"x y"})
        )
    assert "unknown timezone" in str(exc.value)
    assert "not a hostname" in str(exc.value)


def test_dump_shows_references_not_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HK_T_DSN", "postgresql://hk_app:very-secret@db/hk")
    dumped = Settings(deployment="dev", role=Role.API, db=_db()).model_dump_json()
    assert "env://HK_T_DSN" in dumped
    assert "very-secret" not in dumped


def test_settings_are_frozen() -> None:
    settings = Settings(deployment="dev", role=Role.API, db=_db())
    with pytest.raises(ValidationError):
        settings.role = Role.WORKER  # type: ignore[misc]
