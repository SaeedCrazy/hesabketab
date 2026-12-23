"""نگاشت خطای پایگاه داده به کاتالوگ (INV-API-14؛ ۰۱ §۵-۵): جدول SQLSTATE، پیام `HK_*`، قید و پارامتر."""

from __future__ import annotations

import psycopg
import pytest
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from structlog.testing import capture_logs
from tests.support.doubles import db_error

from hesabketab.kernel.http import db_errors
from hesabketab.kernel.http.db_errors import map_db_error, resolve_message
from hesabketab.kernel.http.errors import CATALOG, ErrorCode, ProblemError


@pytest.mark.inv("INV-API-14")
@pytest.mark.parametrize(
    ("sqlstate", "code", "status"),
    [
        ("40001", ErrorCode.CONCURRENCY_CONFLICT, 409),
        ("40P01", ErrorCode.CONCURRENCY_CONFLICT, 409),
        ("55P03", ErrorCode.CONCURRENCY_LOCKED, 409),
        ("57014", ErrorCode.REQUEST_TIMEOUT, 503),
        ("23505", ErrorCode.CONFLICT_DUPLICATE, 409),
        ("23P01", ErrorCode.CONFLICT_DUPLICATE, 409),
        ("25006", ErrorCode.TENANT_READ_ONLY, 423),
        ("42501", ErrorCode.INTERNAL_TENANT_ISOLATION, 500),
        ("53300", ErrorCode.DB_BUSY, 503),
        ("53400", ErrorCode.DB_BUSY, 503),
        ("57P01", ErrorCode.DB_UNAVAILABLE, 503),
        ("57P03", ErrorCode.DB_UNAVAILABLE, 503),
        ("08006", ErrorCode.DB_UNAVAILABLE, 503),
        ("", ErrorCode.DB_UNAVAILABLE, 503),
        ("22001", ErrorCode.VALIDATION_FAILED, 422),
        ("22003", ErrorCode.VALIDATION_FAILED, 422),
        ("22007", ErrorCode.VALIDATION_FAILED, 422),
        ("22008", ErrorCode.VALIDATION_FAILED, 422),
        ("22021", ErrorCode.VALIDATION_FAILED, 422),
        ("22P02", ErrorCode.VALIDATION_FAILED, 422),
        ("22P05", ErrorCode.VALIDATION_FAILED, 422),
        ("22012", ErrorCode.INTERNAL_UNEXPECTED, 500),
        ("42P01", ErrorCode.INTERNAL_UNEXPECTED, 500),
    ],
)
def test_sqlstate_mapping_table(sqlstate: str, code: ErrorCode, status: int) -> None:
    for error in (db_error(sqlstate, "x"), DBAPIError("SELECT 1", None, db_error(sqlstate, "x"))):
        problem = map_db_error(error)
        assert problem.code is code
        assert CATALOG[code].status == status


def test_every_mapped_sqlstate_is_reachable() -> None:
    for code, definition in CATALOG.items():
        for sqlstate in definition.db_sqlstates:
            assert map_db_error(db_error(sqlstate, "x")).code is code, sqlstate


def test_messages_win_over_the_sqlstate() -> None:
    assert map_db_error(db_error("42501", "HK_LEDGER_PERIOD_CLOSED: x")).code is not ErrorCode.INTERNAL_TENANT_ISOLATION
    for code, definition in CATALOG.items():
        for prefix in definition.db_prefixes:
            name = prefix.replace("*", "ZZZ")
            assert resolve_message(name) is code, prefix


def test_longest_wildcard_wins() -> None:
    wildcards = [p for d in CATALOG.values() for p in d.db_prefixes if p.endswith("*")]
    assert wildcards
    for prefix in wildcards:
        code = resolve_message(prefix[:-1] + "ZZ")
        assert code is not None
        assert prefix in CATALOG[code].db_prefixes


def test_unknown_message_is_a_bug_of_its_module() -> None:
    with capture_logs() as logs:
        assert map_db_error(db_error("P0001", "HK_LEDGER_BRAND_NEW: x")).code.value == "ledger.internal.invariant"
        assert map_db_error(db_error("P0001", "HK_NOWHERE_X: x")).code is ErrorCode.INTERNAL_INVARIANT
    assert [(e["event"], e["message_name"]) for e in logs] == [
        ("db_message_unmapped", "HK_LEDGER_BRAND_NEW"),
        ("db_message_unmapped", "HK_NOWHERE_X"),
    ]


