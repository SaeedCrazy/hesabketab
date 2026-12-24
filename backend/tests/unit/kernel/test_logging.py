"""پوشاندن راز در لاگ (INV-SEC-02؛ ۰۱ §۵-۱۷): کلید در هر عمق، متن استثنا، query نشانی و لاگ stdlib."""

from __future__ import annotations

import json
import logging
import re
import sys
import time
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import structlog
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import Headers

import hesabketab
from hesabketab.kernel.db.engine import async_engine, migrate_engine
from hesabketab.kernel.observability.logging import (
    REDACTED,
    RedactingFormatter,
    configure_logging,
    is_sensitive_key,
    redact_text,
)

SECRET = "SECRET123"


@pytest.fixture(params=["json", "console"])
def log(request: pytest.FixtureRequest) -> Iterator[Any]:
    configure_logging("INFO", request.param)
    structlog.configure(cache_logger_on_first_use=False)
    yield structlog.get_logger("test")
    structlog.reset_defaults()


@pytest.mark.parametrize(
    "fields",
    [
        {"headers": {"authorization": f"Bearer {SECRET}"}},
        {"headers": Headers({"Authorization": f"Bearer {SECRET}", "Cookie": f"sid={SECRET}"})},
        {"headers": [(b"authorization", f"Bearer {SECRET}".encode())]},
        {"request": {"body": [{"user": {"passphrase": SECRET}}]}},
        {"apikey": SECRET},
        {"apiKey": SECRET},
        {"X-Api-Key": SECRET},
        {"credential": SECRET},
        {"credentials": {"any": SECRET}},
        {"private_key_pem": SECRET},
        {"signing-private-key": SECRET},
        {"accessToken": SECRET},
        {"otp": 123456, "note": "x"},
        {"otp_code": SECRET},
        {"smsOtpCode": SECRET},
        {"totp": 123456},
        {"mfa_response": SECRET},
        {"body": {"recovery_codes": [SECRET, f"{SECRET} 2"]}},
        {"backup_code": SECRET},
        {"verification_code": SECRET},
        {"passcode": SECRET},
        {"assertion": {"clientData": SECRET}},
        {"challenge": SECRET},
        {"webhook_signature": SECRET},
        {"totp_seed": SECRET},
        {"token_value": SECRET},
        {"refresh_tokens": [SECRET]},
        {"message_text": f"body={{'otp_code': '{SECRET}', 'recovery_codes': ['{SECRET}', 'x {SECRET}']}}"},
        {"form": f"mobile=x&otp_code={SECRET}&totp={SECRET}"},
        {"cut_text": f"{{'token': 'first {SECRET}"},
        {"url": f"https://files.example.ir/a?x=1&token={SECRET}&y=2"},
        {"url": f"/api/v1/files?access_token={SECRET}"},
        {"dsn_text": f"connect postgresql://hk_app:{SECRET}@db/hk failed"},
        {"conninfo": f"host=db user=hk_app password={SECRET}"},
        {"info": f"sent Authorization: Bearer {SECRET}"},
        {"obj": type("Req", (), {"__repr__": lambda _: f"Req(headers={{'authorization': 'Bearer {SECRET}'}})"})()},
    ],
    ids="-".join,
)
def test_secret_never_reaches_the_output(log: Any, capsys: pytest.CaptureFixture[str], fields: dict[str, Any]) -> None:
    log.info("event", **fields)
    out = capsys.readouterr().out
    assert SECRET not in out
    assert "123456" not in out
    assert "REDACTED" in out


def test_exception_text_is_redacted_after_formatting(log: Any, capsys: pytest.CaptureFixture[str]) -> None:
    """متن استثنا هنگام قالب‌بندی ساخته می‌شود؛ پوشاندن باید پس از آن باشد."""
    engine = create_engine("sqlite://")  # بی hide_parameters، تا خود پوشاندن سنجیده شود
    query, params = text("SELECT * FROM missing WHERE a = :a AND b = :b"), {"a": SECRET, "b": "[x]\n" + SECRET}
    with engine.connect() as conn, pytest.raises(SQLAlchemyError) as caught:
        conn.execute(query, params)
    engine.dispose()
    assert f"[parameters: ('{SECRET}'" in str(caught.value)
    log.error("query_failed", exc_info=caught.value)
    out = capsys.readouterr().out
    assert "no such table: missing" in out
    assert "[parameters: [REDACTED]]" in out
    assert SECRET not in out


def test_named_parameters_and_postgres_detail_are_redacted() -> None:
    message = (
        '(psycopg.errors.UniqueViolation) duplicate key value violates unique constraint "party_phone_uq"\n'
        f"DETAIL:  Key (tenant_id, phone)=(1, {SECRET}) already exists.\n"
        "CONTEXT:  SQL statement\n"
        f"[SQL: INSERT INTO t VALUES (%(p)s)]\n[parameters: {{'p': '{SECRET}'}}]\n(Background on this error at: x)"
    )
    cleaned = redact_text(message)
    assert SECRET not in cleaned
    assert "party_phone_uq" in cleaned
    assert "CONTEXT:  SQL statement" in cleaned
    assert "[parameters: [REDACTED]]" in cleaned
    row = f"DETAIL:  Failing row contains (1, first line\nsecond {SECRET}).\n[SQL: x]"
    assert SECRET not in redact_text(row)
    assert "[SQL: x]" in redact_text(row)


