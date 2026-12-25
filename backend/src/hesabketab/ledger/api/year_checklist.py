"""چک‌لیست بستن سال (۰۳ §۵-۷): همهٔ آنچه پیش از بستن باید درست باشد، با پیوند به جای رفع آن.

مانع نادیده گرفته نمی‌شود: پس از بستن، ماندهٔ نادرست در افتتاحیهٔ سال بعد تکرار می‌شود. هشدار جلو کار را نمی‌گیرد.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Final, Protocol
from uuid import UUID

from sqlalchemy import RowMapping

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.installed import installed_modules
from hesabketab.kernel.ports import Port, declare_port
from hesabketab.kernel.time.jalali import add_months, to_jalali
from hesabketab.ledger.api.access import today
from hesabketab.ledger.api.calendar import CloseBlocker
from hesabketab.ledger.api.finalization import unposted
from hesabketab.ledger.api.mapping import MappingService
from hesabketab.ledger.api.obstacles import ClosingObstacle, stopping
from hesabketab.ledger.api.rates import FxRateService
from hesabketab.ledger.api.redenomination import redenomination_factor
from hesabketab.ledger.domain.closing_texts import (
    day_fa,
    fiscal_year_link,
    fx_link,
    journals_link,
    mapping_link,
    opening_link,
)
from hesabketab.ledger.domain.rates import RatePoint
from hesabketab.ledger.infra.calendar import CalendarRepository
from hesabketab.ledger.infra.closing import AccountBalance, ClosingRepository
from hesabketab.ledger.infra.company import base_currency_of
from hesabketab.ledger.infra.fx_revaluation import FxRevaluationRepository
from hesabketab.ledger.infra.rates import RateRepository

__all__ = ["YearEndHook", "year_end_hook"]

OWN: Final = "ledger"
SUMMARY_KEY: Final = "ledger.income_summary"
RETAINED_KEY: Final = "ledger.retained_earnings"
ROUNDING_KEY: Final = "ledger.rounding"
# جای موقت است و هیچ ماندهٔ درستی در آن به سال بعد نمی‌رود
MUST_BE_ZERO: Final = frozenset({"SUSPENSE", "OPENING_BALANCE_CLEARING"})
# مانده‌اش می‌تواند درست باشد: پول یا کالایی که آخر سال هنوز در راه است (ADR 0021)
IN_TRANSIT: Final = frozenset(
    {
        "ASSET_ACQUISITION_CLEARING",
        "ASSET_DISPOSAL_CLEARING",
        "CARD_CLEARING",
        "CASH_IN_TRANSIT",
        "CONSIGNMENT_AGENCY_CLEARING",
        "GATEWAY_CLEARING",
        "LANDED_COST_CLEARING",
        "UNIDENTIFIED_RECEIPTS",
    }
)
_DAY: Final = timedelta(days=1)
_ONE: Final = Decimal(1)


class YearEndHook(Protocol):
    """ماژولی که پیش از بستن سال کاری دارد (استهلاک، بهای تمام‌شده، حقوق) این را با
    `provides={"year_end_hook": ...}` می‌بندد. فقط می‌خواند."""

    module: str

    async def blockers(self, uow: UnitOfWork, company_id: UUID, fiscal_year_id: UUID) -> list[CloseBlocker]: ...


year_end_hook: Port[YearEndHook] = declare_port("year_end_hook", key="module")


@dataclass(frozen=True, slots=True)
class ClosePlan:
    """آنچه بستن می‌سازد: سال بعد (موجود یا تازه)، ضریب تبدیل پول، نوع نرخ مرجع و نتیجهٔ سال."""

    year: RowMapping
    following: RowMapping | None
    following_code: str
    following_start: date
    following_end: date
    following_currency: str
    factor: Decimal
    rate_type_id: UUID | None
    result: Decimal  # سود؛ منفی یعنی زیان
    obstacles: tuple[ClosingObstacle, ...]

    @property
    def ready(self) -> bool:
        return not stopping(self.obstacles)


class YearChecklist:
    def __init__(self) -> None:
        self._calendar = CalendarRepository()
        self._rows = ClosingRepository()
        self._fx = FxRevaluationRepository()
        self._rates = RateRepository()

    async def plan(self, uow: UnitOfWork, year: RowMapping) -> ClosePlan:
        """نقشهٔ بستن سال باز با همهٔ موانعش؛ فقط می‌خواند."""
        company_id, start = year["company_id"], year["end_date"] + _DAY
        following = await self._rows.next_year(uow, year["id"])
        currency = following["base_currency"] if following is not None else await base_currency_of(uow, company_id)
        end = following["end_date"] if following is not None else add_months(start, 12) - _DAY
        found = [
            *await self._calendar_items(uow, year, following),
            *await unposted(uow, self._rows, year, year["start_date"], year["end_date"], can_override=False),
        ]
        rate_type_id = await self._revaluation(uow, year, found)
        factor = await self._factor(uow, year, currency or year["base_currency"], start, found)
        await self._mapping(uow, year, factor, found)
        await self._accounts(uow, year, found)
        found += await self._theirs(uow, year)
        return ClosePlan(
            year=year,
            following=following,
            following_code=following["code"] if following is not None else year_code(start, end),
            following_start=start,
            following_end=end,
            following_currency=currency or year["base_currency"],
            factor=factor or _ONE,
            rate_type_id=rate_type_id,
            result=await self._rows.result_of(uow, year["id"], company_id),
            obstacles=tuple(found),
        )

    # ------------------------------------------------------------ تقویم

    async def _calendar_items(
        self, uow: UnitOfWork, year: RowMapping, following: RowMapping | None
    ) -> list[ClosingObstacle]:
        found: list[ClosingObstacle] = []
        link = fiscal_year_link(year["id"])
        if year["opening_state"] == "pending":
            previous = year["previous_year_id"]
            target = opening_link(year["id"]) if previous is None else fiscal_year_link(previous)
            found.append(ClosingObstacle.own("opening_pending", ref=year["name"], link=target))
        opened = [p for p in await self._calendar.periods(uow, [year["id"]]) if p["status"] not in {"closed", "locked"}]
        if opened:
            found.append(ClosingObstacle.own("period_open", len(opened), ref=opened[0]["name"], link=link))
        if year["end_date"] > today():
            last = year["end_date"]
            item = ClosingObstacle.own(
                "year_not_ended", ref=day_fa(last), severity="warning", end_date=last.isoformat()
            )
            found.append(item)
        if following is not None and not await self._takes_opening(uow, following):
            link = fiscal_year_link(following["id"])
            found.append(ClosingObstacle.own("next_year_not_ready", ref=following["name"], link=link))
        return found

    async def _takes_opening(self, uow: UnitOfWork, following: RowMapping) -> bool:
        """افتتاحیه سند روز اول است: سال باز، بی افتتاحیه و بی روز قطعی، و دورهٔ اول که نه قفل است و نه دفتر کلش."""
        if following["status"] != "open" or following["opening_state"] != "pending":
            return False
        if following["finalized_through"] is not None:
            return False
        first = (await self._calendar.periods(uow, [following["id"]]))[0]
        locks = await self._calendar.module_locks(uow, [first["id"]])
        return first["status"] != "locked" and all(lock["module"] != OWN for lock in locks)

    # ------------------------------------------------------------ ارز

    async def _revaluation(self, uow: UnitOfWork, year: RowMapping, found: list[ClosingObstacle]) -> UUID | None:
        """نوع نرخ مرجع سال. تسعیر پایان سال باید خورده باشد، وگرنه سود یا زیان آن به سال بعد می‌لغزد."""
        company_id, end = year["company_id"], year["end_date"]
        currencies = await self._fx.currencies(uow, company_id, year["id"], end)
        kind = await FxRateService().type_for(uow, company_id)
        if not currencies:
            return None if kind is None else kind["id"]
        last_period = (await self._calendar.periods(uow, [year["id"]]))[-1]
        link = fx_link(last_period["id"])
        points: dict[tuple[UUID, str], RatePoint] = {}
        if kind is not None:
            asked = [(kind["id"], currency) for currency in currencies]
            points = await self._rates.latest_many(uow, asked, year["base_currency"], end)
        missing = []
        for currency in currencies:
            point = None if kind is None else points.get((kind["id"], currency))
            if kind is None or point is None or not point.is_fresh(end, kind["max_staleness_days"]):
                missing.append(currency)
        if missing:
            shown = "، ".join(missing[:5])
            found.append(
                ClosingObstacle.own("fx_rate_missing", len(missing), ref=shown, link=link, currencies=missing)
            )
        elif kind is not None:
            needs = await self._rows.revaluation_needs(uow, company_id, end, kind["id"])
            if needs:
                ref = "، ".join(sorted({need.currency for need in needs})[:5])
                found.append(ClosingObstacle.own("fx_revaluation_missing", len(needs), ref=ref, link=link))
        return None if kind is None else kind["id"]

    async def _factor(
        self, uow: UnitOfWork, year: RowMapping, currency: str, start: date, found: list[ClosingObstacle]
    ) -> Decimal | None:
        """ضریب افتتاحیه: یک، مگر سال بعد به پول تازه باشد؛ آن وقت وارونهٔ ضریب رسمی همان روز (D-L18)."""
        if currency == year["base_currency"]:
            return _ONE
        official = await redenomination_factor(uow, start)
        if official is None:
            found.append(ClosingObstacle.own("redenomination_factor_missing", ref=currency))
            return None
        return _ONE / official

    # ------------------------------------------------------------ نگاشت و مانده‌ها

    async def _mapping(
        self, uow: UnitOfWork, year: RowMapping, factor: Decimal | None, found: list[ClosingObstacle]
    ) -> None:
        company_id, service = year["company_id"], MappingService()
        tasks = await service.readiness(uow, company_id, keys=(SUMMARY_KEY, RETAINED_KEY), on=year["end_date"])
        if factor not in {None, _ONE}:
            tasks += await service.readiness(uow, company_id, keys=(ROUNDING_KEY,), on=year["end_date"] + _DAY)
        for task in tasks:
            link = mapping_link(task.posting_key)
            found.append(
                ClosingObstacle.own("mapping_incomplete", ref=task.posting_key, link=link, key=task.posting_key)
            )

    async def _accounts(self, uow: UnitOfWork, year: RowMapping, found: list[ClosingObstacle]) -> None:
        year_id, company_id, end = year["id"], year["company_id"], year["end_date"]
        groups: tuple[tuple[str, Sequence[AccountBalance], bool], ...] = (
            ("clearing_balance", await self._rows.role_balances(uow, year_id, company_id, end, MUST_BE_ZERO), True),
            ("transit_balance", await self._rows.role_balances(uow, year_id, company_id, end, IN_TRANSIT), False),
            ("inactive_account_balance", await self._rows.inactive_balances(uow, year_id, company_id, end), False),
        )
        for code, accounts, blocks in groups:
            for item in accounts:
                found.append(
                    ClosingObstacle.own(
                        code,
                        ref=f"{item.code} {item.name}",
                        link=journals_link(year_id, f"account_id={item.account_id}"),
                        severity="blocker" if blocks else "warning",
                        account_id=str(item.account_id),
                        balance=format(item.balance, "f"),
                    )
                )
        await self._control(uow, year, found)
        nothing = not await self._rows.has_permanent_balance(uow, year_id, company_id)
        if nothing and not await self._rows.result_of(uow, year_id, company_id):
            found.append(ClosingObstacle.own("no_activity", ref=year["name"], link=fiscal_year_link(year_id)))

    async def _control(self, uow: UnitOfWork, year: RowMapping, found: list[ClosingObstacle]) -> None:
        """حساب کنترلی با ریز ماژولش سنجیده می‌شود. نوعی که ماژول صاحبش روشن نیست ریزی هم ندارد که با آن سنجیده شود."""
        company_id = year["company_id"]
        problems = await self._rows.control_problems(uow, company_id, year["end_date"])
        owners = await self._rows.subledger_owners(uow)
        accounts = await self._rows.accounts(uow, {problem.account_id for problem in problems})
        seen: set[tuple[str, UUID]] = set()
        for problem in problems:
            code = "control_difference" if problem.problem == "difference" else "control_unchecked"
            if code == "control_unchecked" and owners.get(problem.subledger_kind) not in installed_modules().names:
                continue
            if (code, problem.account_id) in seen:
                continue
            seen.add((code, problem.account_id))
            same = [p for p in problems if p.account_id == problem.account_id and p.problem == problem.problem]
            account = accounts[problem.account_id]
            gap = sum(((p.gl_base or 0) - (p.sub_base or 0) for p in same), Decimal(0))
            found.append(
                ClosingObstacle.own(
                    code,
                    len(same),
                    ref=f"{account['code']} {account['name']}",
                    link=journals_link(year["id"], f"account_id={problem.account_id}"),
                    account_id=str(problem.account_id),
                    difference=format(gap, "f"),
                )
            )

    async def _theirs(self, uow: UnitOfWork, year: RowMapping) -> list[ClosingObstacle]:
        found: list[ClosingObstacle] = []
        for name in sorted(installed_modules().names):
            hook = year_end_hook.bound(name)
            if hook is not None:
                theirs = await hook.blockers(uow, year["company_id"], year["id"])
                found += [ClosingObstacle.of(item, can_override=False) for item in theirs]
        return found


def year_code(start: date, end: date) -> str:
    """`1406` برای سال کامل شمسی و `1406-1407` برای سالی که از فروردین شروع نمی‌شود."""
    first, last = to_jalali(start).year, to_jalali(end).year
    return str(first) if first == last else f"{first}-{last}"
