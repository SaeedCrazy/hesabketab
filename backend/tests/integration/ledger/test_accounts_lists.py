"""فهرست‌ها: دامنهٔ شرکت، جست‌وجوی فارسی، فیلتر و صفحه‌بندی حساب، تفصیلی، قاعده، سال و نرخ (INV-LED-16)."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import httpx
import pytest
from tests.support.http import EdgeUnderTest
from tests.support.ledger import RENT, SALES, Books, add_company, member_with, once, version

from hesabketab.ledger.api.accounts import AccountService
from hesabketab.ledger.api.calendar import FiscalCalendarService

pytestmark = pytest.mark.db
API = "/api/v1/ledger"
READ = ("ledger.account.read", "ledger.dimension.read", "ledger.mapping.read", "ledger.fiscal.read")


async def items(client: httpx.AsyncClient, path: str, **params: Any) -> list[dict[str, Any]]:
    answer = await client.get(f"{API}{path}", params=params)
    assert answer.status_code == 200, answer.text
    found: list[dict[str, Any]] = answer.json()["data"]
    return found


async def codes(client: httpx.AsyncClient, path: str, **params: Any) -> list[str]:
    return [item["code"] for item in await items(client, path, **params)]


@pytest.fixture
async def owner(books: Books, edge: EdgeUnderTest) -> httpx.AsyncClient:
    return await edge.client(books.tenant.owner)


async def test_accounts_are_found_as_people_type_them(books: Books, owner: httpx.AsyncClient) -> None:
    path = f"/companies/{books.company_id}/accounts"
    assert RENT in await codes(owner, path, q="اجاره")
    assert RENT in await codes(owner, path, q="۷۲۰۲")  # رقم فارسی
    assert (await codes(owner, path, q="720"))[:3] == ["7201", "7202", "7203"]
    assert all("720" in code for code in await codes(owner, path, q="720"))
    arabic = b"\\u0628\\u0627\\u0646\\u0643".decode("unicode_escape")  # «بانك» با کاف عربی
    assert "1102" in await codes(owner, path, q=arabic)
    assert await codes(owner, path, q="%") == []  # نویسهٔ الگو خودش جست‌وجو می‌شود
    below = await items(owner, path, parent_id=str(books.account("72")))
    assert {item["parent_id"] for item in below} == {str(books.account("72"))}
    assert {item["account_type"] for item in await items(owner, path, account_type="income")} == {"income"}


async def test_pages_of_accounts_cover_the_chart_once(books: Books, owner: httpx.AsyncClient) -> None:
    seen: list[str] = []
    params: dict[str, Any] = {"limit": 50}
    while True:
        page = (await owner.get(f"{API}/companies/{books.company_id}/accounts", params=params)).json()
        seen += [item["code"] for item in page["data"]]
        if not page["page"]["has_more"]:
            break
        params["cursor"] = page["page"]["next_cursor"]
    stored = books.rows("SELECT code FROM ledger.account WHERE company_id = %s", books.company_id)
    assert len(seen) == len(set(seen)) == len(stored)
    tree = (await owner.get(f"{API}/companies/{books.company_id}/accounts/tree")).json()["accounts"]
    assert {node["code"] for node in tree} == set(seen)
    place = {node["id"]: index for index, node in enumerate(tree)}
    assert all(node["parent_id"] is None or place[node["parent_id"]] < place[node["id"]] for node in tree)


async def test_a_member_of_one_company_sees_that_company(books: Books, edge: EdgeUnderTest) -> None:
    """دسترسی به شرکت یکم، فهرست شرکت دوم را نمی‌دهد؛ حتی با شناسهٔ درست حساب آن."""
    second = Books(books.db, books.tenant, add_company(books.db, books.tenant))
    async with second.write() as uow:
        await AccountService().apply_template(uow, second.company_id, "ir.general", 1)
        await FiscalCalendarService().create_first_year(uow, second.company_id, 1405)
    clerk = await edge.client(member_with(books.db, books.tenant, *READ, company=books.company_id))
    assert RENT in await codes(clerk, f"/companies/{books.company_id}/accounts", q=RENT)
    for path in (
        f"/companies/{second.company_id}/accounts", f"/companies/{second.company_id}/accounts/tree",
        f"/companies/{second.company_id}/posting-rules", f"/companies/{second.company_id}/fiscal-years",
        f"/companies/{second.company_id}/mapping/readiness", f"/accounts/{second.account(SALES)}",
        f"/fiscal-periods/{second.periods()[0]['id']}/history",
    ):  # fmt: skip
        assert (await clerk.get(API + path)).status_code == 404, path


async def test_values_of_a_company_stay_in_it(books: Books, edge: EdgeUnderTest, owner: httpx.AsyncClient) -> None:
    second = add_company(books.db, books.tenant)
    path = f"/dimension-types/{books.dimension_type('cost_center')}/values"
    for code, company in (("SHARED", None), ("OURS", books.company_id), ("THEIRS", second)):
        body = {"code": code, "name": f"مرکز {code}", "company_id": company and str(company)}
        answer = await owner.post(API + path, json=body, headers=once())
        assert answer.status_code == 201, answer.text
    clerk = await edge.client(member_with(books.db, books.tenant, *READ, company=books.company_id))
    assert set(await codes(owner, path)) == {"SHARED", "OURS", "THEIRS"}
    assert set(await codes(clerk, path)) == {"SHARED", "OURS"}


async def test_a_wrong_filter_is_never_ignored(books: Books, owner: httpx.AsyncClient) -> None:
    for path, params in (
        (f"/companies/{books.company_id}/accounts", {"typ": "income"}),
        (f"/companies/{books.company_id}/accounts", {"sort": "secret"}),
        ("/coa-templates/ir.general/1/coverage", {"modules": "sales,,tax"}),
        (f"/companies/{books.company_id}/mapping/readiness", {"modules": "saless"}),
    ):
        answer = await owner.get(API + path, params=params)
        assert answer.status_code in {400, 422}, (path, answer.text)


async def test_the_reason_of_opening_a_period_reaches_the_history(books: Books, owner: httpx.AsyncClient) -> None:
    period = books.periods()[0]["id"]
    path = f"{API}/fiscal-periods/{period}"
    for body in ({"to": "closed"}, {"to": "open", "reason": "سند جاافتاده پیدا شد"}):
        answer = await owner.post(f"{path}/status", json=body, headers=once())
        assert answer.status_code == 200, answer.text
    newest = (await owner.get(f"{path}/history", params={"limit": 1})).json()
    assert [(e["to_status"], e["reason"]) for e in newest["data"]] == [("open", "سند جاافتاده پیدا شد")]
    assert newest["page"]["has_more"] is True
    rest = (await owner.get(f"{path}/history", params={"cursor": newest["page"]["next_cursor"]})).json()
    assert [(e["to_status"], e["reason"]) for e in rest["data"]] == [("closed", None)]
    assert rest["page"]["has_more"] is False


async def test_the_templates_come_in_pages(owner: httpx.AsyncClient) -> None:
    path = f"{API}/coa-templates"
    everything = (await owner.get(path)).json()
    keys = [(row["code"], row["version"]) for row in everything["data"]]
    assert ("ir.general", 1) in keys
    assert keys == sorted(keys)
    found, cursor = [], None
    while True:
        page = (await owner.get(path, params={"limit": 2} | ({"cursor": cursor} if cursor else {}))).json()
        found += [(row["code"], row["version"]) for row in page["data"]]
        cursor = page["page"]["next_cursor"]
        if cursor is None:
            break
    assert found == keys


async def test_the_history_of_a_period_is_never_cut(books: Books, owner: httpx.AsyncClient) -> None:
    """دوره‌ای که سال‌ها باز و بسته شده؛ هیچ ردیفی بی‌خبر از فهرست نمی‌افتد."""
    period = books.periods()[0]["id"]
    with books.db.admin() as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute(
            "INSERT INTO ledger.period_status_event (tenant_id, period_id, from_status, to_status, occurred_at)"
            " SELECT %s, %s, 'open', 'closed', timestamptz '2026-04-01' + n * interval '1 minute'"
            " FROM generate_series(1, 230) n",
            (books.tenant.id, period),
        )
    path, seen, cursor = f"{API}/fiscal-periods/{period}/history", [], None
    while True:
        page = (await owner.get(path, params={"limit": 100} | ({"cursor": cursor} if cursor else {}))).json()
        seen += [row["occurred_at"] for row in page["data"]]
        cursor = page["page"]["next_cursor"]
        if cursor is None:
            break
    assert len(seen) == len(set(seen)) == 230
    assert seen == sorted(seen, reverse=True)


async def test_an_account_is_edited_with_the_version_that_was_read(books: Books, owner: httpx.AsyncClient) -> None:
    path = f"{API}/accounts/{books.account(RENT)}"
    first = await owner.get(path)
    assert first.headers["ETag"] == version(first.json())["If-Match"]
    changed = await owner.patch(path, json={"name": "اجارهٔ دفتر"}, headers=version(first.json()))
    assert (changed.status_code, changed.json()["name"]) == (200, "اجارهٔ دفتر")
    late = await owner.patch(path, json={"name": "اجارهٔ انبار"}, headers=version(first.json()))
    assert late.status_code == 412
    assert (await owner.get(f"{API}/accounts/{uuid4()}")).status_code == 404
