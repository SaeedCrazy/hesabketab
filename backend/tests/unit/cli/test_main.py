"""ورودی فرمان `hk`: خطای پیش‌بینی‌نشده پوشانده چاپ می‌شود و کد خروج خودش را دارد (INV-SEC-02)."""

from __future__ import annotations

import sys

import pytest
import typer

from hesabketab import cli


def run(monkeypatch: pytest.MonkeyPatch, *argv: str) -> object:
    monkeypatch.setattr(sys, "argv", ["hk", *argv])
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    return stopped.value.code


@pytest.mark.inv("INV-SEC-02")
def test_an_unexpected_error_is_printed_redacted(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    password, name, mobile = "SECRET123", "علی", "۰۹۱۲۳۴۵۶۷۸۹"
    root = typer.Typer(pretty_exceptions_enable=cli.app.pretty_exceptions_enable)

    @root.command()
    def broken() -> None:
        try:
            raise ValueError(f"cannot reach postgresql://hk_migrator:{password}@db/hk")
        except ValueError as cause:
            raise RuntimeError(f"row of {mobile}\nDETAIL:  Key (name)=({name})") from cause

    monkeypatch.setattr(cli, "app", root)
    assert run(monkeypatch) == cli.EXIT_UNEXPECTED
    out, error = capsys.readouterr()
    assert out == ""
    for hidden in (password, name, mobile):
        assert hidden not in error
    assert "RuntimeError: row of ****6789" in error  # علت و جای خطا می‌ماند
    assert "in broken" in error


def test_other_exit_codes_are_unchanged(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("HK_CONFIG_FILE", "/nonexistent/hesabketab.toml")
    monkeypatch.setenv("HK_DEPLOYMENT", "moon")
    assert run(monkeypatch, "--help") == 0
    assert run(monkeypatch, "migrate", "--no-such-option") == cli.EXIT_CONFIG
    assert run(monkeypatch, "migrate") == cli.EXIT_CONFIG
    assert "invalid configuration" in capsys.readouterr().err
