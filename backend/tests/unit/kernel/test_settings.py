"""پیکربندی (۰۱ D-18، §۵-۲۰؛ INV-SEC-01، INV-ARCH-11)."""

from __future__ import annotations

import traceback
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from hesabketab.kernel.http.settings import HttpSettings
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
        http=HttpSettings(trusted_proxies=()),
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
    with pytest.raises(SecretResolutionError, match="KeyManager"):
        SecretRef.parse("openbao://kv/cells/cell-01/db#dsn").resolve()


def test_data_plane_requires_db() -> None:
    with pytest.raises(ValidationError, match="data plane requires db"):
        Settings(deployment="dev", role=Role.API)


@pytest.mark.inv("INV-ARCH-11")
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


@pytest.mark.inv("INV-SEC-01")
def test_reject_insecure_db_tls_in_saas(tmp_path: Path) -> None:
    """INV-SEC-01: در SaaS هیچ اتصال پایگاه داده‌ای بدون sslmode=verify-full پذیرفته نمی‌شود."""
    for number, mode in enumerate((None, "disable", "allow", "prefer", "require", "verify-ca", "VERIFY-FULL")):
        dsns = [f"host=db.cell-01 dbname=hk user=hk_app{f' sslmode={mode}' if mode else ''}",
                f"postgresql://hk_app@db.cell-01/hk{f'?sslmode={mode}' if mode else ''}"]  # fmt: skip
        for form, dsn in enumerate(dsns):
            folder = tmp_path / f"{number}-{form}"
            folder.mkdir()
            with pytest.raises(InsecureDatabaseConnectionError, match="verify-full"):
                _saas(folder, dsn).runtime_dsn()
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
        # RC-13: libpq به hostaddr وصل می‌شود، نه به host
        ("host=localhost hostaddr=127.0.0.1 dbname=hk", True),
        ("host=postgres hostaddr=::1 dbname=hk", True),
        ("host=localhost hostaddr=203.0.113.9 dbname=hk", False),
        ("postgresql://localhost/hk?hostaddr=203.0.113.9", False),
        ("host=localhost,localhost hostaddr=127.0.0.1,203.0.113.9 dbname=hk", False),
        ("hostaddr=203.0.113.9 dbname=hk", False),
        ("service=prod", False),
        ("host=localhost service=prod dbname=hk", False),
        ("dbname=hk user=hk_app", False),  # بی host: مقصد از PGHOST می‌آید
        ("postgresql:///hk", False),
        ("host=localhost,db.example.ir dbname=hk", False),
        ("host=167772165 dbname=hk", False),  # 10.0.0.5 به شکل عدد
        ("host=0x0a000005 dbname=hk", False),
    ],
)
@pytest.mark.parametrize("deployment", ["onprem", "edge"])
def test_onprem_db_only_local_or_internal(deployment: str, dsn: str, *, ok: bool) -> None:
    if ok:
        check_dsn_transport(dsn, deployment)
    else:
        with pytest.raises(InsecureDatabaseConnectionError):
            check_dsn_transport(dsn, deployment)


@pytest.mark.parametrize("name", ["PGHOSTADDR", "PGSERVICE"])
def test_onprem_refuses_environment_that_redirects_libpq(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setenv(name, "203.0.113.9")
    with pytest.raises(InsecureDatabaseConnectionError, match=name):
        check_dsn_transport("host=localhost dbname=hk", "onprem")
    check_dsn_transport("host=localhost dbname=hk", "dev")


_PASSWORD_WITH_AT = "Sup3r@S3cret.Pw"  # libpq رمز را تا نخستین «@» می‌خواند؛ بقیه‌اش جزو میزبان می‌شود


@pytest.mark.parametrize(
    "dsn",
    [f"postgresql://hk_app:{_PASSWORD_WITH_AT}@db/hk", "postgresql://hk_app:Sup3rS3cret@db/hk?bogus=1", "Sup3rS3cret"],
)
def test_transport_errors_never_repeat_the_dsn(dsn: str) -> None:
    with pytest.raises(InsecureDatabaseConnectionError) as caught:
        check_dsn_transport(dsn, "onprem")
    assert "S3cret" not in "".join(traceback.format_exception(caught.value))


_SECRET_FIELDS = [
    "db.url_primary",
    "db.url_replica",
    "db.url_direct",
    "db.url_dispatcher",
    "valkey_url",
    "glitchtip_dsn",
]


@pytest.mark.parametrize("field", _SECRET_FIELDS)
@pytest.mark.parametrize("literal", ["postgresql://hk_app:Sup3rS3cretPw@db/hk", "Sup3rS3cretPw", "Sup3rS3cretPw://x"])
def test_validation_error_text_never_has_the_literal_secret(field: str, literal: str) -> None:
    values: dict[str, Any] = {"db": {"url_primary": "env://HK_T_DSN"}}
    section, _, name = field.partition(".")
    if name:
        values["db"][name] = literal
    else:
        values[section] = literal
    with pytest.raises(ValidationError) as caught:
        Settings(deployment="dev", role=Role.API, **values)
    assert "Sup3rS3cretPw" not in str(caught.value)
    assert field in str(caught.value)
    if name:
        with pytest.raises(ValidationError) as nested:
            DbSettings.model_validate(values["db"])
        assert "Sup3rS3cretPw" not in str(nested.value)


def test_every_secret_field_is_covered_by_the_leak_test() -> None:
    found = {f"db.{n}" for n, f in DbSettings.model_fields.items() if "SecretRef" in str(f.annotation)}
    found |= {n for n, f in Settings.model_fields.items() if "SecretRef" in str(f.annotation)}
    assert found == set(_SECRET_FIELDS)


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
