"""باز کردن دورهٔ قفل‌شده: درخواست، تأیید دیگری، و باز کردن با همان تأیید (INV-LED-20)."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import pytest
from tests.support.approvals import approver_role, decide, holder, make_policy, read_request, step
from tests.support.http import EdgeUnderTest
from tests.support.ledger import Books, fields, once, refusal

from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.ledger.api.calendar import PERIOD_APPROVAL_SUBJECT, FiscalCalendarService

pytestmark = pytest.mark.db
API = "/api/v1/ledger"
CALENDAR = FiscalCalendarService()
WHY = "اصلاح سند پس از رسیدگی"


def first(books: Books) -> UUID:
    found: UUID = books.periods()[0]["id"]
    return found


async def locked(books: Books) -> UUID:
    period = first(books)
    async with books.write() as uow:
        await CALENDAR.set_period_status(uow, period, "closed", reason=None)
    books.finalize(books.periods()[0]["end_date"])
    async with books.write() as uow:
        await CALENDAR.set_period_status(uow, period, "locked", reason=None)
    return period


async def judge(books: Books) -> Any:
    role = approver_role(books.db, books.tenant)
    await make_policy(books.tenant, step(role), subject_type=PERIOD_APPROVAL_SUBJECT, name="باز کردن دوره")
    return holder(books.db, books.tenant, role)


async def ask(books: Books, period: UUID) -> UUID:
    async with books.write() as uow:
        return await CALENDAR.request_unlock(uow, period, WHY)


async def unlock(books: Books, period: UUID, approval: UUID | None) -> ProblemError | None:
    async with books.write() as uow:
        return await refusal(
            uow, CALENDAR.set_period_status(uow, period, "closed", reason=WHY, approval_request_id=approval)
        )


@pytest.mark.inv("INV-LED-20")
async def test_inv_led_20_a_locked_period_opens_with_an_approval(books: Books) -> None:
    approver = await judge(books)
    period = await locked(books)
    request = await ask(books, period)
    assert await unlock(books, period, request) is not None  # هنوز کسی تأیید نکرده
    await decide(approver.member, request)
    assert books.periods()[0]["status"] == "locked"  # تأیید خودش قفل را باز نمی‌کند
    assert await unlock(books, period, None) is not None
    assert await unlock(books, period, uuid4()) is not None
    assert await unlock(books, period, request) is None
    assert books.periods()[0]["status"] == "closed"
    [opened] = books.rows(
        "SELECT approval_ref, reason FROM ledger.period_status_event WHERE period_id = %s AND from_status = 'locked'",
        period,
    )
    assert (opened["approval_ref"], opened["reason"]) == (request, WHY)
    [asked] = books.audits("ledger.fiscal_period.unlock_requested", period)
    assert asked["details"]["approval_request_id"] == str(request)


@pytest.mark.inv("INV-LED-20")
async def test_inv_led_20_an_approval_opens_one_lock(books: Books) -> None:
    """دوره پس از باز شدن دوباره قفل می‌شود: تأیید قفل پیشین به کار این یکی نمی‌آید."""
    approver = await judge(books)
    period = await locked(books)
    request = await ask(books, period)
    await decide(approver.member, request)
    assert await unlock(books, period, request) is None
    async with books.write() as uow:
        await CALENDAR.set_period_status(uow, period, "locked", reason=None)
    refused = await unlock(books, period, request)
    assert refused is not None
    assert refused.code is ErrorCode.APPROVAL_REQUIRED
    assert books.periods()[0]["status"] == "locked"


@pytest.mark.inv("INV-LED-20")
async def test_inv_led_20_a_rejected_request_opens_nothing(books: Books) -> None:
    approver = await judge(books)
    period = await locked(books)
    request = await ask(books, period)
    await decide(approver.member, request, "reject")
    assert await unlock(books, period, request) is not None
    assert books.periods()[0]["status"] == "locked"


async def test_only_a_locked_period_is_asked_for(books: Books) -> None:
    await judge(books)
    async with books.write() as uow:
        refused = await refusal(uow, CALENDAR.request_unlock(uow, first(books), WHY))
        assert refused is not None
        assert refused.code is ErrorCode.LEDGER_PERIOD_TRANSITION_NOT_ALLOWED


async def test_the_route_asks_once(books: Books, edge: EdgeUnderTest) -> None:
    """تکرار همان درخواست با همان کلید، درخواست تأیید دومی نمی‌سازد."""
    await judge(books)
    period = await locked(books)
    owner, path = await edge.client(books.tenant.owner), f"{API}/fiscal-periods/{period}/unlock-requests"
    key = once()
    answer = await owner.post(path, json={"reason": WHY}, headers=key)
    again = await owner.post(path, json={"reason": WHY}, headers=key)
    assert (answer.status_code, again.status_code) == (201, 201)
    assert again.json() == answer.json()
    assert again.headers["Idempotent-Replayed"] == "true"
    assert answer.json()["period_id"] == str(period)
    assert len(books.audits("ledger.fiscal_period.unlock_requested", period)) == 1


@pytest.mark.inv("INV-LED-20")
async def test_inv_led_20_the_approver_reads_what_and_why(books: Books, edge: EdgeUnderTest) -> None:
    """تأییدکننده در همان فهرست کارهایش می‌خواند چه کاری و چرا خواسته شده؛ تاریخچه همان دلیل را نگه می‌دارد."""
    approver = await judge(books)
    period = await locked(books)
    owner, path = await edge.client(books.tenant.owner), f"{API}/fiscal-periods/{period}"
    asked = await owner.post(f"{path}/unlock-requests", json={"reason": WHY}, headers=once())
    request = asked.json()["approval_request_id"]
    reader = await edge.client(approver.member)
    inbox = (await reader.get("/api/v1/core/approval-requests", params={"inbox": "true"})).json()["data"]
    [shown] = [row["subject_ref"] for row in inbox if row["id"] == request]
    assert shown == f"باز کردن دورهٔ قفل‌شدهٔ «{books.periods()[0]['name']}»، سال 1405؛ دلیل: {WHY}"
    await decide(approver.member, UUID(request))
    other = {"to": "closed", "reason": "دلیلی که کسی تأیید نکرده", "approval_request_id": request}
    refused = await owner.post(f"{path}/status", json=other, headers=once())
    assert refused.status_code == 422
    assert [e["pointer"] for e in refused.json()["errors"]] == ["/reason"]
    body = {"to": "closed", "approval_request_id": request}  # دلیل را دوباره نمی‌پرسد
    opened = await owner.post(f"{path}/status", json=body, headers=once())
    assert (opened.status_code, opened.json()["status_reason"]) == (200, WHY)
    newest = (await owner.get(f"{path}/history", params={"limit": 1})).json()["data"][0]
    assert (newest["reason"], newest["approval_ref"]) == (WHY, request)


async def test_the_whole_reason_fits_in_the_request(books: Books, edge: EdgeUnderTest) -> None:
    approver = await judge(books)
    period = await locked(books)
    with books.db.admin() as conn:  # نام بلند دوره کوتاه می‌شود، دلیل نه
        conn.execute("UPDATE ledger.fiscal_period SET name = %s WHERE id = %s", ("دورهٔ آزمایشی " * 12, period))
    owner, path = await edge.client(books.tenant.owner), f"{API}/fiscal-periods/{period}/unlock-requests"
    longest = "ن" * 100
    refused = await owner.post(path, json={"reason": longest + "ن"}, headers=once())
    assert refused.status_code == 422
    async with books.write() as uow:
        late = await refusal(uow, CALENDAR.request_unlock(uow, period, longest + "ن"))
        assert [e.pointer for e in fields(late)] == ["/reason"]
    asked = await owner.post(path, json={"reason": longest}, headers=once())
    assert asked.status_code == 201, asked.text
    request = UUID(asked.json()["approval_request_id"])
    shown = (await read_request(approver.member, request)).subject_ref
    assert shown is not None
    assert shown.endswith(longest)
    await decide(approver.member, request)
    async with books.write() as uow:
        await CALENDAR.set_period_status(uow, period, "closed", reason=None, approval_request_id=request)
    assert books.periods()[0]["status_reason"] == longest


@pytest.mark.inv("INV-LED-20")
async def test_inv_led_20_the_approval_of_another_period_opens_nothing(books: Books) -> None:
    approver = await judge(books)
    period = await locked(books)
    request = await ask(books, period)
    await decide(approver.member, request)
    second = books.periods()[1]
    async with books.write() as uow:
        await CALENDAR.set_period_status(uow, second["id"], "closed", reason=None)
    books.finalize(second["end_date"])
    async with books.write() as uow:
        await CALENDAR.set_period_status(uow, second["id"], "locked", reason=None)
    refused = await unlock(books, second["id"], request)
    assert refused is not None
    assert refused.code is ErrorCode.APPROVAL_REQUIRED


async def test_no_event_carries_the_text_a_person_wrote(books: Books) -> None:
    """رویداد به بیرون هم می‌رود (وب‌هوک)؛ دلیل فقط در تاریخچه و ممیزی است (برنامهٔ فاز ۱ §۱.۹)."""
    approver = await judge(books)
    period = await locked(books)
    request = await ask(books, period)
    await decide(approver.member, request)
    assert await unlock(books, period, request) is None
    async with books.write() as uow:
        await CALENDAR.lock_module(uow, period, "sales", WHY)
        await CALENDAR.unlock_module(uow, period, "sales", WHY)
    told = [e for name in ("status_changed", "module_locked", "module_unlocked")
            for e in books.events(f"ledger.period.{name}")]  # fmt: skip
    assert len(told) == 5
    for event in told:
        assert WHY not in str(event["payload"])
        assert "reason" not in event["payload"]
