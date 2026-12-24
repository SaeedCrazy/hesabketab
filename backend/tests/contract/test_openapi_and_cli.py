"""قرارداد OpenAPI commitشده (job «openapi»؛ ۰۱ §۵-۲۲-۴) و رفتار فرمان `hk`."""

from __future__ import annotations

import json
import traceback
from pathlib import Path
from typing import Any

import pytest
import typer
from pydantic import ValidationError
from typer.testing import CliRunner

from hesabketab.app import create_app_from_env
from hesabketab.cli import EXIT_CONFIG, EXIT_NOT_IMPLEMENTED, app
from hesabketab.cli._unbuilt import UNBUILT
from hesabketab.kernel.db.sqlfiles import backend_root
from hesabketab.kernel.modules import Plane

runner = CliRunner()
OPENAPI = {Plane.DATA: "data-plane.v1.json", Plane.CONTROL: "control-plane.v1.json"}


@pytest.mark.parametrize("plane", list(Plane))
def test_committed_openapi_is_current(plane: Plane) -> None:
    committed = backend_root() / "openapi" / OPENAPI[plane]
    result = runner.invoke(app, ["openapi", "export", "--plane", plane.value, "--check", str(committed)])
    assert result.exit_code == 0, f"{committed} is stale: hk codegen all"


def test_check_without_a_file_covers_both_planes() -> None:
    result = runner.invoke(app, ["openapi", "export", "--check"])
    assert result.exit_code == 0, result.output


def test_openapi_is_3_1_with_health_paths() -> None:
    doc = json.loads((backend_root() / "openapi" / OPENAPI[Plane.DATA]).read_text(encoding="utf-8"))
    assert doc["openapi"].startswith("3.1")
    assert {"/api/v1/system/health/live", "/api/v1/system/health/ready"} <= set(doc["paths"])


def test_openapi_check_detects_drift(tmp_path: Path) -> None:
    stale = tmp_path / "data.json"
    stale.write_text("{}\n", encoding="utf-8")
    result = runner.invoke(app, ["openapi", "export", "--check", str(stale)])
    assert result.exit_code == 1


@pytest.mark.parametrize("path", UNBUILT, ids=" ".join)
def test_a_command_is_either_built_or_fails_loudly(path: tuple[str, ...]) -> None:
    """فرمانی که فایل خود را دارد جای بدلش را گرفته است؛ بقیه با پیام روشن و کد 69 تمام می‌شوند."""
    command: Any = typer.main.get_command(app)
    for name in path:
        command = command.commands[name]
    if command.help != "Not built yet.":
        return
    result = runner.invoke(app, list(path))
    assert result.exit_code == EXIT_NOT_IMPLEMENTED
    assert "not built yet" in result.output


@pytest.mark.parametrize("path", [("lint", "routes"), ("lint", "events")], ids=" ".join)
def test_the_lints_of_this_repository_are_green(path: tuple[str, ...]) -> None:
    result = runner.invoke(app, list(path))
    assert result.exit_code == 0, result.output


def test_lint_modules_lists_every_module() -> None:
    result = runner.invoke(app, ["lint", "modules"])
    assert result.exit_code == 0
    for name in ("ref", "core", "ledger", "pos", "assistant", "platform"):
        assert f" {name} " in result.output


def test_lint_arch_is_green() -> None:
    result = runner.invoke(app, ["lint", "arch"])
    assert result.exit_code == 0, result.output


def test_serve_refuses_non_http_roles_and_bad_config(monkeypatch: pytest.MonkeyPatch) -> None:
    assert runner.invoke(app, ["serve", "--role", "worker"]).exit_code == EXIT_CONFIG
    monkeypatch.delenv("HK_DB__URL_PRIMARY", raising=False)
    monkeypatch.setenv("HK_DEPLOYMENT", "dev")
    monkeypatch.setenv("HK_CONFIG_FILE", "/nonexistent/hesabketab.toml")
    result = runner.invoke(app, ["serve", "--role", "api"])
    assert result.exit_code == EXIT_CONFIG
    assert "data plane requires db" in result.output


_SECRET = "Sup3rS3cretPw"
_LITERAL_DSN = f"postgresql://hk_app:{_SECRET}@db/hk"


@pytest.fixture
def _literal_secret_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HK_CONFIG_FILE", "/nonexistent/hesabketab.toml")
    monkeypatch.setenv("HK_DEPLOYMENT", "dev")
    monkeypatch.setenv("HK_ROLE", "api")
    monkeypatch.setenv("HK_DB__URL_PRIMARY", "env://HK_T_DSN")


@pytest.mark.usefixtures("_literal_secret_config")
@pytest.mark.parametrize("argv", [["config", "check"], ["serve"], ["migrate"]], ids=" ".join)
@pytest.mark.parametrize(
    "variable",
    ["HK_DB__URL_PRIMARY", "HK_DB__URL_REPLICA", "HK_DB__URL_DIRECT", "HK_VALKEY_URL", "HK_GLITCHTIP_DSN", "HK_DB"],
)
def test_cli_never_prints_a_literal_secret(monkeypatch: pytest.MonkeyPatch, argv: list[str], variable: str) -> None:
    """DSN با رمز به‌جای SecretRef: پیام مسیر فیلد و دلیل را دارد، نه مقدار را."""
    monkeypatch.setenv(variable, _LITERAL_DSN)
    result = runner.invoke(app, argv)
    assert result.exit_code == EXIT_CONFIG, result.output
    assert _SECRET not in result.output
    assert _SECRET not in str(result.exception)
    assert "invalid configuration" in result.output
    assert variable.removeprefix("HK_").lower().replace("__", ".") in result.output


@pytest.mark.usefixtures("_literal_secret_config")
def test_uvicorn_factory_traceback_has_no_literal_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HK_DB__URL_PRIMARY", _LITERAL_DSN)
    with pytest.raises(ValidationError) as caught:
        create_app_from_env()
    text = "".join(traceback.format_exception(caught.value))
    assert "db.url_primary" in text
    assert _SECRET not in text


def test_broken_config_file_is_a_config_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    broken = tmp_path / "hesabketab.toml"
    broken.write_text(f'[db]\nurl_primary = "{_LITERAL_DSN}\n', encoding="utf-8")
    monkeypatch.setenv("HK_CONFIG_FILE", str(broken))
    result = runner.invoke(app, ["config", "check"])
    assert result.exit_code == EXIT_CONFIG
    assert "invalid configuration" in result.output
    assert _SECRET not in result.output


def test_config_check_prints_references_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HK_CONFIG_FILE", "/nonexistent/hesabketab.toml")
    monkeypatch.setenv("HK_DEPLOYMENT", "dev")
    monkeypatch.setenv("HK_ROLE", "api")
    monkeypatch.setenv("HK_DB__URL_PRIMARY", "env://HK_T_DSN")
    monkeypatch.setenv("HK_T_DSN", "postgresql://hk_app:do-not-print@db/hk")
    result = runner.invoke(app, ["config", "check"])
    assert result.exit_code == 0, result.output
    assert "env://HK_T_DSN" in result.output
    assert "do-not-print" not in result.output
