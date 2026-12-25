"""تفصیلی سطر: اجباری، ممنوع، غیرفعال، گروه، ادغام‌شده، و رکورد ماژول‌های دیگر (INV-LED-13)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from tests.support.concurrency import race
from tests.support.fake_module import entity, line, request, value
from tests.support.ledger import Books, add_company, fields, refusal
from tests.support.vouchers import (
    AZAR,
    DRAFTS,
    LEDGER,
    SUSPENSE,
    add_branch,
    dimension,
    draft,
    drafted,
    lines,
    post,
    side,
    submit,
)

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode
from hesabketab.kernel.ports import DimensionLabel, dimension_label_provider
from hesabketab.ledger.api.dimensions import DimensionService
from hesabketab.ledger.api.drafts import DraftCreate
from hesabketab.ledger.api.posting import DimensionRef, PostingRequest, PostingResult

pytestmark = pytest.mark.db


class Parties:
    """جای ماژول اشخاص: برچسب کسانی را می‌دهد که آزمون در جدول آن ماژول ساخته است."""

    source_module = "parties"

    def __init__(self) -> None:
        self.known: dict[UUID, str] = {}

    def add(self, books: Books, code: str) -> UUID:
        person = books.party(code)
        self.known[person] = code
        return person

    async def label(self, uow: UnitOfWork, entity_id: UUID) -> DimensionLabel | None:
        code = self.known.get(entity_id)
        return None if code is None else DimensionLabel(code=code, name=f"مشتری {code}")


@pytest.fixture
def parties() -> Iterator[Parties]:
    bound = dict(dimension_label_provider._bound)
    module = Parties()
    dimension_label_provider.bind(module)
    yield module
    dimension_label_provider._bound.clear()
    dimension_label_provider._bound.update(bound)


def rent(books: Books, *dims: DimensionRef, code: str = "7202", **more: Any) -> PostingRequest:
    entries = [line(books.account(code), debit=100, dimensions=dims, **more), line(books.account(SUSPENSE), credit=100)]
    return request(books.company_id, AZAR, entries)


async def refused(books: Books, req: PostingRequest) -> tuple[str, str, object]:
    async with books.write() as uow:
        error = await refusal(uow, LEDGER.post(uow, req))
        [problem] = await LEDGER.validate(uow, req)
    [item] = fields(error)
    assert (item.pointer, item.code) == (problem.pointer, problem.code)
    return problem.pointer, problem.code, problem.params.get("reason")


INVALID = ErrorCode.LEDGER_DIMENSION_INVALID.value


@pytest.mark.inv("INV-LED-13")
async def test_inv_led_13_the_rules_of_the_account(books: Books) -> None:
    """اجباری بیاید، فهرست‌نشده نیاید، و هر کدام جای خودش را در پاسخ دارد."""
    centre = dimension(books, "cost_center", "CC1")
    with books.session() as conn:
        conn.execute(
            "UPDATE ledger.account_dimension_rule SET requirement = 'required'"
            " WHERE account_id = %s AND dimension_type_id = %s",
            (books.account("7202"), books.dimension_type("cost_center")),
        )
    assert await refused(books, rent(books)) == ("/lines/0/dimensions", INVALID, "cost_center")
    project = value("project", dimension(books, "project", "PR1"))
    assert await refused(books, rent(books, value("cost_center", centre), project)) == (
        "/lines/0/dimensions/1", INVALID, "rule",
    )  # fmt: skip
    result = await post(books, rent(books, value("cost_center", centre)))
    [row] = books.rows("SELECT slot FROM ledger.dimension_type WHERE id = %s", books.dimension_type("cost_center"))
    first = lines(books, result.journal_id)[0]
    assert {f"dim{n}_id": first[f"dim{n}_id"] for n in range(1, 7)} == {
        f"dim{n}_id": centre if n == row["slot"] else None for n in range(1, 7)
    }


@pytest.mark.inv("INV-LED-13")
async def test_inv_led_13_a_value_must_be_usable(books: Books) -> None:
    group = dimension(books, "cost_center", "G", is_group=True)
    off = dimension(books, "cost_center", "OFF", is_active=False)
    second = add_company(books.db, books.tenant)
    other = dimension(books, "cost_center", "OTHER", company_id=second)
    other_group = dimension(books, "cost_center", "OG", company_id=second, is_group=True)
    other_off = dimension(books, "cost_center", "OOFF", company_id=second, is_active=False)
    project = dimension(books, "project", "PR1")
    for value_id, reason in {group: "group", off: "inactive"}.items():
        found = await refused(books, rent(books, value("cost_center", value_id)))
        assert found == ("/lines/0/dimensions/0", INVALID, reason)
    missing = ErrorCode.REFERENCE_NOT_FOUND.value
    # مقدار شرکت دیگر، حتی گروه یا غیرفعال، درست پاسخ مقداری را دارد که نیست؛ وگرنه بودنش لو می‌رفت
    for value_id in (other, other_group, other_off, uuid4()):
        found = await refused(books, rent(books, value("cost_center", value_id)))
        assert found == ("/lines/0/dimensions/0/value_id", missing, None)
    for ref, name in (
        (value("cost_center", project), "value_id"),  # مقدار هست، ولی مال نوع دیگری است
        (value("cost_center", uuid4()), "value_id"),
        (value("nothing", project), "type_code"),
        (entity("party", uuid4()), "entity_id"),  # ماژول اشخاص هنوز نیست: ۴۲۲، نه ۵۰۰
    ):
        async with books.write() as uow:
            error = await refusal(uow, LEDGER.post(uow, rent(books, ref)))
        assert (f"/lines/0/dimensions/0/{name}", missing) in [(item.pointer, item.code) for item in fields(error)]


@pytest.mark.inv("INV-LED-13")
async def test_inv_led_13_a_merged_value_becomes_the_winner(books: Books) -> None:
    """کاری که شناسهٔ پیش از ادغام را در صف داشته، به مقدار باقی‌مانده ثبت می‌شود."""
    loser, winner = dimension(books, "cost_center", "OLD"), dimension(books, "cost_center", "NEW")
    async with books.write() as uow:
        await DimensionService().merge_own(uow, loser, winner)
    result = await post(books, rent(books, value("cost_center", loser)))
    assert winner in lines(books, result.journal_id)[0].values()


@pytest.mark.inv("INV-LED-13")
async def test_inv_led_13_a_draft_takes_the_value_or_the_record_behind_it(books: Books, parties: Parties) -> None:
    """فرم سند یک شناسه می‌فرستد: مقدار تفصیلی یا خود شخص. پیش‌نویس همیشه مقدار را نگه می‌دارد."""
    person = parties.add(books, "P1")

    def for_whom(chosen: UUID) -> DraftCreate:
        return draft(
            books, side(books.account("5101"), 7, dimensions={"party": chosen}), side(books.account(SUSPENSE), 0, 7)
        )

    async with books.read() as uow:
        assert await DRAFTS.validate(uow, for_whom(person)) == []
        [problem] = await DRAFTS.validate(uow, for_whom(uuid4()))
    assert (problem.pointer, problem.code) == ("/lines/0/dimensions/party", ErrorCode.REFERENCE_NOT_FOUND.value)
    saved = await drafted(books, for_whom(person))
    [shown] = saved.lines[0].dimensions
    assert (shown.type_code, shown.code) == ("party", "P1")
    assert shown.value_id != person
    again = await drafted(books, for_whom(shown.value_id))
    assert again.lines[0].dimensions == [shown]
    for one in (saved, again):
        done = await submit(books, one)
        assert done.outcome == "posted"
        assert shown.value_id in lines(books, one.id)[0].values()


@pytest.mark.inv("INV-LED-13")
async def test_inv_led_13_a_party_gets_its_value_on_first_use(books: Books, parties: Parties) -> None:
    """شخصی که هنوز تفصیلی ندارد همان لحظه از برچسب ماژول خودش می‌گیرد؛ سنجش بی ثبت چیزی نمی‌سازد."""
    person = parties.add(books, "P1")
    req = rent(books, entity("party", person), code="5101")
    async with books.read() as uow:
        assert await LEDGER.validate(uow, req) == []
    known = "SELECT id FROM ledger.dimension_value WHERE tenant_id = %s AND source_entity_id = %s"
    assert books.rows(known, books.tenant.id, person) == []
    result = await post(books, req)
    [created] = books.rows(known, books.tenant.id, person)
    assert created["id"] in lines(books, result.journal_id)[0].values()
    stranger = rent(books, entity("party", uuid4()), code="5101")
    assert (await refused(books, stranger))[0] == "/lines/0/dimensions/0/entity_id"


@pytest.mark.inv("INV-LED-13")
async def test_inv_led_13_new_parties_in_opposite_order_do_not_deadlock(books: Books, parties: Parties) -> None:
    """دو سند با همان اشخاص تازه، یکی از اول و یکی از آخر: هر دو ثبت می‌شوند و هر شخص یک تفصیلی دارد."""
    people = [parties.add(books, f"P{number}") for number in range(12)]

    async def one(index: int) -> PostingResult:
        ordered = people if index % 2 else people[::-1]
        entries = [line(books.account("5101"), debit=1, dimensions=(entity("party", who),)) for who in ordered]
        entries.append(line(books.account(SUSPENSE), credit=len(people)))
        return await post(books, request(books.company_id, AZAR, entries))

    results = await race(6, one)
    assert all(isinstance(result, PostingResult) for result in results), results
    [made] = books.rows(
        "SELECT count(*) AS n FROM ledger.dimension_value WHERE tenant_id = %s AND source_entity_id = ANY(%s)",
        books.tenant.id, people,
    )  # fmt: skip
    assert made["n"] == len(people)


@pytest.mark.inv("INV-LED-13")
async def test_inv_led_13_the_branch_rule_of_an_account(books: Books) -> None:
    """شعبهٔ سطر: خودش، وگرنه شعبهٔ سرسند؛ حساب بی‌شعبه هیچ کدام را نمی‌گیرد."""
    first, second = add_branch(books, "b1"), add_branch(books, "b2")
    needs, free = books.account("7304"), books.account("7205")
    with books.session() as conn:
        conn.execute("UPDATE ledger.account SET branch_rule = 'required' WHERE id = %s", (needs,))
        conn.execute("UPDATE ledger.account SET branch_rule = 'forbidden' WHERE id = %s", (free,))
    entries = [line(needs, debit=1), line(needs, debit=1, branch_id=second), line(free, credit=2)]
    result = await post(books, request(books.company_id, AZAR, entries, branch_id=first))
    assert [row["branch_id"] for row in lines(books, result.journal_id)] == [first, second, None]
    assert await refused(books, request(books.company_id, AZAR, [line(needs, debit=1), line(free, credit=1)])) == (
        "/lines/0/branch_id", INVALID, "branch",
    )  # fmt: skip
    named = [line(needs, debit=1), line(free, credit=1, branch_id=second)]
    assert await refused(books, request(books.company_id, AZAR, named, branch_id=first)) == (
        "/lines/1/branch_id", INVALID, "branch",
    )  # fmt: skip
