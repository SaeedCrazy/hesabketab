"""ساخت پیش‌نویس و سند در آزمون‌های ناحیهٔ ثبت، و خواندن آنچه در دفتر نشسته است."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

import psycopg
import pytest
from sqlalchemy import Engine, event
from tests.support.authz import assign, membership_of, new_role
from tests.support.ledger import Books
from tests.support.tenants import Member, add_member

from hesabketab.core.api import ApiKeyService, ServiceAccountCreate
from hesabketab.kernel.context import Principal
from hesabketab.kernel.ids import uuid7
from hesabketab.ledger.api.drafts import DraftCreate, DraftLine, DraftUpdate, ManualJournalService, SubmitOut
from hesabketab.ledger.api.journals import JournalOut
from hesabketab.ledger.api.posting import LedgerPostingService, PostingRequest, PostingResult

__all__ = [
    "AZAR",
    "CREATE",
    "DRAFTS",
    "LEDGER",
    "POST",
    "READ",
    "SUSPENSE",
    "WRITERS",
    "add_branch",
    "as_update",
    "body",
    "clerk",
    "count",
    "denied",
    "dimension",
    "draft",
    "drafted",
    "finalize",
    "journal",
    "json_line",
    "lines",
    "post",
    "robot",
    "side",
    "statements",
    "submit",
]

AZAR = date(2026, 11, 22)  # ۱ آذر ۱۴۰۵، همان روزِ ساعت آزمون
SUSPENSE = "1305"  # حساب معلق: بی تفصیلی، باز و فقط ریالی
READ, CREATE, POST = "ledger.journal.read", "ledger.journal.create", "ledger.journal.post"
WRITERS = (READ, CREATE, POST)
LEDGER = LedgerPostingService()
DRAFTS = ManualJournalService()


def side(account: UUID | None, debit: int | str = 0, credit: int | str = 0, **more: Any) -> DraftLine:
    return DraftLine.model_validate({"account_id": account, "debit": str(debit), "credit": str(credit), **more})


def draft(books: Books, *entries: DraftLine, amount: int = 100, **more: Any) -> DraftCreate:
    """پیش‌نویس سند دستی؛ بی سطر، یک سند ترازِ دوسطری روی حساب‌های ساده."""
    chosen = entries or (side(books.account(SUSPENSE), amount), side(books.account("7205"), 0, amount))
    base = {"company_id": books.company_id, "journal_date": AZAR, "description": "سند آزمون", "lines": list(chosen)}
    return DraftCreate.model_validate(base | more)


def as_update(cmd: DraftCreate, **changes: Any) -> DraftUpdate:
    return DraftUpdate.model_validate(cmd.model_dump(exclude={"company_id"}) | changes)


async def drafted(books: Books, cmd: DraftCreate | None = None, by: Member | None = None, **ctx: Any) -> JournalOut:
    async with books.write(by, **ctx) as uow:
        return await DRAFTS.create_draft(uow, cmd or draft(books))


async def submit(books: Books, saved: JournalOut, by: Member | None = None, version: int | None = None) -> SubmitOut:
    async with books.write(by) as uow:
        return await DRAFTS.submit(uow, saved.id, version or saved.row_version)


async def post(books: Books, req: PostingRequest, by: Member | None = None) -> PostingResult:
    async with books.write(by) as uow:
        return await LEDGER.post(uow, req)


def count(books: Books, table: str) -> int:
    """تعداد ردیف‌های یک جدول دفتر کل برای همین کسب‌وکار؛ پایگاه داده میان آزمون‌ها مشترک است."""
    [row] = books.rows(f"SELECT count(*) AS n FROM ledger.{table} WHERE tenant_id = %s", books.tenant.id)
    return int(row["n"])


def journal(books: Books, journal_id: UUID) -> dict[str, Any]:
    [row] = books.rows("SELECT * FROM ledger.journal WHERE id = %s", journal_id)
    return row


def lines(books: Books, journal_id: UUID) -> list[dict[str, Any]]:
    return books.rows("SELECT * FROM ledger.journal_line WHERE journal_id = %s ORDER BY line_no", journal_id)


def finalize(books: Books, through: date) -> None:
    """قطعی کردن سندهای موقت تا این روز با همان تابع پایگاه داده؛ سرویسش کار ناحیهٔ `closing` است."""
    year = books.years()[0]["id"]
    with books.session() as conn:
        conn.execute("UPDATE ledger.fiscal_year SET opening_state = 'not_required' WHERE id = %s", (year,))
        conn.execute("SELECT ledger.finalize_through(%s, %s)", (year, through))


def denied(books: Books, *statements: tuple[str, Sequence[Any]]) -> psycopg.Error:
    """خطای پایگاه داده برای این دستورها با نقش برنامه، در خود دستور یا هنگام COMMIT؛ انجام شدنشان آزمون را می‌شکند."""
    conn = books.open_session()
    try:
        for statement, params in statements:
            conn.execute(statement, params)
        conn.commit()
    except psycopg.Error as refused:
        return refused
    finally:
        conn.close()
    pytest.fail("the database accepted it")


def add_branch(books: Books, code: str = "b2") -> UUID:
    branch_id = uuid7()
    with books.db.admin() as conn:
        conn.execute(
            "INSERT INTO core.branch (tenant_id, id, company_id, code, name) VALUES (%s, %s, %s, %s, %s)",
            (books.tenant.id, branch_id, books.company_id, code, f"شعبهٔ {code}"),
        )
    return branch_id


def dimension(books: Books, type_code: str, code: str = "X1", **columns: Any) -> UUID:
    """مقدار یک تفصیلی؛ برای نوعی که رکوردش مال ماژول دیگر است، با شناسهٔ همان رکورد (شخص واقعی، بقیه ساختگی)."""
    type_id = books.dimension_type(type_code)
    [kind] = books.rows("SELECT owner_module FROM ledger.dimension_type WHERE id = %s", type_id)
    values = {"tenant_id": books.tenant.id, "dimension_type_id": type_id, "code": code, "name": f"مقدار {code}"}
    if kind["owner_module"] not in {None, "ledger"} and "source_entity_id" not in columns:
        owner = books.party(code) if type_code == "party" else uuid7()
        values |= {"source_module": kind["owner_module"], "source_entity_id": owner}
    values |= columns
    [row] = books.rows(
        f"INSERT INTO ledger.dimension_value ({', '.join(values)}) VALUES ({', '.join(['%s'] * len(values))})"
        " RETURNING id",
        *values.values(),
    )
    found: UUID = row["id"]
    return found


def clerk(books: Books, *permissions: str, **scopes: Any) -> Member:
    """عضوی که درست همین مجوزها را دارد؛ `branch=[...]` یا `company=[...]` دامنه‌اش را محدود می‌کند."""
    member = add_member(books.db, books.tenant, "کارمند")
    role = new_role(books.db, books.tenant, *permissions, name=f"نقش {member.user_id.hex[-8:]}")
    assign(books.db, books.tenant, membership_of(books.db, books.tenant, member.user_id), role, **scopes)
    return member


async def robot(books: Books, maker: Member, *permissions: str) -> tuple[Member, Principal]:
    """حساب سرویس با کلید API که `maker` ساخته است؛ عضو و کنشگری که با همان کلید کار می‌کند."""
    role = new_role(books.db, books.tenant, *permissions, name=f"نقش {uuid7().hex[-8:]}")
    async with books.write() as uow:
        account = await ApiKeyService().create_service_account(
            uow, ServiceAccountCreate(display_name="فروشگاه اینترنتی", role_ids=[role])
        )
    letters = account.id.hex[-16:].translate(str.maketrans("0123456789", "ghijklmnop"))
    with books.db.admin() as conn:
        key = conn.execute(
            "INSERT INTO core.api_key (tenant_id, user_id, name, prefix, secret_hash, expires_at, created_by)"
            " VALUES (%s, %s, 'کلید', %s, sha256(%s::bytea), now() + interval '30 days', %s) RETURNING id",
            (books.tenant.id, account.id, f"hk_test_{letters}", account.id.bytes, maker.user_id),
        ).fetchone()
    assert key is not None
    key_id = key[0]
    assert isinstance(key_id, UUID)
    return replace(maker, user_id=account.id), Principal(kind="service", user_id=account.id, api_key_id=key_id)


@contextmanager
def statements() -> Iterator[list[str]]:
    """دستورهای SQL این بازه؛ تا دیده شود کاری با شمار سطرها پرسش بیشتری نمی‌فرستد."""
    seen: list[str] = []

    def note(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        seen.append(statement)

    event.listen(Engine, "before_cursor_execute", note)
    try:
        yield seen
    finally:
        event.remove(Engine, "before_cursor_execute", note)


# ---------------------------------------------------------------- بدنهٔ JSON


def json_line(account: UUID, debit: Decimal | int = 0, credit: Decimal | int = 0, **more: Any) -> dict[str, Any]:
    return {"account_id": str(account), "debit": str(debit), "credit": str(credit), **more}


def body(books: Books, *entries: dict[str, Any], amount: int = 100, **more: Any) -> dict[str, Any]:
    chosen = entries or (json_line(books.account(SUSPENSE), amount), json_line(books.account("7205"), 0, amount))
    base = {
        "company_id": str(books.company_id), "journal_date": AZAR.isoformat(), "description": "سند آزمون",
        "lines": list(chosen),
    }  # fmt: skip
    return base | more
