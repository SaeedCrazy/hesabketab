"""دورهٔ مالی: ترتیب بستن، بازگشایی با دلیل، موانع ماژول‌ها و قفل ماژولی (INV-LED-20)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from typing import Any
from uuid import UUID

import psycopg
import pytest
from tests.support.concurrency import failures, race
from tests.support.ledger import NOWRUZ_1405, RENT, SALES, Books, behind, refusal

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.ledger.api.calendar import CloseBlocker, FiscalCalendarService, FiscalPeriodOut, period_close_hook

pytestmark = pytest.mark.db
CALENDAR = FiscalCalendarService()
WHY = "سند جاافتاده پیدا شد"


def period(books: Books, number: int) -> UUID:
    found: UUID = books.periods()[number - 1]["id"]
    return found


async def to(books: Books, number: int, status: Any, reason: str | None = None, **values: Any) -> None:
    async with books.write() as uow:
        await CALENDAR.set_period_status(uow, period(books, number), status, reason=reason, **values)


async def refused_to(books: Books, number: int, status: Any, reason: str | None = None, **values: Any) -> ProblemError:
    async with books.write() as uow:
        refused = await refusal(
            uow, CALENDAR.set_period_status(uow, period(books, number), status, reason=reason, **values)
        )
    assert refused is not None
    return refused


async def why_not(books: Books, number: int, status: Any, reason: str | None = None) -> object:
    refused = await refused_to(books, number, status, reason)
    assert refused.code is ErrorCode.LEDGER_PERIOD_TRANSITION_NOT_ALLOWED
    return refused.params["reason"]


def post(books: Books, on: date = NOWRUZ_1405, **values: Any) -> UUID:
    return books.post(on, [(books.account(RENT), 90, 0), (books.account(SALES), 0, 90)], **values)


class OpenShifts:
    """ماژولی که سه شیفت صندوق نبسته دارد."""

    module = "ledger"

    def __init__(self) -> None:
        self.asked: list[tuple[date, date]] = []

    async def blockers(
        self, uow: UnitOfWork, company_id: UUID, period_from: date, period_to: date
    ) -> list[CloseBlocker]:
        self.asked.append((period_from, period_to))
        return [CloseBlocker(module="ledger", code="pos.open_shift", count=3, ref="صندوق ۱", link="/pos/shifts")]


@pytest.fixture
def shifts(books: Books) -> Iterator[OpenShifts]:
    hook = OpenShifts()
    period_close_hook.bind(hook)
    try:
        yield hook
    finally:
        period_close_hook.clear()


# ---------------------------------------------------------------- ماشین حالت


@pytest.mark.inv("INV-LED-20")
async def test_inv_led_20_periods_close_in_order(books: Books) -> None:
    assert await why_not(books, 2, "closed") == "earlier_period_open"
    await to(books, 2, "soft_closed")  # بستن نیمه ترتیب ندارد
    assert await why_not(books, 2, "closed") == "earlier_period_open"
    await to(books, 1, "closed")
    await to(books, 2, "closed")
    assert await why_not(books, 2, "closed") == "already"
    assert await why_not(books, 3, "locked") == "not_in_order"
    assert await why_not(books, 1, "locked") == "not_finalized"
    assert [p["status"] for p in books.periods()][:3] == ["closed", "closed", "open"]


@pytest.mark.inv("INV-LED-20")
async def test_inv_led_20_a_closed_period_opens_with_a_reason(books: Books) -> None:
    await to(books, 1, "closed")
    with pytest.raises(psycopg.errors.RaiseException, match="HK_LEDGER_PERIOD_CLOSED"):
        post(books)
    for reason in (None, "", "    ", "خطا"):
        assert (await refused_to(books, 1, "open", reason)).code is ErrorCode.LEDGER_REQUEST_REASON_REQUIRED
    await to(books, 1, "open", WHY)
    post(books)
    history = books.rows("SELECT * FROM ledger.period_status_event WHERE period_id = %s ORDER BY id", period(books, 1))
    assert [(e["from_status"], e["to_status"], e["reason"]) for e in history] == [
        ("open", "closed", None), ("closed", "open", WHY),
    ]  # fmt: skip
    assert {e["actor_user_id"] for e in history} == {books.tenant.owner.user_id}
    audits = books.audits("ledger.fiscal_period.status_changed", period(books, 1))
    assert [a["details"]["changes"]["status"] for a in audits] == [["open", "closed"], ["closed", "open"]]
    events = [e["payload"] for e in books.events("ledger.period.status_changed")]
    assert [(e["from_status"], e["to_status"]) for e in events] == [("open", "closed"), ("closed", "open")]


@pytest.mark.inv("INV-LED-20")
async def test_inv_led_20_a_printed_period_stays_closed(books: Books) -> None:
    """دوره‌ای که همهٔ سندهایش دائم شده باز نمی‌شود، و فقط همان قفل می‌شود."""
    await to(books, 1, "closed")
    await to(books, 2, "closed")
    books.finalize(books.periods()[0]["end_date"])
    assert await why_not(books, 1, "open", WHY) == "finalized"
    assert await why_not(books, 1, "soft_closed", WHY) == "finalized"
    assert await why_not(books, 2, "locked") == "not_finalized"
    await to(books, 1, "locked")
    await to(books, 2, "open", WHY)
    books.finalize(books.periods()[0]["end_date"], status="closing")
    await to(books, 2, "closed")
    assert await why_not(books, 2, "open", WHY) == "year_not_open"
    books.finalize(books.years()[0]["end_date"], status="locked")
    assert await why_not(books, 1, "closed", WHY) == "year_locked"


@pytest.mark.inv("INV-LED-20")
async def test_inv_led_20_a_half_closed_period(books: Books) -> None:
    """سند عادی رد می‌شود تا دوره باز شود؛ بازگرداندنش هم دلیل می‌خواهد و هم مجوز مدیر."""
    await to(books, 1, "soft_closed")
    with pytest.raises(psycopg.errors.RaiseException, match="HK_LEDGER_PERIOD_SOFT_CLOSED"):
        post(books)
    async with books.read() as uow:
        assert (await CALENDAR.requirement(uow, period(books, 1), "open")).permission == "ledger.period.reopen"
    await to(books, 1, "open", WHY)
    post(books)


@pytest.mark.inv("INV-LED-20")
async def test_inv_led_20_two_people_change_one_period(books: Books) -> None:
    results = await race(4, lambda _: to(books, 1, "closed"))
    assert len(failures(results)) == 3
    assert {e.params["reason"] for e in failures(results) if isinstance(e, ProblemError)} == {"already"}
    # دورهٔ دوم بسته می‌شود و همان لحظه دورهٔ یکم باز: ترتیب نمی‌شکند یا دومی رد می‌شود
    results = await race(2, lambda i: to(books, 2, "closed") if i else to(books, 1, "open", WHY))
    statuses = [p["status"] for p in books.periods()][:2]
    assert statuses in (["open", "open"], ["open", "closed"])
    assert (statuses == ["open", "open"]) == bool(failures(results))


@pytest.mark.inv("INV-LED-20")
async def test_inv_led_20_closing_waits_for_a_running_posting(
    books: Books, running: psycopg.Connection[dict[str, Any]]
) -> None:
    post(books, conn=running)
    await behind(books, to(books, 1, "closed"), running.commit)
    assert books.balance(books.account(RENT)) == 90
    with pytest.raises(psycopg.errors.RaiseException, match="HK_LEDGER_PERIOD_CLOSED"):
        post(books)


async def test_the_assistant_never_closes_a_period(books: Books) -> None:
    with pytest.raises(ProblemError) as caught:
        async with books.write(actor_via="assistant") as uow:
            await CALENDAR.set_period_status(uow, period(books, 1), "closed", reason=None)
    assert caught.value.code is ErrorCode.ASSISTANT_PRINCIPAL_WRITE_FORBIDDEN


# ---------------------------------------------------------------- کار ناتمام ماژول‌ها


async def test_unfinished_work_stops_the_close(books: Books, shifts: OpenShifts) -> None:
    refused = await refused_to(books, 1, "closed")
    assert refused.code is ErrorCode.LEDGER_PERIOD_CLOSE_BLOCKED
    [blocker] = refused.params["blockers"]
    assert (blocker["code"], blocker["count"]) == ("pos.open_shift", 3)
    first = books.periods()[0]
    assert shifts.asked == [(first["start_date"], first["end_date"])]
    # گذشتن از آن آگاهانه است: دلیل می‌خواهد و در ممیزی می‌ماند
    refused = await refused_to(books, 1, "closed", override_blockers=True)
    assert refused.code is ErrorCode.LEDGER_REQUEST_REASON_REQUIRED
    await to(books, 1, "closed", "شیفت‌ها جداگانه بررسی شد", override_blockers=True)
    [audit] = books.audits("ledger.fiscal_period.status_changed")
    assert audit["details"]["ignored_blockers"][0]["code"] == "pos.open_shift"
    shifts.asked.clear()
    await to(books, 1, "open", WHY)
    assert shifts.asked == []  # بازکردن از ماژول‌ها نمی‌پرسد


async def test_unfinished_work_stops_a_module_lock(books: Books, shifts: OpenShifts) -> None:
    async with books.write() as uow:
        refused = await refusal(uow, CALENDAR.lock_module(uow, period(books, 1), "ledger", "اظهارنامه فرستاده شد"))
        assert refused is not None
        assert refused.code is ErrorCode.LEDGER_PERIOD_CLOSE_BLOCKED
        await CALENDAR.lock_module(uow, period(books, 1), "ledger", "اظهارنامه فرستاده شد", override_blockers=True)


# ---------------------------------------------------------------- قفل ماژولی


async def lock(books: Books, reason: str = "اظهارنامه فرستاده شد") -> None:
    async with books.write() as uow:
        await CALENDAR.lock_module(uow, period(books, 1), "ledger", reason)


async def read(books: Books, number: int) -> FiscalPeriodOut:
    async with books.read() as uow:
        return await CALENDAR.get_period(uow, period(books, number))


async def test_a_module_lock_waits_for_a_running_posting(
    books: Books, running: psycopg.Connection[dict[str, Any]]
) -> None:
    """ثبتی که آغاز شده پیش از قفل می‌نشیند و رقم خوانده‌شده پس از قفل آن را دارد؛ ثبت بعدی رد می‌شود."""
    post(books, conn=running)
    await behind(books, lock(books), running.commit)
    assert books.balance(books.account(RENT)) == 90
    with pytest.raises(psycopg.errors.RaiseException, match=r"HK_LEDGER_\w*MODULE\w*"):
        post(books)
    post(books, books.periods()[1]["start_date"])  # دورهٔ دیگر آزاد است


async def test_a_module_lock_is_kept_once(books: Books) -> None:
    results = await race(3, lambda i: lock(books, f"اظهارنامهٔ شمارهٔ {i} رفت"))
    assert not failures(results)
    [kept] = (await read(books, 1)).module_locks
    assert (kept.module, kept.locked_by) == ("ledger", books.tenant.owner.user_id)
    assert len(books.events("ledger.period.module_locked")) == 1
    async with books.write() as uow:
        await CALENDAR.unlock_module(uow, period(books, 1), "ledger", "اظهارنامه اصلاح می‌شود")
        refused = await refusal(uow, CALENDAR.unlock_module(uow, period(books, 1), "ledger", WHY))
        assert refused is not None
        assert refused.code is ErrorCode.RESOURCE_NOT_FOUND
        refused = await refusal(uow, CALENDAR.lock_module(uow, period(books, 1), "saless", WHY))
        assert refused is not None  # نام اشتباه ماژول قفلی نمی‌سازد که هیچ‌چیز را نگه نمی‌دارد
    assert (await read(books, 1)).module_locks == []
    post(books)
    [unlocked] = books.audits("ledger.fiscal_period.module_unlocked", period(books, 1))
    assert unlocked["reason"] == "اظهارنامه اصلاح می‌شود"
    [event] = books.events("ledger.period.module_unlocked")
    assert event["payload"] == {"period_id": str(period(books, 1)), "module": "ledger"}
