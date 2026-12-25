"""نگاشت کلید به حساب قطعی است (INV-LED-36): همان قاعده‌ها با هر ترتیب ساخت همان حساب یا همان خطا را می‌دهند."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

import pytest
from hypothesis import HealthCheck, event, example, given, settings
from hypothesis import strategies as st
from tests.support.ledger import SALES, Books, refusal
from tests.support.numbering import add_branch

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.ledger.api.mapping import MappingService, PostingRuleIn
from hesabketab.ledger.domain.mapping import canonical_conditions

KEY = "sales.revenue"
BASE = date(2026, 6, 1)
MAPPING = MappingService()
INCOME = ("6101", "6102", "6105", "6106", "6202")
ATTRIBUTES = {"currency": ("IRR", "USD"), "attr:channel": ("web", "pos"), "branch": ("b1", "b2")}


@dataclass(frozen=True)
class Rule:
    account: str
    priority: int
    conditions: dict[str, str | list[str]]
    first: int  # روز نسبت به BASE
    last: int

    def matches(self, day: int, attributes: dict[str, str]) -> bool:
        if not self.first <= day <= self.last:
            return False
        return all(
            attributes.get(name) in ([wanted] if isinstance(wanted, str) else wanted)
            for name, wanted in self.conditions.items()
        )

    def command(self, books: Books, branches: dict[str, str]) -> PostingRuleIn:
        return PostingRuleIn(
            posting_key=KEY,
            account_id=books.account(self.account),
            priority=self.priority,
            conditions={name: with_ids(value, branches) for name, value in self.conditions.items()},
            valid_from=BASE + timedelta(days=self.first),
            valid_to=BASE + timedelta(days=self.last),
        )


def with_ids(value: str | list[str], branches: dict[str, str]) -> str | list[str]:
    """نام کوتاه شعبه در مثال، شناسهٔ واقعی در قاعده؛ مقدارهای دیگر همان‌اند."""
    if isinstance(value, str):
        return branches.get(value, value)
    return [branches.get(item, item) for item in value]


@pytest.fixture
def branches(books: Books) -> dict[str, str]:
    return {"b1": str(books.tenant.branch_id), "b2": str(add_branch(books.db, books.tenant))}


def wanted(values: tuple[str, ...]) -> st.SearchStrategy[str | list[str]]:
    return st.one_of(st.sampled_from(values), st.lists(st.sampled_from(values), min_size=1, max_size=3))


one_condition = st.one_of([st.fixed_dictionaries({name: wanted(values)}) for name, values in ATTRIBUTES.items()])
any_conditions = st.fixed_dictionaries({}, optional={name: wanted(v) for name, v in ATTRIBUTES.items()})
conditions = st.one_of(one_condition, one_condition, any_conditions)  # قاعدهٔ هم‌رتبه هم زیاد پیش بیاید
spans = st.one_of(st.just([0, 10]), st.tuples(st.integers(0, 10), st.integers(0, 10)).map(sorted))
rules = st.builds(
    lambda account, priority, conditions, span: Rule(account, priority, conditions, *span),
    st.sampled_from(INCOME), st.sampled_from([1, 1, 2, 100]), conditions, spans,
)  # fmt: skip
complete = st.fixed_dictionaries({name: st.sampled_from(values) for name, values in ATTRIBUTES.items()})
partial = st.fixed_dictionaries({}, optional={name: st.sampled_from(v) for name, v in ATTRIBUTES.items()})
documents = st.tuples(st.integers(0, 10), st.one_of(complete, complete, partial))


def expected(accepted: list[Rule], day: int, attributes: dict[str, str]) -> str:
    """مدل: کمترین اولویت، سپس بیشترین شرط؛ دو قاعدهٔ هم‌رتبه خطاست. قاعدهٔ قالب آخرین است."""
    default = Rule(SALES, 100, {}, -10_000, 10_000)
    matching = [r for r in (*accepted, default) if r.matches(day, attributes)]
    ranks = sorted((r.priority, -len(r.conditions)) for r in matching)
    if len(ranks) > 1 and ranks[0] == ranks[1]:
        return "ambiguous"
    return next(r.account for r in matching if (r.priority, -len(r.conditions)) == ranks[0])


async def resolved(uow: UnitOfWork, books: Books, day: int, attributes: dict[str, str]) -> str:
    try:
        found = await MAPPING.resolve(uow, books.company_id, KEY, BASE + timedelta(days=day), attributes)
    except ProblemError as refused:
        return {ErrorCode.LEDGER_MAPPING_AMBIGUOUS: "ambiguous"}[refused.code]
    code: str = books.account_row(found.account_id)["code"]
    return code


@pytest.mark.db
@pytest.mark.inv("INV-LED-36")
@settings(suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow])
@given(drawn=st.lists(rules, max_size=8), data=st.data(), document=documents)
@example(
    drawn=[Rule("6101", 1, {"currency": "USD"}, 0, 10), Rule("6102", 1, {"branch": ["b1", "b2"]}, 0, 10)],
    data=None,
    document=(5, {"currency": "USD", "branch": "b1"}),
)
async def test_inv_led_36_resolution_independent_of_insert_order(
    books: Books,
    branches: dict[str, str],
    drawn: list[Rule],
    data: st.DataObject | None,
    document: tuple[int, dict[str, str]],
) -> None:
    day, attributes = document
    accepted: list[Rule] = []
    seen: list[tuple[int, Any]] = []
    for rule in drawn:  # دو قاعدهٔ با اولویت و شرط یکسان در یک روز، با هر ترتیبی یکی رد می‌شود؛ مدل یکی را نگه می‌دارد
        same = (rule.priority, canonical_conditions(rule.conditions))
        if same not in seen and same != (100, {}):
            seen.append(same)
            accepted.append(rule)
    outcomes = []
    for order in (accepted, accepted[::-1], data.draw(st.permutations(accepted)) if data else accepted):
        async with books.discard() as uow:
            for rule in order:
                assert (
                    await refusal(uow, MAPPING.create_rule(uow, books.company_id, rule.command(books, branches)))
                    is None
                )
            found = {name: branches.get(value, value) for name, value in attributes.items()}
            outcomes.append(await resolved(uow, books, day, found))
    event(outcomes[0])
    assert outcomes == [expected(accepted, day, attributes)] * 3


@pytest.mark.db
@pytest.mark.inv("INV-LED-36")
@settings(max_examples=25, suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow])
@given(first=rules, second=rules)
async def test_inv_led_36_two_equal_rules_never_overlap(
    books: Books, branches: dict[str, str], first: Rule, second: Rule
) -> None:
    """همان اولویت و همان شرط در یک روز رد می‌شود، حتی اگر شرط را به شکل دیگری نوشته باشند."""
    async with books.discard() as uow:
        overlap = (first.priority, canonical_conditions(first.conditions)) == (
            second.priority, canonical_conditions(second.conditions),
        ) and max(first.first, second.first) <= min(first.last, second.last)  # fmt: skip
        if (100, {}) in ((r.priority, r.conditions) for r in (first, second)):
            return  # با قاعدهٔ پیش‌فرض خود قالب برخورد دارد
        assert await refusal(uow, MAPPING.create_rule(uow, books.company_id, first.command(books, branches))) is None
        refused = await refusal(uow, MAPPING.create_rule(uow, books.company_id, second.command(books, branches)))
        assert (refused is not None) == overlap
        if refused is not None:
            assert refused.code is ErrorCode.LEDGER_MAPPING_DUPLICATE_RULE


@pytest.mark.inv("INV-LED-36")
@given(values=st.lists(st.sampled_from("abc"), min_size=1, max_size=6))
def test_one_condition_has_one_shape(values: list[str]) -> None:
    shape = canonical_conditions({"attr:kind": values})
    assert shape == canonical_conditions({"attr:kind": values[::-1]})
    assert shape == canonical_conditions(shape)
    assert shape["attr:kind"] == (values[0] if len(set(values)) == 1 else sorted(set(values)))


@pytest.mark.parametrize(
    "bad",
    [{"color": "red"}, {"attr:x": "a"}, {"dim:Party": "a"}, {"branch": ""}, {"branch": []}, {"currency\n": "IRR"}],
)
def test_a_condition_the_database_would_refuse_is_refused_first(bad: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="condition"):
        canonical_conditions(bad)