def test_ordinary_fields_are_unchanged(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO", "json")
    structlog.configure(cache_logger_on_first_use=False)
    fields = {"path": "/api/v1/journals/12?page=2", "count": 3, "ok": True, "none": None, "nested": {"a": [1, "b"]}}
    structlog.get_logger("test").info("journal posted", **fields, amount=Decimal("12.50"))
    record = json.loads(capsys.readouterr().out)
    assert {k: record[k] for k in fields} == fields
    assert record["event"] == "journal posted"
    assert record["amount"] == "Decimal('12.50')"
    structlog.reset_defaults()


@pytest.mark.parametrize("key", ["shipping", "spin", "pinned", "keyboard", "monkey", "tokens_used", "hesabketab.key.x"])
def test_similar_words_are_not_sensitive(key: str) -> None:
    assert not is_sensitive_key(key)


def test_stdlib_records_are_redacted() -> None:
    formatter = RedactingFormatter("%(levelname)s [%(name)s] %(message)s")
    access = logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5000", "GET", f"/api/v1/files?token={SECRET}", "1.1", 200), None,
    )  # fmt: skip
    assert (
        formatter.format(access)
        == f'INFO [uvicorn.access] 127.0.0.1:5000 - "GET /api/v1/files?{REDACTED} HTTP/1.1" 200'
    )
    try:
        raise RuntimeError(f"cannot reach postgresql://hk_app:{SECRET}@db/hk")
    except RuntimeError:
        failed = logging.LogRecord("x", logging.ERROR, __file__, 1, "failed", None, sys.exc_info())
    assert SECRET not in formatter.format(failed)


def test_configured_root_handler_redacts(monkeypatch: pytest.MonkeyPatch) -> None:
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", [])
    monkeypatch.setattr(root, "level", root.level)
    configure_logging("INFO", "json")
    assert [type(h.formatter) for h in root.handlers] == [RedactingFormatter]
    structlog.reset_defaults()


HOSTILE = [
    "token", "a.", "x://a:", "?token", "'token':", "cookie:", " \n", "\nDETAIL: x", "[parameters: ", "'token':'\\",
    "%25", "+", "'otp':[", "1 ", "9 1 2 ", "IR",
]  # fmt: skip


def _fastest(text: str) -> float:
    """زمان پردازندهٔ همین رشته، نه ساعت دیوار: نوبت دادن سیستم‌عامل به کارهای دیگر در آن نیست."""
    times = []
    for _ in range(5):
        started = time.thread_time()
        redact_text(text)
        times.append(time.thread_time() - started)
    return min(times)


@pytest.mark.parametrize("hostile", HOSTILE)
def test_hostile_text_is_redacted_in_linear_time(hostile: str) -> None:
    """طول دو برابر، زمان نزدیک دو برابر؛ درجهٔ دو نزدیک چهار برابر می‌شد. یک میلی‌ثانیه خطای ساعت را می‌پوشاند."""
    short, long = (_fastest((hostile * length)[:length]) for length in (15_000, 60_000))
    assert long < 9 * short + 0.001, (short, long)


def test_a_long_text_is_cut_before_and_after_redaction() -> None:
    """کلاینت طول متن خطا را تعیین می‌کند؛ نه زمان پوشاندن با آن بزرگ می‌شود و نه حجم لاگ، و علت پایان متن می‌ماند."""
    assert _fastest(" \n" * 5_000_000) < 1
    cleaned = redact_text("first " + "x " * 20_000 + "last")
    assert len(cleaned) < 17 * 1024
    assert cleaned.startswith("first x")
    assert cleaned.endswith("x last")
    # شماره‌ای که درست روی مرز بریده می‌شود نیمه نمی‌ماند
    for shift in range(520, 500, -1):
        text = "ب" * (64 * 1024 - shift) + "09123456789 " + "ب" * 2000
        assert "0912" not in redact_text(text)


def test_mapping_keys_are_data_too(log: Any, capsys: pytest.CaptureFixture[str]) -> None:
    log.info("sent", results={"09123456789": "ok", 9123456789: "ok"}, **{"6037991111111112": 1})
    out = capsys.readouterr().out
    for number in ("9123456789", "6037991111111112"):
        assert number not in out
    assert "****6789" in out


def test_bytes_are_read_as_text(log: Any, capsys: pytest.CaptureFixture[str]) -> None:
    log.info("body", raw="موبایل ۰۹۱۲۳۴۵۶۷۸۹".encode(), text=repr("۰۹۱۲۳۴۵۶۷۸۹".encode()))
    out = capsys.readouterr().out
    assert out.count("****6789") == 2


def test_every_engine_hides_parameters() -> None:
    sync = migrate_engine("host=127.0.0.1 port=1")
    asynchronous = async_engine("host=127.0.0.1 port=1", prepare_threshold=5, pool_size=1, application_name="t")
    assert sync.hide_parameters
    assert asynchronous.sync_engine.hide_parameters
    # engine تازه هم باید همین را داشته باشد: هیچ create_engine دیگری در کد نیست
    package = Path(hesabketab.__file__).parent
    calls = {
        path.relative_to(package).as_posix(): re.findall(
            r"\bcreate_(?:async_)?engine\(", path.read_text(encoding="utf-8")
        )
        for path in package.rglob("*.py")
    }
    assert {name: len(found) for name, found in calls.items() if found} == {"kernel/db/engine.py": 2}
