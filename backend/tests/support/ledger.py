"""دفتر کل آماده برای آزمون: کدینگ، سال مالی و نگاشت با همان قلاب‌های محصول، و سندهای ساده با SQL.

سرویس ثبت سند مال ناحیهٔ `posting` است؛ این‌جا سند با همان نقش `hk_app` نوشته می‌شود و همهٔ تریگرهای دفتر رویش اجرا می‌شوند.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping, Sequence
from contextlib import asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

import psycopg
import pytest
from psycopg.rows import dict_row
from tests.support.authz import assign, membership_of, new_role
from tests.support.clock import FrozenClock
from tests.support.database import Database
from tests.support.runtime import rows
from tests.support.tenants import Member, SeedTenant, add_member, ctx_for

from hesabketab.core.api import CompanyInput, ProvisionInput
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.uow import UnitOfWork, unit_of_work
from hesabketab.kernel.http.errors import FieldError, ProblemError
from hesabketab.kernel.ids import uuid7
from hesabketab.ledger.api import access
from hesabketab.ledger.jobs.setup import provision_company, provision_tenant

__all__ = [
    "BANKS",
    "END_1405",
    "NOWRUZ_1405",
    "RENT",
    "SALES",
    "Books",
    "add_company",
    "at_tehran",
    "behind",
    "fields",
    "open_books",
    "refusal",
]

NOWRUZ_1405: Final = date(2026, 3, 21)
END_1405: Final = date(2027, 3, 20)
# حساب‌هایی از قالب ir.general که بی هیچ بُعدی سند می‌گیرند
SALES: Final = "6101"
RENT: Final = "7202"
BANKS: Final = "1102"  # ارزی هم می‌گیرد و حساب بانکی می‌خواهد


@dataclass(frozen=True, slots=True)
class Books:
    """دفتر یک شرکت. متدهای همگام با اتصال جدا می‌خوانند و می‌نویسند، پس حالت commit‌شده را می‌بینند."""

    db: Database
    tenant: SeedTenant
    company_id: UUID
    _accounts: dict[str, UUID] = field(default_factory=dict, compare=False, repr=False)

    @asynccontextmanager
    async def write(self, member: Member | None = None, **overrides: Any) -> AsyncIterator[UnitOfWork]:
        async with unit_of_work(ctx_for(member or self.tenant.owner, **overrides), TxMode.WRITE) as uow:
            yield uow

    @asynccontextmanager
    async def discard(self) -> AsyncIterator[UnitOfWork]:
        """تراکنش نوشتنی که همیشه برگردانده می‌شود؛ هر مثال آزمون ویژگی از همان حالت آغاز می‌کند."""

        class Discard(Exception):  # noqa: N818 — فقط برای خروج با ROLLBACK
            pass

        with suppress(Discard):
            async with self.write() as uow:
                yield uow
                raise Discard

    @asynccontextmanager
    async def read(self, member: Member | None = None) -> AsyncIterator[UnitOfWork]:
        async with unit_of_work(ctx_for(member or self.tenant.owner), TxMode.READ) as uow:
            yield uow

    def rows(self, sql: str, *params: Any) -> list[dict[str, Any]]:
        """`%(c)s` در SQL نیست؛ شرکت را خود آزمون می‌دهد. بی RLS، با ابرکاربر."""
        return rows(self.db, sql, *params)

    def account(self, code: str) -> UUID:
        """شناسهٔ حساب با کد فعلی آن."""
        found = self.rows("SELECT id FROM ledger.account WHERE company_id = %s AND code = %s", self.company_id, code)
        assert found, f"no account {code}"
        account_id: UUID = found[0]["id"]
        return account_id

    def account_row(self, account_id: UUID) -> dict[str, Any]:
        return self.rows("SELECT * FROM ledger.account WHERE id = %s", account_id)[0]

    def dimension_type(self, code: str) -> UUID:
        found = self.rows(
            "SELECT id FROM ledger.dimension_type WHERE tenant_id = %s AND code = %s", self.tenant.id, code
        )
        type_id: UUID = found[0]["id"]
        return type_id

    def years(self) -> list[dict[str, Any]]:
        return self.rows("SELECT * FROM ledger.fiscal_year WHERE company_id = %s ORDER BY start_date", self.company_id)

    def periods(self, year: int = 0) -> list[dict[str, Any]]:
        """دوره‌های سال `year`ام شرکت، به ترتیب."""
        year_id = self.years()[year]["id"]
        return self.rows("SELECT * FROM ledger.fiscal_period WHERE fiscal_year_id = %s ORDER BY period_no", year_id)

    def balance(self, account_id: UUID) -> Decimal:
        """ماندهٔ بدهکار منهای بستانکار همهٔ سندهای ثبت‌شده."""
        found = self.rows(
            "SELECT coalesce(sum(debit_base - credit_base), 0) AS balance FROM ledger.journal_line"
            " WHERE account_id = %s",
            account_id,
        )
        return Decimal(found[0]["balance"])

    def audits(self, action: str, resource_id: UUID | None = None) -> list[dict[str, Any]]:
        """ردیف‌های ممیزی یک کار، با جزئیات بازشده."""
        found = self.rows(
            "SELECT * FROM core.audit_log WHERE tenant_id = %s AND action = %s"
            " AND (%s::uuid IS NULL OR resource_id = %s) ORDER BY occurred_at, id",
            self.tenant.id, action, resource_id, resource_id,
        )  # fmt: skip
        return [row | {"details": json.loads(row["details"])} for row in found]

    def audited(self) -> list[dict[str, Any]]:
        """همهٔ کارهای ممیزی‌شدهٔ این کسب‌وکار."""
        return self.rows("SELECT action, resource_id FROM core.audit_log WHERE tenant_id = %s", self.tenant.id)

    def events(self, event_type: str) -> list[dict[str, Any]]:
        return self.rows(
            "SELECT * FROM core.outbox_event WHERE tenant_id = %s AND event_type = %s ORDER BY id",
            self.tenant.id, event_type,
        )  # fmt: skip

    def party(self, code: str, name: str = "مشتری آزمون") -> UUID:
        """یک شخص در جدول بخش اشخاص؛ همان بخش در برش خودش سرویس این کار را می‌سازد."""
        [row] = self.rows(
            "INSERT INTO parties.party (tenant_id, code, person_type, name) VALUES (%s, %s, 'legal', %s) RETURNING id",
            self.tenant.id, code, name,
        )  # fmt: skip
        found: UUID = row["id"]
        return found

    def finalize(self, through: date | None = None, *, status: str = "open") -> None:
        """حالت سالی که دفترش قطعی یا بسته شده است؛ خود قطعی کردن کار ناحیهٔ `closing` است."""
        with self.db.admin() as conn:
            conn.execute("SET LOCAL session_replication_role = replica")
            conn.execute(
                "UPDATE ledger.fiscal_year SET finalized_through = %s, status = %s WHERE company_id = %s",
                (through, status, self.company_id),
            )

    def open_session(self) -> psycopg.Connection[dict[str, Any]]:
        """مثل `session`، ولی خود آزمون آن را commit و بسته می‌کند."""
        conn = psycopg.connect(self.db.dsn("hk_app"), row_factory=dict_row)
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(self.tenant.id),))
        return conn

    @contextmanager
    def session(self) -> Iterator[psycopg.Connection[dict[str, Any]]]:
        """تراکنش باز `hk_app` همین کسب‌وکار؛ پایان عادی commit است."""
        with psycopg.connect(self.db.dsn("hk_app"), row_factory=dict_row) as conn:
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(self.tenant.id),))
            yield conn

    def post(
        self,
        on: date,
        lines: Sequence[tuple[UUID, Decimal | int, Decimal | int]],
        *,
        module: str = "ledger",
        currency: str = "IRR",
        rate: Decimal | int = 1,
        dimensions: dict[UUID, dict[str, UUID]] | None = None,
        conn: psycopg.Connection[dict[str, Any]] | None = None,
    ) -> UUID:
        """یک سند موقت با ردیف‌های `(حساب، بدهکار، بستانکار)`؛ با `conn` در تراکنش بازِ آزمون می‌ماند."""
        if conn is None:
            with self.session() as own:
                return self.post(
                    on, lines, module=module, currency=currency, rate=rate, dimensions=dimensions, conn=own
                )
        journal_id = uuid7()
        total = sum(Decimal(debit) * rate for _, debit, _ in lines)
        year = conn.execute(
            "SELECT id, base_currency FROM ledger.fiscal_year"
            " WHERE company_id = %s AND %s BETWEEN start_date AND end_date",
            (self.company_id, on),
        ).fetchone()
        assert year is not None, f"no fiscal year at {on}"
        issued = conn.execute(
            "SELECT n.number_id, n.value, n.formatted FROM core.number_series s, LATERAL core.number_next(s.id, %s,"
            " '{seq}', 'ledger.journal', %s) n WHERE s.company_id = %s AND s.doc_type = 'ledger.journal'",
            (f"fy:{year['id']}", journal_id, self.company_id),
        ).fetchone()
        assert issued is not None
        manual = module == "ledger"
        values = {
            "tenant_id": self.tenant.id, "id": journal_id, "company_id": self.company_id, "fiscal_year_id": year["id"],
            "journal_date": on, "journal_type": "manual" if manual else "module", "status": "temporary",
            "reference_no": issued["value"], "reference_text": issued["formatted"],
            "number_issued_id": issued["number_id"], "source_module": module,
            "source_doc_type": None if manual else f"{module}.test", "source_doc_id": None if manual else journal_id,
            "base_currency": year["base_currency"], "line_count": len(lines), "total_debit_base": total,
            "total_credit_base": total, "memo_debit_base": 0, "memo_credit_base": 0, "description": "سند آزمون",
        }  # fmt: skip
        conn.execute(
            f"INSERT INTO ledger.journal ({', '.join(values)}) VALUES ({', '.join(f'%({name})s' for name in values)})",
            values,
        )
        for number, (account_id, debit, credit) in enumerate(lines, start=1):
            slots = (dimensions or {}).get(account_id, {})
            conn.execute(
                "INSERT INTO ledger.journal_line (tenant_id, journal_id, line_no, account_id, currency, exchange_rate,"
                "  debit_txn, credit_txn, debit_base, credit_base, line_kind, dim1_id, dim2_id, dim3_id)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'normal', %s, %s, %s)",
                (self.tenant.id, journal_id, number, account_id, currency, rate, debit, credit,
                 Decimal(debit) * rate, Decimal(credit) * rate, *(slots.get(f"dim{n}") for n in (1, 2, 3))),
            )  # fmt: skip
        return journal_id


def at_tehran(clock: FrozenClock, monkeypatch: pytest.MonkeyPatch) -> None:
    """ساعت آزمون به جای ساعت سیستم، برای تاریخ کاری سرویس‌های دادهٔ پایه."""
    monkeypatch.setattr(access, "_clock", clock)


def member_with(
    db: Database, tenant: SeedTenant, *permissions: str, role: str | None = None, company: UUID | None = None
) -> Member:
    """عضوی که درست همین مجوزها یا یک نقش آماده را دارد؛ با `company` فقط در همان شرکت."""
    member = add_member(db, tenant, "کارمند")
    chosen: UUID | str = role or new_role(db, tenant, *permissions, name=f"نقش {member.user_id.hex[-8:]}")
    membership = membership_of(db, tenant, member.user_id)
    if company is None:
        assign(db, tenant, membership, chosen)
    else:
        assign(db, tenant, membership, chosen, company=[company])
    return member


def once() -> dict[str, str]:
    """سرآیند کلید تازهٔ idempotency."""
    return {"Idempotency-Key": str(uuid7())}


def version(row: Mapping[str, Any]) -> dict[str, str]:
    """سرآیند If-Match نسخه‌ای که خوانده شده."""
    return {"If-Match": f'"{row["row_version"]}"'}


def fields(error: ProblemError | None) -> list[FieldError]:
    """خطای تک‌تک فیلدها؛ خطایی که فیلدی را نام نمی‌برد این‌جا آزمون را می‌شکند."""
    assert error is not None
    assert error.errors
    return list(error.errors)


async def refusal(uow: UnitOfWork, call: Awaitable[Any]) -> ProblemError | None:
    """خطای محصول، یا None اگر کار انجام شد. در SAVEPOINT، پس تراکنش پس از خطای پایگاه داده هم زنده می‌ماند."""
    try:
        async with uow.savepoint():
            await call
    except ProblemError as refused:
        return refused
    return None


def add_company(db: Database, tenant: SeedTenant, code: str | None = None) -> UUID:
    """شرکت دیگری از همین کسب‌وکار، بی هیچ دفتری."""
    company_id = uuid7()
    code = code or f"c{company_id.hex[-10:]}"
    with db.admin() as conn:
        conn.execute(
            "INSERT INTO core.company (tenant_id, id, code, name) VALUES (%s, %s, %s, %s)",
            (tenant.id, company_id, code, f"شرکت {code}"),
        )
    return company_id


async def open_books(
    db: Database,
    tenant: SeedTenant,
    clock: FrozenClock,
    monkeypatch: pytest.MonkeyPatch,
    *,
    company_id: UUID | None = None,
    packs: tuple[str, ...] = (),
) -> Books:
    """دفتر شرکت با همان دو قلابی که ساخت کسب‌وکار و شرکت صدا می‌زند."""
    at_tehran(clock, monkeypatch)
    chosen = company_id or tenant.company_id
    async with unit_of_work(ctx_for(tenant.owner), TxMode.WRITE) as uow:
        await provision_tenant(uow, provision_input(tenant))
        await provision_company(uow, CompanyInput(company_id=chosen, code="main", name="شرکت", industry_packs=packs))
    return Books(db, tenant, chosen)


def provision_input(tenant: SeedTenant) -> ProvisionInput:
    return ProvisionInput(
        command_id=uuid7(),
        tenant_id=tenant.id,
        owner_user_id=tenant.owner.user_id,
        company_id=tenant.company_id,
        locale="fa",
        timezone="Asia/Tehran",
        deployment="saas",
        industry_packs=(),
    )


async def behind[T](books: Books, waiting: Awaitable[T], release: Callable[[], object]) -> T:
    """کاری که باید پشت قفل تراکنش باز آزمون بماند؛ پس از دیدن انتظارش در پایگاه داده قفل آزاد می‌شود."""
    task = asyncio.ensure_future(waiting)
    blocked = "SELECT 1 FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
    try:
        for _ in range(100):
            await asyncio.sleep(0.05)
            if task.done() or books.rows(blocked):
                break
        assert not task.done(), "the work did not wait for the open transaction"
        assert books.rows(blocked)
    finally:
        release()
    return await task
