"""چه جایگزینی پذیرفته می‌شود، از ثبت تا تأیید، برابر قاعدهٔ §۵-۳ (INV-RUL-12)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine, Iterator
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from tests.support.database import Database
from tests.support.rules import Publisher, add_workshop, content, give_tables_to_migrator, irr, migrator_on, rule
from tests.support.tenants import SeedTenant, add_member, ctx_for

from hesabketab.kernel.context import RequestContext, TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import UnitOfWork, configure_db_router, unit_of_work
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.settings import Settings
from hesabketab.kernel.time import SystemClock
from hesabketab.rules.api.base import RulesService
from hesabketab.rules.api.evaluator import RuleScope
from hesabketab.rules.api.overrides import OverrideIn, OverrideOut

pytestmark = [pytest.mark.db, pytest.mark.fresh_db, pytest.mark.inv("INV-RUL-12")]
RULES = RulesService()
ON = date(2026, 5, 1)
WAGE, DIVISOR, HOURS, VAT = (
    "payroll.wage.min_daily", "payroll.time.hourly_divisor", "payroll.leave.hours_per_day", "tax.vat.general_rate",
)  # fmt: skip
FLOOR, CEILING = Decimal(1_000_000), Decimal("7.33")
LEVELS = {WAGE: {"workshop"}, DIVISOR: {"company", "workshop"}, HOURS: {"company", "workshop"}, VAT: set()}


@dataclass(frozen=True)
class Proposal:
    key: str
    level: str
    basis: str
    value: dict[str, str]

    @property
    def size(self) -> Decimal:
        rials = {"IRT": 10, "IRR_NEW": 10_000}.get(self.value.get("unit", ""), 1)
        return Decimal(self.value.get("amount") or self.value["v"]) * rials

    @property
    def expected(self) -> ErrorCode | str:
        """قاعده به زبان سند، جدا از کد محصول."""
        if self.level not in LEVELS[self.key]:
            return ErrorCode.RULES_OVERRIDE_NOT_ALLOWED
        if self.key == WAGE and self.size < FLOOR and self.basis != "collective_agreement":
            return ErrorCode.RULES_OVERRIDE_BELOW_STATUTORY_FLOOR
        if self.key == DIVISOR and self.size > CEILING:
            return ErrorCode.RULES_OVERRIDE_ABOVE_STATUTORY_CEILING
        if self.key in (WAGE, DIVISOR) or self.basis == "collective_agreement":
            return "pending"
        return "active"


VALUES = {
    WAGE: st.one_of(
        st.sampled_from(["999999.9999", "1000000", "1000000.0001", "2500000"]).map(irr),
        st.sampled_from(["99999.9999", "100000", "250000"]).map(lambda v: irr(v, "IRT")),
        st.sampled_from(["99.9999", "100", "250"]).map(lambda v: irr(v, "IRR_NEW")),
    ),
    DIVISOR: st.sampled_from(["7.33", "7.330000000001", "7", "8"]).map(lambda v: {"v": v}),
    HOURS: st.sampled_from(["7.33", "8"]).map(lambda v: {"v": v}),
    VAT: st.just({"v": "9"}),
}
PROPOSALS = st.sampled_from(sorted(VALUES)).flatmap(
    lambda key: st.builds(
        Proposal,
        st.just(key),
        st.sampled_from(["tenant", "company", "workshop"]),
        st.sampled_from(["company_policy", "collective_agreement", "tax_ruling"]),
        VALUES[key],
    )
)


@dataclass
class Office:
    run: Callable[[Coroutine[Any, Any, Any]], Any]
    author: RequestContext
    approver: RequestContext
    company: UUID
    workshop: UUID

    def ask[T](self, ctx: RequestContext, work: Callable[[UnitOfWork], Coroutine[Any, Any, T]]) -> T:
        async def once() -> T:
            async with unit_of_work(ctx, TxMode.WRITE) as uow:
                return await work(uow)

        return self.run(once())  # type: ignore[no-any-return]

    def refusal(self, ctx: RequestContext, work: Callable[[UnitOfWork], Coroutine[Any, Any, Any]]) -> ErrorCode:
        with pytest.raises(ProblemError) as caught:
            self.ask(ctx, work)
        return caught.value.code

    def check(self, proposal: Proposal) -> None:
        workshop = self.workshop if proposal.level == "workshop" else None
        scope = RuleScope(self.company if proposal.level != "tenant" else None, workshop)
        body = OverrideIn(
            company_id=scope.company_id, workshop_id=workshop, key=proposal.key, effective_from=date(2026, 4, 1),
            value=proposal.value, basis_kind=proposal.basis, basis_ref="مصوبهٔ آزمون",  # type: ignore[arg-type]
        )  # fmt: skip
        expected = proposal.expected
        if isinstance(expected, ErrorCode):
            assert self.refusal(self.author, lambda uow: RULES.create_override(uow, body)) is expected
            return
        made: OverrideOut = self.ask(self.author, lambda uow: RULES.create_override(uow, body))
        assert made.status == expected
        if expected == "pending":
            assert self.override_used(proposal, scope) is None  # تا تأیید نشود اثری ندارد
            alone = self.refusal(self.author, lambda uow: RULES.approve_override(uow, made.id))
            assert alone is ErrorCode.RULES_OVERRIDE_SECOND_APPROVER_REQUIRED
            made = self.ask(self.approver, lambda uow: RULES.approve_override(uow, made.id))
        assert (made.status, made.approved_by) == (
            "active", (self.approver if expected == "pending" else self.author).principal.user_id,
        )  # fmt: skip
        assert self.override_used(proposal, scope) == made.id
        self.ask(self.author, lambda uow: RULES.revoke_override(uow, made.id, "پایان این نمونهٔ آزمون"))
        assert self.override_used(proposal, scope) is None

    def override_used(self, proposal: Proposal, scope: RuleScope) -> UUID | None:
        """شناسهٔ جایگزینی که ارزیاب همان روز به کار می‌برد."""

        async def ask(uow: UnitOfWork) -> UUID | None:
            evaluator = await RULES.evaluator(uow)
            try:
                return (await evaluator.value(proposal.key, ON, scope=scope)).override_id
            except ProblemError as exc:  # این کلید در بستهٔ آزمون مقدار رسمی ندارد
                if exc.code is ErrorCode.RULES_PARAMETER_UNAVAILABLE:
                    return None
                raise

        return self.ask(self.author, ask)


@pytest.fixture
def office(
    db: Database, app_settings: Settings, tenant_a: SeedTenant, publisher: Publisher,
    allow_permissions: Callable[..., Any],
) -> Iterator[Office]:  # fmt: skip
    allow_permissions({"rules.override.manage"})
    colleague = add_member(db, tenant_a, "colleague")
    payroll = content(values=[rule(WAGE, irr("1000000")), rule(DIVISOR, "7.33")])
    general = content("ir.general", [rule("currency.redenomination.factor", "10000")])

    async def install() -> None:
        async with migrator_on(db.dsn("hk_migrator")) as engine:
            for document in (payroll, general):
                assert (await publisher.apply(engine, document)).active

    give_tables_to_migrator(db)
    now = SystemClock().now()
    router = DbRouter(app_settings)
    previous = configure_db_router(router)
    with asyncio.Runner() as runner:
        try:
            runner.run(install())
            yield Office(
                runner.run,
                ctx_for(tenant_a.owner, mfa_at=now),
                ctx_for(colleague, mfa_at=now),
                tenant_a.company_id,
                add_workshop(db, tenant_a),
            )
        finally:
            configure_db_router(previous)
            runner.run(router.dispose())


@given(proposal=PROPOSALS)
@example(proposal=Proposal(WAGE, "workshop", "collective_agreement", irr("900000")))
@example(proposal=Proposal(WAGE, "workshop", "company_policy", irr("99.9999", "IRR_NEW")))
@example(proposal=Proposal(DIVISOR, "company", "collective_agreement", {"v": "7.330000000001"}))
@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
def test_what_is_accepted_follows_the_rule(office: Office, proposal: Proposal) -> None:
    office.check(proposal)
