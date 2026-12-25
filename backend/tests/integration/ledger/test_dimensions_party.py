"""هر شخص یک مقدار تفصیلی دارد: ساخت، تغییر نام، ادغام و تحویل دوبارهٔ رویداد (INV-LED-39)."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import pytest
from tests.support.ledger import NOWRUZ_1405, RENT, SALES, Books

from hesabketab.contracts.events import EventEnvelope
from hesabketab.kernel.context import RequestContext, TxMode
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.time import SystemClock
from hesabketab.ledger.api.accounts import AccountService
from hesabketab.ledger.jobs.party_dimension import CREATED, MERGED, RENAMED, follow_party

pytestmark = pytest.mark.db


async def deliver(books: Books, kind: str, about: UUID, **payload: Any) -> None:
    """رله هر رویداد را دست‌کم یک بار می‌رساند؛ این‌جا همیشه دو بار."""
    tenant = books.tenant
    event = EventEnvelope(
        id=uuid7(), type=kind, version=1, tenant_id=tenant.id, company_id=None, aggregate_type="parties.party",
        aggregate_id=about, occurred_at=SystemClock().now(), actor_user_id=None, request_id=None, payload=payload,
    )  # fmt: skip
    for _ in range(2):
        async with unit_of_work(RequestContext.system(tenant.ref, request_id="r"), TxMode.WRITE) as uow:
            await follow_party(uow, event)


async def born(books: Books, code: str, name: str) -> UUID:
    party = books.party(code, name)
    # فیلدهای تازهٔ رویداد (نقش‌ها، نوع شخص) این مشترک را نمی‌شکنند
    await deliver(books, CREATED, party, party_id=str(party), code=code, name=name, company_id=None, roles=["customer"])
    return party


def value(books: Books, party: UUID) -> dict[str, Any]:
    [row] = books.rows("SELECT * FROM ledger.dimension_value WHERE party_id = %s", party)
    return row


@pytest.mark.inv("INV-LED-39")
async def test_inv_led_39_the_value_follows_its_party(books: Books) -> None:
    party = await born(books, "P-100", "فروشگاه نمونه")
    first = value(books, party)
    assert (first["code"], first["name"], first["source_module"], first["company_id"]) == (
        "P-100", "فروشگاه نمونه", "parties", None,
    )  # fmt: skip
    await deliver(books, RENAMED, party, party_id=str(party), code="P-100", name="فروشگاه تازه")
    # رویداد ساخت که دوباره از صف برگردد نام تازه را پس نمی‌برد
    await deliver(books, CREATED, party, party_id=str(party), code="P-100", name="فروشگاه نمونه")
    now = value(books, party)
    assert (now["id"], now["name"], now["row_version"]) == (first["id"], "فروشگاه تازه", first["row_version"] + 1)


async def test_a_long_name_is_not_refused(books: Books) -> None:
    party = await born(books, "P-101", "ن" * 300)
    assert len(value(books, party)["name"]) == 300


async def test_a_rename_that_arrives_first_makes_the_value(books: Books) -> None:
    party = books.party("P-102")
    await deliver(books, RENAMED, party, party_id=str(party), code="P-102", name="نام تازه")
    assert value(books, party)["name"] == "نام تازه"


@pytest.mark.inv("INV-LED-39")
async def test_inv_led_39_two_records_of_one_customer(books: Books) -> None:
    """دو شخص تکراری ادغام می‌شوند: سندهای هر دو زیر برنده دیده می‌شوند و سند بعدی روی برنده می‌نشیند."""
    loser, winner = await born(books, "P-103", "الف"), await born(books, "P-104", "الف")
    rent = books.account(RENT)
    async with books.write() as uow:
        await AccountService().set_dimension_rules(uow, rent, {"party": "optional", "cost_center": "optional"})
    for party, amount in ((loser, 30), (winner, 12)):
        lines = [(rent, amount, 0), (books.account(SALES), 0, amount)]
        books.post(NOWRUZ_1405, lines, dimensions={rent: {"dim1": value(books, party)["id"]}})
    await deliver(books, MERGED, loser, loser_id=str(loser), winner_id=str(winner))
    target = value(books, winner)["id"]
    assert (value(books, loser)["merged_into_id"], value(books, loser)["is_active"]) == (target, False)
    totals = books.rows(
        "SELECT v.effective_id, sum(l.debit_base) AS total FROM ledger.journal_line l"
        " JOIN ledger.v_dimension_effective v ON v.dim_value_id = l.dim1_id WHERE l.tenant_id = %s GROUP BY 1",
        books.tenant.id,
    )
    assert [(row["effective_id"], row["total"]) for row in totals] == [(target, 42)]
    assert len(books.events("ledger.dimension_value.merged")) == 1


async def test_a_merge_waits_for_the_value(books: Books) -> None:
    """ادغام شخصی که مقدارش هنوز نرسیده خطای گذراست: رله دوباره می‌آورد و پس از رویداد ساخت انجام می‌شود."""
    winner = await born(books, "P-105", "ب")
    with pytest.raises(LookupError):
        await deliver(books, MERGED, winner, loser_id=str(uuid4()), winner_id=str(winner))
    assert books.events("ledger.dimension_value.merged") == []
