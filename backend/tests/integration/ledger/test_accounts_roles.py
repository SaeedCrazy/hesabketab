"""چه کسی دوره را می‌بندد، باز می‌کند و قفل می‌کند؛ مسیر HTTP با نقش‌های آماده (INV-LED-20؛ برنامه ۴.۳، پرسش ۳)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from tests.support.database import Database
from tests.support.http import EdgeUnderTest
from tests.support.ledger import Books, behind, member_with, once
from tests.support.runtime import rows

from hesabketab.ledger.api import access

pytestmark = pytest.mark.db
API = "/api/v1/ledger"
WHY = "سند جاافتاده پیدا شد"


async def move(api: httpx.AsyncClient, books: Books, to: str, number: int = 1, **values: Any) -> httpx.Response:
    period = books.periods()[number - 1]["id"]
    return await api.post(f"{API}/fiscal-periods/{period}/status", json={"to": to} | values, headers=once())


@pytest.mark.inv("INV-LED-20")
async def test_inv_led_20_an_accountant_closes_but_never_opens(books: Books, edge: EdgeUnderTest) -> None:
    accountant = await edge.client(member_with(books.db, books.tenant, role="accountant"))
    owner = await edge.client(books.tenant.owner)
    assert (await move(accountant, books, "soft_closed")).status_code == 200
    refused = await move(accountant, books, "open", reason=WHY)
    assert (refused.status_code, refused.json()["code"]) == (403, "core.auth.forbidden")
    assert (await move(accountant, books, "closed")).status_code == 200
    for to in ("open", "soft_closed"):
        assert (await move(accountant, books, to, reason=WHY)).status_code == 403
    books.finalize(books.periods()[0]["end_date"])
    assert (await move(accountant, books, "locked")).status_code == 403  # بستن برای همیشه کار مدیر است
    assert (await move(owner, books, "locked")).status_code == 200
    assert (await move(accountant, books, "closed", reason=WHY)).status_code == 403
    assert [p["status"] for p in books.periods()][:2] == ["locked", "open"]


@pytest.mark.inv("INV-LED-20")
async def test_inv_led_20_the_right_is_asked_for_the_step_that_happens(books: Books, edge: EdgeUnderTest) -> None:
    """حسابدار «نیمه‌بسته» می‌خواهد و پشت بستن مدیر می‌ماند؛ آنچه سپس رخ می‌دهد بازکردن است و مجوز آن را ندارد."""
    accountant = await edge.client(member_with(books.db, books.tenant, role="accountant"))
    manager = books.open_session()
    key = f"ledger.calendar:{books.tenant.id}:{books.company_id}"
    manager.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (key,))
    manager.execute("UPDATE ledger.fiscal_period SET status = 'closed' WHERE id = %s", (books.periods()[0]["id"],))
    late = await behind(books, move(accountant, books, "soft_closed", reason=WHY), manager.commit)
    manager.close()
    assert (late.status_code, late.json()["code"]) == (403, "core.auth.forbidden")
    assert books.periods()[0]["status"] == "closed"


@pytest.mark.inv("INV-LED-20")
async def test_inv_led_20_an_auditor_changes_nothing(books: Books, edge: EdgeUnderTest) -> None:
    for role in ("auditor", "support_readonly"):
        reader = await edge.client(member_with(books.db, books.tenant, role=role))
        for to in ("soft_closed", "closed"):
            assert (await move(reader, books, to)).status_code == 403
    assert {p["status"] for p in books.periods()} == {"open"}


async def test_a_critical_change_wants_a_fresh_second_factor(books: Books, edge: EdgeUnderTest) -> None:
    """بازکردن دوره کار حساس است: مالکی که عامل دوم را تازه نداده باید دوباره بدهد؛ بستن این را نمی‌خواهد."""
    tired = await edge.client(books.tenant.owner, mfa_at=None)
    assert (await move(tired, books, "closed")).status_code == 200
    refused = await move(tired, books, "open", reason=WHY)
    assert refused.status_code == 401, refused.text
    owner = await edge.client(books.tenant.owner)
    assert (await move(owner, books, "open", reason=WHY)).status_code == 200


async def test_a_role_in_one_company_ends_there(books: Books, edge: EdgeUnderTest) -> None:
    """حسابدار شرکت دیگر، دورهٔ این شرکت را نه می‌بندد و نه می‌بیند."""
    from tests.support.ledger import add_company

    second = add_company(books.db, books.tenant)
    outsider = await edge.client(member_with(books.db, books.tenant, role="accountant", company=second))
    assert (await move(outsider, books, "closed")).status_code == 404


def test_every_critical_permission_is_read_again_behind_the_lock(db: Database) -> None:
    """`permit` فقط برای این‌ها `critical_actor` را صدا می‌زند؛ مجوز تازه یا بحرانی‌شده نباید جا بماند."""
    used = {value for name, value in vars(access).items() if name.isupper() and isinstance(value, str)}
    assert len(used) == 14
    found = rows(db, "SELECT code, risk FROM core.permission WHERE code = ANY(%s)", sorted(used))
    assert {row["code"] for row in found} == used
    assert {row["code"] for row in found if row["risk"] == "critical"} == access.CRITICAL
