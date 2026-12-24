"""ابزارهای `kernel/db` بی پایگاه داده: تکرار، تابع SQL، نسخهٔ خوش‌بینانه، GUC، ممیزی، outbox و engineها."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from types import NoneType
from typing import Any, ClassVar, cast
from uuid import UUID

import pytest
from sqlalchemy import Date, Integer, Uuid, column, table
from sqlalchemy.exc import DBAPIError
from structlog.testing import capture_logs
from tests.support.doubles import USER, FakeSession, context, db_error, fake_uow
from tests.support.problems import raises_problem

from hesabketab.contracts.events import DomainEvent
from hesabketab.kernel.context import Impersonation, Principal, TxMode
from hesabketab.kernel.db.audit import MAX_DETAILS_BYTES, MAX_REASON_CHARS, AuditEntry, insert_audit
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.fn import DbFn, call_many, call_one
from hesabketab.kernel.db.guc import (
    GUC_OPTION,
    UOW_ONLY_GUCS,
    UOW_TOKEN,
    UnregisteredGucError,
    check_guc,
    configure_gucs,
    reject_foreign_set,
)
from hesabketab.kernel.db.outbox import insert_events, pending_event
from hesabketab.kernel.db.retry import MAX_ATTEMPTS, is_retryable, run_with_retry, will_be_retried
from hesabketab.kernel.db.versioned import update_versioned
from hesabketab.kernel.http.db_errors import map_db_error
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.modules import GucSpec, Role
from hesabketab.kernel.settings import DbSettings, SecretRef, Settings

ID = UUID(int=9)

# ---------------------------------------------------------------- تکرار


class Flaky:
    """`failures` بار شکست با `error` و سپس موفقیت."""

    def __init__(self, failures: int, error: Exception) -> None:
        self.failures = failures
        self.error = error
        self.calls = 0

    async def __call__(self) -> str:
        self.calls += 1
        if self.calls <= self.failures:
            raise self.error
        return "done"


def conflict(sqlstate: str) -> ProblemError:
    problem = map_db_error(db_error(sqlstate))
    problem.__cause__ = DBAPIError("UPDATE", None, db_error(sqlstate))
    return problem


@pytest.mark.parametrize("sqlstate", ["40001", "40P01"])
async def test_conflicts_are_retried_with_jitter(sqlstate: str) -> None:
    waits: list[object] = []

    async def sleep(seconds: object) -> None:
        waits.append(seconds)

    attempt = Flaky(MAX_ATTEMPTS - 1, conflict(sqlstate))
    with capture_logs() as logs:
        assert await run_with_retry(attempt, retry_safe=True, sleep=sleep) == "done"
    assert attempt.calls == MAX_ATTEMPTS
    assert len(waits) == MAX_ATTEMPTS - 1
    assert all(isinstance(w, float) and 0.02 <= w <= 0.2 for w in waits)
    assert [e["attempt"] for e in logs] == [1, 2]


@pytest.mark.parametrize(
    ("error", "safe", "calls"),
    [
        (conflict("40001"), True, 3),
        (conflict("40001"), False, 1),
        (conflict("23505"), True, 1),
        (ValueError(), True, 1),
    ],
)
async def test_retry_gives_up(error: Exception, safe: bool, calls: int) -> None:
    async def sleep(seconds: object) -> None: ...

    attempt = Flaky(99, error)
    with pytest.raises(type(error)):
        await run_with_retry(attempt, retry_safe=safe, sleep=sleep)
    assert attempt.calls == calls


async def test_only_the_last_attempt_is_final() -> None:
    """`will_be_retried` در هر تلاش: تا آخرین بار «بله»، و بیرون از `run_with_retry` همیشه «نه»."""
    seen: list[bool] = []

    async def sleep(seconds: object) -> None: ...

    async def attempt() -> None:
        seen.append(will_be_retried(conflict("40001")))
        assert not will_be_retried(ValueError())
        raise conflict("40001")

    for safe in (True, False):
        with raises_problem(ErrorCode.CONCURRENCY_CONFLICT):
            await run_with_retry(attempt, retry_safe=safe, sleep=sleep)
    assert seen == [True, True, False, False]
    assert not will_be_retried(conflict("40001"))


def test_only_database_conflicts_are_retryable() -> None:
    assert is_retryable(db_error("40P01"))
    assert not is_retryable(ProblemError(ErrorCode.CONCURRENCY_CONFLICT))
    assert not is_retryable(RuntimeError())


# ---------------------------------------------------------------- تابع SQL


@dataclass(frozen=True, slots=True)
class Totals:
    debit: Decimal
    credit: Decimal


POST: DbFn[UUID] = DbFn("ledger.post", {"p_journal": Uuid(), "p_on": Date()}, UUID)
TOTALS: DbFn[Totals] = DbFn("ledger.totals", {"p_year": Uuid()}, Totals)
LINES: DbFn[int] = DbFn("ledger.lines", {}, int, many=True)


async def test_functions_are_called_by_parameter_name() -> None:
    session = FakeSession({"ledger.post": [{"post": ID}]})
    assert await call_one(fake_uow(session=session), POST, p_journal=ID, p_on=date(2026, 3, 21)) == ID
    assert session.log == ["SELECT ledger.post(p_journal => :p_journal, p_on => :p_on)"]


async def test_rows_become_dataclasses() -> None:
    row = {"debit": Decimal(5), "credit": Decimal(5)}
    session = FakeSession({"ledger.totals": [row], "ledger.lines": [{"n": 1}, {"n": 2}]})
    uow = fake_uow(session=session)
    assert await call_one(uow, TOTALS, p_year=ID) == Totals(**row)
    assert await call_many(uow, LINES) == [1, 2]
    assert session.log == ["SELECT * FROM ledger.totals(p_year => :p_year)", "SELECT * FROM ledger.lines()"]


async def test_wrong_use_of_a_function_fails_loudly() -> None:
    uow = fake_uow()
    with pytest.raises(TypeError, match="takes exactly"):
        await call_one(uow, POST, p_journal=ID)
    with pytest.raises(TypeError, match="use call_many"):
        await call_one(uow, LINES)
    with pytest.raises(TypeError, match="use call_one"):
        await call_many(uow, TOTALS, p_year=ID)
    with pytest.raises(LookupError, match="returned 0 rows"):
        await call_one(uow, TOTALS, p_year=ID)
    DbFn("core.touch", {}, NoneType)
    with pytest.raises(ValueError, match="invalid SQL function"):
        DbFn("core.touch; drop", {}, int)
    with pytest.raises(ValueError, match="invalid SQL function"):
        DbFn("core.touch", {"p x": Integer()}, int)
    with pytest.raises(TypeError, match="scalar type or a dataclass"):
        DbFn("core.touch", {}, object)


# ---------------------------------------------------------------- هم‌روندی خوش‌بینانه

COMPANY = table("company", column("id", Uuid), column("name"), column("row_version", Integer), schema="core")


async def test_update_versioned_returns_the_new_row() -> None:
    session = FakeSession({"UPDATE core.company": [{"id": ID, "name": "ب", "row_version": 4}]})
    row = await update_versioned(fake_uow(session=session), COMPANY, id=ID, expected_version=3, values={"name": "ب"})
    assert row["row_version"] == 4
    (statement,) = session.log
    assert "WHERE core.company.id = :id_1 AND core.company.row_version = :row_version_1" in statement
    assert statement.endswith("RETURNING core.company.id, core.company.name, core.company.row_version")


@pytest.mark.parametrize(
    ("version", "exists", "code"),
    [
        (None, True, ErrorCode.CONCURRENCY_PRECONDITION_REQUIRED),
        (3, True, ErrorCode.CONCURRENCY_STALE),
        (3, False, ErrorCode.RESOURCE_NOT_FOUND),
    ],
)
async def test_update_versioned_conflicts(version: int | None, exists: bool, code: ErrorCode) -> None:
    session = FakeSession({"SELECT core.company.id": [{"id": ID}] if exists else []})
    with raises_problem(code):
        await update_versioned(
            fake_uow(session=session), COMPANY, id=ID, expected_version=version, values={"name": "x"},
            returning=[COMPANY.c.id],
        )  # fmt: skip


async def test_update_versioned_needs_a_change() -> None:
    with pytest.raises(ValueError, match="at least one value"):
        await update_versioned(fake_uow(), COMPANY, id=ID, expected_version=1, values={})


# ---------------------------------------------------------------- GUC


@pytest.mark.parametrize(
    "statement",
    [
        "SET app.tenant_id = 'x'",
        "  set local search_path = core",
        "SELECT 1; SET ROLE postgres",
        "RESET ALL",
        "SELECT set_config('app.tenant_id', 'x', false)",
        "SELECT pg_catalog.set_config ('a', 'b', true)",
        "/* note */ SET ROLE hk_migrator",
        "/* outer /* inner */ still a comment */ SET app.tenant_id = 'x'",
        "-- note\nSET app.tenant_id = 'x'",
        "SELECT set_config/**/('app.tenant_id', 'x', false)",
        "SELECT \"set_config\"('app.tenant_id', 'x', false)",
        "SELECT U&\"set\\005fconfig\"('app.tenant_id', 'x', false)",
        "DO $$ BEGIN PERFORM set_config('app.tenant_id', 'x', false); END $$",
        "DO $x$ BEGIN EXECUTE 'SE' || 'T app.tenant_id = 1'; END $x$",
        "UPDATE pg_settings SET setting = 'x' WHERE name = 'app.tenant_id'",
        "update only pg_catalog.pg_settings set setting = 'x'",
        "SELECT E'\\'' ; SET app.tenant_id = 'x'",
        "SELECT 'it''s'; RESET app.tenant_id",
        "SET SESSION CHARACTERISTICS AS TRANSACTION READ WRITE",
        "DISCARD ALL",
        "ALTER ROLE CURRENT_USER SET app.tenant_id = 'x'",
    ],
)
def test_foreign_set_is_rejected(statement: str) -> None:
    with pytest.raises(UnregisteredGucError):
        reject_foreign_set(statement, {})
    with pytest.raises(UnregisteredGucError):
        reject_foreign_set(statement, {GUC_OPTION: object()})
    reject_foreign_set(statement, {GUC_OPTION: UOW_TOKEN})


@pytest.mark.parametrize(
    "statement",
    [
        "SET TRANSACTION ISOLATION LEVEL SERIALIZABLE",
        "SET CONSTRAINTS ALL IMMEDIATE",
        "UPDATE core.company SET name = 'x'",
        "SELECT current_setting('app.tenant_id')",
        "SELECT reset_at FROM core.x",
        "SELECT 'a; SET ROLE x'",
        "SELECT $q$; RESET ALL$q$, 1",
        "SELECT E'\\'; SET x = 1'",
        "SELECT 1 -- ; SET x = 1",
        "SELECT 1 /* ; SET x = 1 */",
        "INSERT INTO core.x (note) VALUES ('') ON CONFLICT (id) DO UPDATE SET note = 'set_config('",
        "DO $$ BEGIN RAISE EXCEPTION 'x' USING ERRCODE = '40001'; END $$",
        "ALTER TABLE core.x ADD COLUMN y text",
    ],
)
def test_ordinary_statements_pass(statement: str) -> None:
    reject_foreign_set(statement, {})


def test_only_registered_gucs_and_values() -> None:
    configure_gucs([GucSpec("hk.redenomination", "on"), GucSpec("app.tenant_id", ".*")])
    try:
        check_guc("hk.redenomination", "on")
        for name, value in (("hk.redenomination", "on2"), ("hk.unknown", "on"), ("app.tenant_id", str(ID))):
            with pytest.raises(UnregisteredGucError):
                check_guc(name, value)
        assert "app.tenant_id" in UOW_ONLY_GUCS
    finally:
        configure_gucs([])
    with pytest.raises(UnregisteredGucError):
        check_guc("hk.redenomination", "on")


# ---------------------------------------------------------------- ممیزی و رویداد


async def audited(ctx_overrides: Mapping[str, Any]) -> Mapping[str, Any]:
    session = FakeSession()
    entry = AuditEntry(
        action="ledger.journal.post",
        resource_id=ID,
        details={"changes": {"total": [Decimal("1.50"), Decimal(2)]}},
        occurred_at=datetime(2026, 3, 20, 20, 30, tzinfo=UTC),
    )
    await insert_audit(cast("Any", session), context(**ctx_overrides), [entry, AuditEntry(action="core.x")])
    return session.statements[0].params


async def test_audit_rows_are_canonical_json() -> None:
    params = await audited({"user_agent": "a" * 600})
    rows = json.loads(params["rows"])
    assert [r["ord"] for r in rows] == [0, 1]
    assert rows[0]["details"] == '{"changes":{"total":["1.5","2"]}}'
    assert rows[0]["occurred_at"] == "2026-03-20T20:30:00Z"
    assert (rows[1]["details"], rows[1]["occurred_at"]) == ("{}", None)
    assert len(params["user_agent"]) == 512


async def test_audit_actor() -> None:
    support = Impersonation(UUID(int=1), UUID(int=2), "reseller", "read_write")
    service = Principal(kind="service", user_id=USER, api_key_id=ID)
    assert (await audited({}))["actor_kind"] == "user"
    assert (await audited({"actor_via": "assistant"}))["actor_kind"] == "assistant"
    by_key = await audited({"principal": service})
    assert (by_key["actor_kind"], by_key["api_key_id"]) == ("service", ID)
    by_staff = await audited({"impersonation": support, "actor_via": "assistant"})
    assert (by_staff["actor_kind"], by_staff["act_staff_id"]) == ("platform_staff", UUID(int=2))


def test_audit_entry_is_checked_at_the_call_site() -> None:
    for action in ("Post", "ledger", "ledger.journal.", "a.b.c.d.e.f"):
        with pytest.raises(ValueError, match="invalid audit action"):
            AuditEntry(action=action)
    with pytest.raises(ValueError, match="details exceed"):
        AuditEntry(action="core.x", details={"text": "ا" * (MAX_DETAILS_BYTES // 2)})
    with pytest.raises(TypeError, match="float"):
        AuditEntry(action="core.x", details={"amount": 1.5})


def test_audit_text_is_always_storable() -> None:
    """متن کاربر ردیف ممیزی را نمی‌اندازد: بلند بریده می‌شود و نویسهٔ نپذیرفتنی U+FFFD می‌شود."""
    entry = AuditEntry(action="core.x", reason="\x00\ud800" + "ب" * 3000, details={"k\x00": [ID, {"n": "\udc00ا"}]})
    assert entry.reason == "\ufffd\ufffd" + "ب" * (MAX_REASON_CHARS - 2)
    assert entry.details == {"k\ufffd": [str(ID), {"n": "\ufffdا"}]}
    assert AuditEntry(action="core.x", reason="دلیل").reason == "دلیل"


class Posted(DomainEvent):
    EVENT_TYPE: ClassVar[str] = "ledger.journal.posted"
    VERSION: ClassVar[int] = 2
    total: str


class Rated(DomainEvent):
    EVENT_TYPE: ClassVar[str] = "ledger.journal.rated"
    rate: float


class Counted(DomainEvent):
    EVENT_TYPE: ClassVar[str] = "ledger.journal.counted"
    entries: int


async def test_events_are_frozen_when_recorded() -> None:
    session = FakeSession()
    pending = pending_event(Posted(total="15"), aggregate_type="ledger.journal", aggregate_id=ID, company_id=None)
    assert (pending.version, pending.payload) == (2, '{"total":"15"}')
    await insert_events(cast("Any", session), context(), [pending, replace(pending, version=1)], causation_id=None)
    params = session.statements[0].params
    assert params["headers"] == '{"correlation_id":"req-0001"}'
    assert [(r["ord"], r["event_version"]) for r in json.loads(params["rows"])] == [(0, 2), (1, 1)]


def test_bad_events_are_rejected() -> None:
    class Unnamed(DomainEvent):
        EVENT_TYPE: ClassVar[str] = "posted"

    with pytest.raises(ValueError, match="invalid event type"):
        pending_event(Unnamed(), aggregate_type="x", aggregate_id=ID, company_id=None)
    with pytest.raises(TypeError, match="float"):
        pending_event(Rated(rate=0.5), aggregate_type="x", aggregate_id=ID, company_id=None)


def test_a_number_that_a_receiver_would_round_is_refused_when_the_event_is_recorded() -> None:
    """وگرنه تحویل uplink هر بار هنگام امضا می‌شکست و رویداد ثبت‌شده هیچ‌وقت به مقصد نمی‌رسید."""
    largest = pending_event(Counted(entries=2**53 - 1), aggregate_type="x", aggregate_id=ID, company_id=None)
    assert largest.payload == '{"entries":9007199254740991}'
    with pytest.raises(ValueError, match="9007199254740992"):
        pending_event(Counted(entries=2**53), aggregate_type="x", aggregate_id=ID, company_id=None)


# ---------------------------------------------------------------- engine


def router(monkeypatch: pytest.MonkeyPatch, **urls: str) -> DbRouter:
    for name, dsn in urls.items():
        monkeypatch.setenv(f"HK_T_{name.upper()}", dsn)
    refs = {f"url_{name}": SecretRef.parse(f"env://HK_T_{name.upper()}") for name in urls}
    settings = Settings(deployment="test", role=Role.WORKER, db=DbSettings(**refs))  # type: ignore[arg-type]
    return DbRouter(settings)


async def test_reports_use_the_replica_when_there_is_one(monkeypatch: pytest.MonkeyPatch) -> None:
    one = router(monkeypatch, primary="host=db dbname=hk")
    assert one.engine("local", TxMode.REPORT) is one.engine("local", TxMode.WRITE) is one.primary
    with pytest.raises(RuntimeError, match="no hk_dispatcher connection"):
        _ = one.dispatcher
    three = router(monkeypatch, primary="host=db", replica="host=replica", dispatcher="host=db user=hk_dispatcher")
    assert three.engine("local", TxMode.REPORT) is not three.primary
    assert three.engine("local", TxMode.READ) is three.primary
    assert three.dispatcher is not three.primary
    with pytest.raises(RuntimeError, match="belongs to cell 'cell-02'"):
        three.engine("cell-02", TxMode.READ)
    await one.dispose()
    await three.dispose()
