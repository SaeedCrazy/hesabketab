"""هر حساب ثبتی درست در یک سرفصل صورت وضعیت مالی یا سود و زیان می‌نشیند، پس صورت‌ها متوازن می‌مانند (۰۳ §۵-۱۰)."""

from __future__ import annotations

from datetime import date
from typing import Any
from uuid import UUID

import pytest
from tests.support.http import EdgeUnderTest
from tests.support.ledger import END_1405, NOWRUZ_1405, RENT, SALES, Books, add_company, fields, refusal, version

from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.ledger.api.accounts import AccountCreate, AccountOut, AccountService, AccountUpdate

pytestmark = pytest.mark.db
ACCOUNTS = AccountService()
# یک حساب کل از هر نوع
GROUPS = {"asset": "13", "liability": "32", "equity": "51", "income": "62", "expense": "73"}


async def made(books: Books, code: str, **values: Any) -> AccountOut:
    async with books.write() as uow:
        parent = values.pop("parent", code[:2])
        command = AccountCreate(
            company_id=books.company_id, parent_id=books.account(parent), code=code, name="حساب تازه", **values
        )
        return await ACCOUNTS.create(uow, command)


async def refused_new(books: Books, code: str, **values: Any) -> ProblemError:
    with pytest.raises(ProblemError) as caught:
        await made(books, code, **values)
    return caught.value


async def change(books: Books, account_id: UUID, **values: Any) -> ProblemError | None:
    """تغییر، یا علت رد شدنش."""
    async with books.write() as uow:
        now = books.account_row(account_id)["row_version"]
        return await refusal(uow, ACCOUNTS.update(uow, account_id, AccountUpdate(**values), now))


def assert_statements_balance(books: Books) -> None:
    """ردیف‌های کنترل سه صورت مالی صفرند و هیچ حساب ثبتی از صورت‌ها جا نمانده است."""
    for template, check in (("ir.bs", "BS_CHECK"), ("ir.pl", "PL_CHECK"), ("ir.cf", "CF_CHECK")):
        [row] = books.rows(
            "SELECT value FROM ledger.evaluate_statement(%s, %s, 1, %s, %s) WHERE row_code = %s",
            books.company_id, template, NOWRUZ_1405, END_1405, check,
        )  # fmt: skip
        assert row["value"] == 0, (template, row)
    gaps = "SELECT code, problem, row_codes FROM ledger.report_coverage(%s, '{ir.bs,ir.pl}', '{1,1}')"
    assert books.rows(gaps, books.company_id) == []


async def test_every_offered_row_keeps_the_statements_balanced(books: Books) -> None:
    """خطا سرفصل‌های درست هر نوع را می‌گوید؛ با هر کدام، پس از ثبت سند هر سه صورت متوازن است."""
    amount, created = 1_000, 0
    for account_type, group in GROUPS.items():
        refused = await refused_new(books, f"{group}40", tags=["pl.opex" if account_type == "asset" else "bs.ca.cash"])
        assert refused.code is ErrorCode.LEDGER_ACCOUNT_STATEMENT_ROW
        assert [e.pointer for e in fields(refused)] == ["/tags"]
        offered = [(row["template"], tag) for row in refused.params["rows"] for tag in row["tags"]]
        assert {template for template, _ in offered} == {"ir.pl" if account_type in {"income", "expense"} else "ir.bs"}
        for number, (_, tag) in enumerate(offered, start=41):
            account = await made(books, f"{group}{number}", tags=[tag])
            amount, created = amount * 2, created + 1
            books.post(NOWRUZ_1405, [(account.id, amount, 0), (books.account(SALES), 0, amount)])
    assert created > 20
    assert_statements_balance(books)


async def test_an_account_takes_the_row_of_the_accounts_beside_it(books: Books) -> None:
    for code, nature, tag in (
        ("7240", None, "pl.opex"),
        ("6140", None, "pl.revenue"),
        ("6141", "debit", "pl.revenue_deductions"),  # کنار «فروش»، حساب بدهکار کاهنده است
        ("2140", None, "bs.nca.ppe_cost"),
        ("2141", "credit", "bs.nca.ppe_accdep"),
    ):
        account = await made(books, code, nature=nature, tags=["branch_report"])
        assert account.tags == sorted(["branch_report", tag])
    assert_statements_balance(books)


@pytest.mark.parametrize(
    ("group", "tags", "reason"),
    [
        ("32", [], "missing"),  # مالیات و سایر پرداختنی‌ها کنار هم‌اند؛ حدس زده نمی‌شود
        ("32", ["site"], "missing"),
        ("32", ["bs.cl.tax", "bs.cl.other_payables"], "several"),
        ("32", ["bs.ca.cash"], "wrong_type"),
        ("13", ["bs.cl.tax"], "wrong_type"),
        ("72", ["bs.eq.capital"], "wrong_type"),
        ("61", ["pl.no_such_row"], "missing"),
    ],
)
async def test_a_place_that_breaks_a_statement_is_refused(
    books: Books, group: str, tags: list[str], reason: str
) -> None:
    refused = await refused_new(books, f"{group}40", tags=tags)
    assert (refused.code, refused.params["reason"]) == (ErrorCode.LEDGER_ACCOUNT_STATEMENT_ROW, reason)