def test_registered_constraint_has_its_own_code(monkeypatch: pytest.MonkeyPatch) -> None:
    named = {c: code for code, d in CATALOG.items() for c in d.db_constraints}
    assert named == db_errors._CONSTRAINT
    monkeypatch.setitem(db_errors._CONSTRAINT, "company_code_key", ErrorCode.CONCURRENCY_CONFLICT)
    mapped = map_db_error(db_error("23505", "duplicate", constraint="company_code_key"))
    assert mapped.code is ErrorCode.CONCURRENCY_CONFLICT


def test_unregistered_constraint_is_reported_by_name() -> None:
    with capture_logs() as logs:
        problem = map_db_error(db_error("23505", "duplicate key", constraint="company_tenant_id_code_key"))
    assert problem.params == {"constraint": "company_tenant_id_code_key"}
    assert logs[0]["event"] == "db_constraint_unmapped"
    assert map_db_error(db_error("23505", "duplicate key")).params == {}


def test_the_database_text_never_reaches_the_client() -> None:
    for sqlstate in ("23505", "22P02", "P0001"):
        problem = map_db_error(db_error(sqlstate, "value 6037991234567893 is bad"))
        assert "6037" not in repr((problem, problem.params, problem.errors, problem.headers))


def test_params_come_from_the_message_when_declared() -> None:
    problem = map_db_error(db_error("25006", "HK_TENANT_READ_ONLY: tenant is suspended; INSERT on core.x"))
    assert (problem.code, problem.params) == (ErrorCode.TENANT_READ_ONLY, {"status": "suspended"})
    immutable = map_db_error(db_error("P0001", "HK_IMMUTABLE: ledger.journal_line rows are append-only"))
    assert immutable.params == {"table": "ledger.journal_line"}


def test_locks_say_when_to_retry() -> None:
    assert map_db_error(db_error("55P03", "x")).headers == {"Retry-After": "2"}
    assert map_db_error(PoolTimeoutError("pool")).headers == {"Retry-After": "2"}
    assert map_db_error(db_error("40001", "x")).headers == {}


def test_field_errors_point_at_the_field() -> None:
    pointed = {d.db_prefixes[0]: d for d in CATALOG.values() if d.db_pointer is not None and d.db_prefixes}
    assert pointed
    for prefix, definition in pointed.items():
        problem = map_db_error(db_error("P0001", prefix.replace("*", "X")))
        assert problem.code is ErrorCode.VALIDATION_FAILED
        assert problem.errors is not None
        assert [(e.pointer, e.code) for e in problem.errors] == [(definition.db_pointer, definition.code)]


def test_isolation_and_assistant_guards_raise_an_alarm() -> None:
    with capture_logs() as logs:
        map_db_error(db_error("42501", "new row violates row-level security policy"))
        map_db_error(db_error("42501", "HK_CORE_ACTOR_VIA: assistant may not post"))
    assert ("tenant_isolation_violation", "critical") in {(e["event"], e["log_level"]) for e in logs}
    assert "assistant_guard_layer2_hit" in {e["event"] for e in logs}


def test_text_the_driver_cannot_send_is_a_validation_error() -> None:
    """درایور U+0000 و جانشین تنها را پیش از فرستادن رد می‌کند؛ خطای کدگذاری دیگر باگ برنامه است."""
    with capture_logs() as logs:
        assert map_db_error(psycopg.DataError("cannot contain NUL")).code is ErrorCode.VALIDATION_FAILED
        with pytest.raises(UnicodeEncodeError) as surrogate:
            "a\ud800".encode()
        assert map_db_error(surrogate.value).code is ErrorCode.VALIDATION_FAILED
    assert [e["event"] for e in logs] == ["db_value_refused"] * 2
    with pytest.raises(UnicodeEncodeError) as ascii_only:
        "ب".encode("ascii")
    assert map_db_error(ascii_only.value).code is ErrorCode.INTERNAL_UNEXPECTED


def test_other_exceptions() -> None:
    known = ProblemError(ErrorCode.AUTH_FORBIDDEN)
    assert map_db_error(known) is known
    assert map_db_error(ValueError("x")).code is ErrorCode.INTERNAL_UNEXPECTED
    assert map_db_error(psycopg.OperationalError("connection refused")).code is ErrorCode.DB_UNAVAILABLE