async def test_a_memo_account_is_in_no_statement(books: Books) -> None:
    [memo] = books.rows(
        "SELECT code FROM ledger.account WHERE company_id = %s AND account_type = 'memo' AND level = 2"
        " ORDER BY code LIMIT 1",
        books.company_id,
    )
    assert (await made(books, f"{memo['code']}40", parent=memo["code"])).tags == []
    refused = await refused_new(books, f"{memo['code']}41", parent=memo["code"], tags=["bs.ca.cash"])
    assert (refused.params["reason"], refused.params["rows"]) == ("wrong_type", [])


async def test_a_migrated_account_waits_for_its_row(books: Books) -> None:
    """حساب نرم‌افزار قبلی بی سرفصل می‌آید، ولی نه با سرفصل نادرست؛ و پس از گرفتن سرفصل دیگر بی آن نمی‌ماند."""
    old = {"legacy_system": "old_soft", "legacy_code": "7/1"}
    account = await made(books, "3240", **old)
    assert account.tags == []
    refused = await refused_new(books, "3241", tags=["bs.ca.cash"], **old)
    assert refused.params["reason"] == "wrong_type"
    assert await change(books, account.id, tags=["bs.cl.tax"]) is None
    lost = await change(books, account.id, tags=[])
    assert lost is not None
    assert (lost.code, lost.params["reason"]) == (ErrorCode.LEDGER_ACCOUNT_STATEMENT_ROW, "missing")


async def test_an_account_with_postings_keeps_one_row(books: Books) -> None:
    rent = books.account(RENT)
    books.post(NOWRUZ_1405, [(rent, 700, 0), (books.account(SALES), 0, 700)])
    for tags in ([], ["site"], ["pl.opex", "pl.cogs"], ["bs.ca.cash"]):
        refused = await change(books, rent, tags=tags)
        assert refused is not None, tags
        assert refused.code is ErrorCode.LEDGER_ACCOUNT_STATEMENT_ROW
    assert await change(books, rent, tags=["pl.opex", "site"]) is None
    assert await change(books, rent, tags=["pl.cogs", "site"]) is None  # هنوز دفتری قطعی نشده است
    assert_statements_balance(books)


@pytest.mark.parametrize(("through", "status"), [(date(2026, 4, 20), "open"), (None, "locked")])
async def test_a_printed_statement_keeps_the_row_of_its_accounts(
    books: Books, through: date | None, status: str
) -> None:
    rent = books.account(RENT)
    books.post(NOWRUZ_1405, [(rent, 700, 0), (books.account(SALES), 0, 700)])
    books.finalize(through, status=status)
    refused = await change(books, rent, tags=["pl.cogs"])
    assert refused is not None
    assert refused.code is ErrorCode.LEDGER_ACCOUNT_LOCKED
    assert await change(books, rent, tags=["pl.opex", "site"]) is None  # برچسب خود کاربر سرفصل را عوض نمی‌کند
    unused = await made(books, "7240")
    assert await change(books, unused.id, tags=["pl.cogs"]) is None


async def test_the_row_a_company_chose_wins_over_the_tag(books: Books) -> None:
    """نگاشت صریح شرکت بر برچسب مقدم است، پس بودن هر دو «دو سرفصل» نیست؛ و با رونوشت کدینگ هم می‌آید."""
    rent = books.account(RENT)
    books.rows(
        "INSERT INTO ledger.report_account_map (tenant_id, company_id, template_code, template_version, row_code,"
        " account_id) SELECT %s, %s, 'ir.pl', 1, row_code, %s FROM ledger.report_template_row"
        " WHERE template_code = 'ir.pl' AND template_version = 1 AND selector -> 'tags_any' ? 'pl.cogs'"
        " RETURNING row_code",
        books.tenant.id, books.company_id, rent,
    )  # fmt: skip
    assert await change(books, rent, tags=["pl.opex", "site"]) is None
    target = Books(books.db, books.tenant, add_company(books.db, books.tenant))
    async with books.write() as uow:
        await ACCOUNTS.copy_chart(uow, books.company_id, target.company_id)
    placed = "SELECT row_code FROM ledger.report_row_accounts(%s, 'ir.pl', 1) WHERE account_id = %s"
    assert books.rows(placed, target.company_id, target.account(RENT)) == books.rows(placed, books.company_id, rent)


async def test_the_form_reads_the_choices_from_the_answer(books: Books, edge: EdgeUnderTest) -> None:
    owner = await edge.client(books.tenant.owner)
    body = {"parent_id": str(books.account("32")), "code": "3240", "name": "سپردهٔ مشتری"}
    path = f"/api/v1/ledger/companies/{books.company_id}/accounts"
    answer = await owner.post(path, json=body)
    assert (answer.status_code, answer.json()["code"]) == (422, "ledger.account.statement_row")
    choice = next(row for row in answer.json()["params"]["rows"] if "bs.cl.advances" in row["tags"])
    assert set(choice) == {"template", "row_code", "label", "tags"}
    made_now = await owner.post(path, json=body | {"tags": choice["tags"]})
    assert made_now.status_code == 201, made_now.text
    cleared = await owner.patch(
        f"/api/v1/ledger/accounts/{made_now.json()['id']}", json={"tags": []}, headers=version(made_now.json())
    )
    assert cleared.json()["code"] == "ledger.account.statement_row"
