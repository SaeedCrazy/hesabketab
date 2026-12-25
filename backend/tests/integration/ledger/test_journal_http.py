"""مسیرهای سند با برنامهٔ واقعی: پاسخ درست، ۴۰۳، ۴۰۴ کسب‌وکار دیگر، تکرار همان درخواست و نسخهٔ دیده‌شده."""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine
from tests.support.http import EdgeUnderTest
from tests.support.ledger import Books, add_company, once, version
from tests.support.tenants import SeedTenant
from tests.support.vouchers import (
    CREATE,
    POST,
    READ,
    SUSPENSE,
    WRITERS,
    add_branch,
    body,
    clerk,
    count,
    dimension,
    json_line,
)

from hesabketab.kernel.http.errors import ErrorCode
from hesabketab.kernel.http.idempotency import REPLAYED_HEADER
from hesabketab.kernel.http.listing import ListRequest
from hesabketab.ledger.api import DimensionService
from hesabketab.ledger.api.journals import JournalQuery

pytestmark = pytest.mark.db
API = "/api/v1/ledger/journals"
REVIEW, VOID, REVERSE = "ledger.journal.review", "ledger.journal.void", "ledger.journal.reverse"


@pytest.fixture
async def api(books: Books, edge: EdgeUnderTest) -> httpx.AsyncClient:
    return await edge.client(books.tenant.owner)


async def drafted(api: httpx.AsyncClient, books: Books, *entries: dict[str, Any], **more: Any) -> dict[str, Any]:
    answer = await api.post(API, json=body(books, *entries, **more), headers=once())
    assert answer.status_code == 201, answer.text
    found: dict[str, Any] = answer.json()
    return found


async def posted(api: httpx.AsyncClient, books: Books, *entries: dict[str, Any], **more: Any) -> dict[str, Any]:
    draft = await drafted(api, books, *entries, **more)
    answer = await api.post(f"{API}/{draft['id']}/submit", headers=once() | version(draft))
    assert (answer.status_code, answer.json()["outcome"]) == (200, "posted"), answer.text
    found: dict[str, Any] = (await api.get(f"{API}/{draft['id']}")).json()
    return found


def revised(request: dict[str, Any], **changes: Any) -> dict[str, Any]:
    """بدنهٔ ویرایش: همان پیش‌نویس، بی شرکت که عوض نمی‌شود."""
    return {name: value for name, value in request.items() if name != "company_id"} | changes


def code(answer: httpx.Response) -> tuple[int, str]:
    return answer.status_code, answer.json()["code"]


# ---------------------------------------------------------------- راه کامل


async def test_a_voucher_from_draft_to_reversal(books: Books, api: httpx.AsyncClient) -> None:
    """مبلغ در پاسخ متن است نه عدد، نشانی سند تازه برمی‌گردد و نسخه با هر تغییر جلو می‌رود."""
    request = body(books, amount=1500)
    created = await api.post(API, json=request, headers=once())
    draft = created.json()
    assert (created.status_code, created.headers["Location"]) == (201, f"{API}/{draft['id']}")
    assert (draft["kind"], draft["status"], draft["lines"][0]["debit"]) == ("draft", "editing", "1500")
    assert draft["reference_no"] is None
    read = await api.get(f"{API}/{draft['id']}")
    assert read.headers["ETag"] == f'"{draft["row_version"]}"'
    edited = await api.put(
        f"{API}/{draft['id']}", json=revised(request, description="شرح تازه"), headers=version(draft)
    )
    assert (edited.status_code, edited.json()["description"]) == (200, "شرح تازه")
    sent = await api.post(f"{API}/{draft['id']}/submit", headers=once() | version(edited.json()))
    assert sent.status_code == 200, sent.text
    assert (sent.json()["outcome"], sent.json()["posting"]["journal_id"]) == ("posted", draft["id"])
    voucher = (await api.get(f"{API}/{draft['id']}")).json()
    assert (voucher["kind"], voucher["status"], voucher["total_debit_base"]) == ("journal", "temporary", "1500")
    assert voucher["reference_no"] == sent.json()["posting"]["reference_no"] == 1
    lines = (await api.get(f"{API}/{draft['id']}/lines", params={"limit": 1})).json()
    assert ([line["line_no"] for line in lines["data"]], lines["page"]["has_more"]) == ([1], True)
    rest = (await api.get(f"{API}/{draft['id']}/lines", params={"cursor": lines["page"]["next_cursor"]})).json()
    assert ([line["credit"] for line in rest["data"]], rest["page"]["has_more"]) == (["1500"], False)

    back = {"date": "2026-11-23", "description": "برگشت سند اشتباه"}
    reversal = await api.post(f"{API}/{draft['id']}/reverse", json=back, headers=once())
    assert reversal.status_code == 200, reversal.text
    mirror = (await api.get(f"{API}/{reversal.json()['journal_id']}")).json()
    assert (mirror["reversal_of_journal_id"], mirror["journal_type"]) == (draft["id"], "reversal")
    assert (await api.get(f"{API}/{draft['id']}")).json()["reversed_by_journal_id"] == mirror["id"]


async def test_a_wrong_voucher_is_voided_and_copied(books: Books, api: httpx.AsyncClient) -> None:
    voucher = await posted(api, books)
    answer = await api.post(f"{API}/{voucher['id']}/void", json={"reason": "دوبار ثبت شده بود"}, headers=once())
    assert answer.status_code == 200, answer.text
    seen = (await api.get(f"{API}/{voucher['id']}")).json()
    assert (seen["status"], seen["voided_by_journal_id"]) == ("voided", answer.json()["journal_id"])
    copy = await api.post(f"{API}/{voucher['id']}/copy", json={"journal_date": "2026-11-24"})
    assert (copy.status_code, copy.json()["kind"], copy.json()["created_via"]) == (201, "draft", "copy"), copy.text
    assert copy.headers["Location"] == f"{API}/{copy.json()['id']}"
    gone = await api.delete(f"{API}/{copy.json()['id']}", headers=version(copy.json()))
    assert gone.status_code == 204, gone.text
    assert code(await api.get(f"{API}/{copy.json()['id']}")) == (404, ErrorCode.LEDGER_JOURNAL_NOT_FOUND.value)


async def test_review_is_a_second_pair_of_eyes(books: Books, edge: EdgeUnderTest, api: httpx.AsyncClient) -> None:
    voucher = await posted(api, books)
    own = await api.post(f"{API}/{voucher['id']}/review")
    assert code(own) == (403, ErrorCode.SOD_VIOLATION.value)
    colleague = await edge.client(clerk(books, READ, REVIEW))
    seen = await colleague.post(f"{API}/{voucher['id']}/review")
    assert (seen.status_code, seen.json()["reviewed_at"] is not None) == (200, True), seen.text


async def test_every_problem_of_a_body_is_answered_at_once(books: Books, api: httpx.AsyncClient) -> None:
    """`validate` چیزی نمی‌نویسد و نشانی هر ایراد همان نشانی در بدنهٔ فرستاده‌شده است."""
    wrong = body(books, json_line(books.account("1201"), 5), json_line(books.account(SUSPENSE), 0, 7))
    answer = await api.post(f"{API}/validate", json=wrong)
    assert answer.status_code == 200, answer.text
    problems = answer.json()["problems"]
    assert ("/lines/0/account_id", ErrorCode.LEDGER_ACCOUNT_CONTROL_ONLY.value) in {
        (item["pointer"], item["code"]) for item in problems
    }
    assert (await api.post(f"{API}/validate", json=body(books))).json() == {"problems": []}
    assert count(books, "journal_draft") == count(books, "journal") == 0
    draft = await drafted(api, books, *wrong["lines"])
    refused = await api.post(f"{API}/{draft['id']}/submit", headers=once() | version(draft))
    assert refused.status_code == 422
    assert {(e["pointer"], e["code"]) for e in refused.json()["errors"]} <= {
        (p["pointer"], p["code"]) for p in problems
    }


@pytest.mark.parametrize(
    "change",
    [
        {"lines": []},
        {"journal_date": "1405/09/01"},
        {"journal_type": "opening"},
        {"source_module": "sales"},
        {"total": 5},
    ],
)
async def test_a_body_that_is_not_a_draft(books: Books, api: httpx.AsyncClient, change: dict[str, Any]) -> None:
    """نوع سندهای سیستمی، نام ماژول مبدأ و فیلد ناشناخته از بیرون پذیرفته نیست (INV-LED-45)."""
    answer = await api.post(API, json=body(books) | change, headers=once())
    if change == {"lines": []}:
        assert answer.status_code == 201  # پیش‌نویس نیمه‌کاره
    else:
        assert answer.status_code == 422, answer.text


# ---------------------------------------------------------------- تکرار و نسخه


@pytest.mark.inv("INV-LED-26")
async def test_inv_led_26_the_same_request_twice_has_one_effect(books: Books, api: httpx.AsyncClient) -> None:
    """همان کلید همان پاسخ را می‌دهد و یک اثر دارد؛ همان کلید با بدنهٔ دیگر رد می‌شود."""
    headers, request = once(), body(books)
    first, again = [await api.post(API, json=request, headers=headers) for _ in range(2)]
    assert (first.status_code, again.status_code, first.json()) == (201, 201, again.json())
    assert count(books, "journal_draft") == 1
    other = await api.post(API, json=request | {"description": "دیگر"}, headers=headers)
    assert other.status_code in {409, 422}
    assert "idempotency" in other.json()["code"]
    draft = first.json()
    steps: list[tuple[str, dict[str, Any] | None, dict[str, str]]] = [
        ("submit", None, version(draft)), ("void", {"reason": "اشتباه بود"}, {}),
    ]  # fmt: skip
    for step, payload, extra in steps:
        headers = once() | extra
        answers = [await api.post(f"{API}/{draft['id']}/{step}", json=payload, headers=headers) for _ in range(2)]
        assert [answer.status_code for answer in answers] == [200, 200], answers[0].text
        assert answers[0].json() == answers[1].json()
    assert count(books, "journal") == 2  # سند و سند ابطالش، نه بیشتر
    voucher = await posted(api, books)
    headers = once()
    answers = [
        await api.post(f"{API}/{voucher['id']}/reverse", json={"date": "2026-11-23"}, headers=headers) for _ in range(2)
    ]
    assert answers[0].json() == answers[1].json()
    assert count(books, "journal") == 4


@pytest.mark.inv("INV-LED-26")
async def test_inv_led_26_a_change_sent_twice_happens_once(
    books: Books, edge: EdgeUnderTest, api: httpx.AsyncClient
) -> None:
    """شبکه‌ای که پاسخ را گم کرده همان درخواست را دوباره می‌فرستد: پاسخ نخست می‌آید، نه «نسخه کهنه است» یا «پیدا نشد»."""
    voucher, draft = await posted(api, books), await drafted(api, books)
    path = f"{API}/{draft['id']}"

    async def twice(client: httpx.AsyncClient, method: str, url: str, **more: Any) -> httpx.Response:
        headers = once() | more.pop("headers", {})
        first, again = [await client.request(method, url, headers=headers, **more) for _ in range(2)]
        assert first.is_success, first.text
        assert again.status_code == first.status_code, again.text
        assert again.headers[REPLAYED_HEADER] == "true"
        if first.content:
            assert again.json() == first.json()
        return first

    changed = await twice(api, "PUT", path, json=revised(body(books, amount=5)), headers=version(draft))
    assert len(books.audits("ledger.journal_draft.updated", UUID(draft["id"]))) == 1
    await twice(api, "POST", f"{API}/{voucher['id']}/copy", json={})
    assert count(books, "journal_draft") == 2
    await twice(api, "DELETE", path, headers=version(changed.json()))
    assert count(books, "journal_draft") == 1
    assert len(books.audits("ledger.journal_draft.discarded", UUID(draft["id"]))) == 1
    reviewer = await edge.client(clerk(books, READ, REVIEW))
    await twice(reviewer, "POST", f"{API}/{voucher['id']}/review")
    assert len(books.audits("ledger.journal.reviewed", UUID(voucher["id"]))) == 1


async def test_money_needs_a_key_and_a_change_needs_the_seen_version(books: Books, api: httpx.AsyncClient) -> None:
    draft = await drafted(api, books)
    path = f"{API}/{draft['id']}"
    for bare in (
        await api.post(API, json=body(books)),
        await api.post(f"{path}/submit", headers=version(draft)),
        await api.post(f"{path}/void", json={"reason": "بی کلید"}),
        await api.post(f"{path}/reverse", json={"date": "2026-11-23"}),
        await api.post(f"{API}/import", json={}),
    ):
        assert (bare.status_code, "idempotency" in bare.json()["code"]) == (428, True), bare.text
    for unseen in (
        await api.put(path, json=revised(body(books))),
        await api.delete(path),
        await api.post(f"{path}/submit", headers=once()),
    ):
        assert unseen.status_code == 428, unseen.text
    await api.put(path, json=revised(body(books, amount=5)), headers=version(draft))
    for stale in (
        await api.put(path, json=revised(body(books)), headers=version(draft)),
        await api.delete(path, headers=version(draft)),
        await api.post(f"{path}/submit", headers=once() | version(draft)),
    ):
        assert code(stale) == (412, ErrorCode.CONCURRENCY_STALE.value)
    assert (await api.get(path)).json()["lines"][0]["debit"] == "5"


# ---------------------------------------------------------------- دسترسی


async def _everything(client: httpx.AsyncClient, books: Books, draft: str, voucher: str) -> dict[str, httpx.Response]:
    """همهٔ مسیرها روی همین دو سند."""
    seen = {"If-Match": '"1"'}
    ids = {"company_id": str(books.company_id)}
    file = ids | {"attachment_id": str(uuid4()), "amount_unit": "IRR"}
    return {
        "list": await client.get(API, params=ids),
        "get": await client.get(f"{API}/{voucher}"),
        "lines": await client.get(f"{API}/{voucher}/lines"),
        "create": await client.post(API, json=body(books), headers=once()),
        "validate": await client.post(f"{API}/validate", json=body(books)),
        "import": await client.post(f"{API}/import", json=file, headers=once()),
        "update": await client.put(f"{API}/{draft}", json=revised(body(books)), headers=seen),
        "delete": await client.delete(f"{API}/{draft}", headers=seen),
        "copy": await client.post(f"{API}/{voucher}/copy", json={}),
        "submit": await client.post(f"{API}/{draft}/submit", headers=once() | seen),
        "review": await client.post(f"{API}/{voucher}/review"),
        "void": await client.post(f"{API}/{voucher}/void", json={"reason": "اشتباه بود"}, headers=once()),
        "reverse": await client.post(f"{API}/{voucher}/reverse", json={"date": "2026-11-23"}, headers=once()),
    }


@pytest.mark.inv("INV-LED-38")
async def test_inv_led_38_another_business_finds_nothing(
    books: Books, edge: EdgeUnderTest, api: httpx.AsyncClient, tenant_b: SeedTenant
) -> None:
    """مالک کسب‌وکار دیگر، با شناسه‌های درست: همه‌جا ۴۰۴، همان پاسخ شناسه‌ای که نیست، و هیچ چیز عوض نمی‌شود."""
    draft, voucher = await drafted(api, books), await posted(api, books)
    stranger = await edge.client(tenant_b.owner)
    answers = await _everything(stranger, books, draft["id"], voucher["id"])
    assert {name: answer.status_code for name, answer in answers.items() if answer.status_code != 404} == {}
    missing = await _everything(stranger, books, str(uuid4()), str(uuid4()))
    assert {name: a.json()["code"] for name, a in answers.items()} == {n: a.json()["code"] for n, a in missing.items()}
    assert (count(books, "journal_draft"), count(books, "journal")) == (1, 1)


@pytest.mark.inv("INV-AUTHZ-08")
@pytest.mark.parametrize(
    ("permissions", "allowed"),
    [
        ((), set()),
        ((READ,), {"list", "get", "lines"}),
        ((READ, CREATE), {"list", "get", "lines", "create", "validate", "import", "update", "copy", "delete"}),
        ((READ, POST), {"list", "get", "lines", "submit"}),
        ((READ, REVIEW), {"list", "get", "lines", "review"}),
        ((READ, VOID), {"list", "get", "lines", "void"}),
        ((READ, REVERSE), {"list", "get", "lines", "reverse"}),
    ],
)
async def test_inv_authz_08_every_route_asks_for_its_own_permission(
    books: Books, edge: EdgeUnderTest, api: httpx.AsyncClient, permissions: tuple[str, ...], allowed: set[str]
) -> None:
    draft, voucher = await drafted(api, books), await posted(api, books)
    member = await edge.client(clerk(books, *permissions))
    answers = await _everything(member, books, draft["id"], voucher["id"])
    refused = {name for name, answer in answers.items() if answer.status_code == 403}
    assert refused == set(answers) - allowed
    assert all(answers[name].json()["code"] == ErrorCode.AUTH_FORBIDDEN.value for name in refused)


# ---------------------------------------------------------------- فهرست


async def ids(client: httpx.AsyncClient, books: Books, **params: Any) -> list[str]:
    answer = await client.get(API, params={"company_id": str(books.company_id), **params})
    assert answer.status_code == 200, answer.text
    return [row["id"] for row in answer.json()["data"]]


async def test_the_list_shows_drafts_and_vouchers_and_filters_them(books: Books, api: httpx.AsyncClient) -> None:
    """حساب گروه یعنی زیرحساب‌هایش، تفصیلی ادغام‌شده همراه برنده‌اش، و فیلتر غلط هرگز نادیده گرفته نمی‌شود."""
    winner = dimension(books, "cost_center", "W")
    loser = dimension(books, "cost_center", "L")
    rent = json_line(books.account("7202"), 5, dimensions={"cost_center": str(loser)})
    first = await posted(api, books, rent, json_line(books.account("7205"), 0, 5), journal_date="2026-10-01")
    second = await posted(api, books, amount=7)
    draft = await drafted(api, books, journal_date="2026-12-01", journal_type="adjustment")
    everything = [draft["id"], second["id"], first["id"]]  # تازه‌ترین تاریخ نخست
    assert await ids(api, books) == everything
    assert await ids(api, books, sort="journal_date") == everything[::-1]
    assert await ids(api, books, status="editing") == [draft["id"]]
    assert await ids(api, books, status="temporary") == [second["id"], first["id"]]
    assert await ids(api, books, journal_type="adjustment") == [draft["id"]]
    assert await ids(api, books, reference_no="1") == [first["id"]]
    assert await ids(api, books, journal_date__gte="2026-11-01", journal_date__lt="2026-12-01") == [second["id"]]
    assert await ids(api, books, account_id=str(books.account("7202"))) == [first["id"]]
    assert await ids(api, books, account_id=str(books.account("72"))) == everything
    assert await ids(api, books, dimension_value_id=str(loser)) == [first["id"]]
    assert await ids(api, books, dimension_value_id=str(winner)) == []
    async with books.write() as uow:
        await DimensionService().merge_own(uow, loser, winner)
    assert await ids(api, books, dimension_value_id=str(winner)) == [first["id"]]
    assert (
        await ids(api, books, account_id=str(uuid4())) == await ids(api, books, dimension_value_id=str(uuid4())) == []
    )
    for wrong in ({"status": "open"}, {"stat": "editing"}, {"sort": "description"}, {"limit": "500"}):
        answer = await api.get(API, params={"company_id": str(books.company_id), **wrong})
        assert answer.status_code in {400, 422}, (wrong, answer.text)
    assert (await api.get(API)).status_code == 422  # شرکت نام برده نشده


async def test_pages_cover_every_voucher_once(books: Books, api: httpx.AsyncClient) -> None:
    """سندهای یک روز هم با شناسه از هم جدا می‌شوند؛ سندی که میان دو صفحه ساخته شود جای دیگری را عوض نمی‌کند."""
    made = {(await drafted(api, books))["id"] for _ in range(5)} | {(await posted(api, books))["id"] for _ in range(4)}
    seen: list[str] = []
    params: dict[str, Any] = {"company_id": str(books.company_id), "limit": 2}
    while True:
        page = (await api.get(API, params=params)).json()
        seen += [row["id"] for row in page["data"]]
        if not page["page"]["has_more"]:
            break
        params["cursor"] = page["page"]["next_cursor"]
        await drafted(api, books, journal_date="2026-12-20")
    assert len(seen) == len(set(seen)) == 9
    assert set(seen) == made


async def test_a_page_of_the_list_reads_only_that_page(books: Books) -> None:
    """ترتیب پیش‌فرض از خود نمایهٔ تاریخ دو جدول می‌آید. اگر روزی نوع یک ستون در دو طرف اجتماع فرق کند یا شرط کسب‌وکار از
    بیرون آن برداشته شود، هر صفحه همهٔ سندهای شرکت را می‌خواند و مرتب می‌کند؛ این آزمون همان روز می‌شکند."""
    seen: list[tuple[str, Any]] = []

    def grab(_conn: Any, _cursor: Any, statement: str, parameters: Any, *_: Any) -> None:
        seen.append((statement, parameters))

    request = ListRequest(limit=50)
    event.listen(Engine, "before_cursor_execute", grab)
    try:
        async with books.read() as uow:
            await JournalQuery().list(uow, books.company_id, request)
    finally:
        event.remove(Engine, "before_cursor_execute", grab)
    [(statement, parameters)] = [item for item in seen if "UNION ALL" in item[0]]
    with books.session() as conn:
        conn.execute("SET LOCAL enable_seqscan = off")
        plan = "\n".join(str(row["QUERY PLAN"]) for row in conn.execute("EXPLAIN " + statement, parameters))
    assert "Merge Append" in plan
    assert "Presorted Key: journal.journal_date" in plan
    assert {"journal_date_idx", "journal_draft_date_idx"} <= set(re.findall(r"\w+_idx", plan)), plan


@pytest.mark.inv("INV-LED-38")
async def test_inv_led_38_a_branch_clerk_reads_only_that_branch(
    books: Books, edge: EdgeUnderTest, api: httpx.AsyncClient
) -> None:
    """فهرست، خود سند و سطرهایش یک چیز می‌گویند: سندی با یک سطر در شعبهٔ دیگر اصلاً دیده نمی‌شود."""
    own, other = add_branch(books, "b1"), add_branch(books, "b2")
    suspense, revenue = books.account(SUSPENSE), books.account("7205")

    def in_branches(debit: UUID | None, credit: UUID | None) -> list[dict[str, Any]]:
        chosen: list[dict[str, Any]] = [
            {} if branch is None else {"branch_id": str(branch)} for branch in (debit, credit)
        ]
        return [json_line(suspense, 9, **chosen[0]), json_line(revenue, 0, 9, **chosen[1])]

    whole = await posted(api, books, branch_id=str(own))
    mixed = await posted(api, books, *in_branches(own, other), branch_id=str(own))
    mixed_draft = await drafted(api, books, *in_branches(None, other), branch_id=str(own))
    foreign = await posted(api, books, branch_id=str(other))
    companywide = await posted(api, books)
    draft = await drafted(api, books, branch_id=str(own))
    clerk_api = await edge.client(clerk(books, *WRITERS, branch=[own]))
    assert set(await ids(clerk_api, books)) == {whole["id"], draft["id"]}
    for hidden in (mixed, mixed_draft, foreign, companywide):
        for path in ("", "/lines"):
            assert (await clerk_api.get(f"{API}/{hidden['id']}{path}")).status_code == 404
    for path in ("", "/lines"):
        assert (await clerk_api.get(f"{API}/{whole['id']}{path}")).status_code == 200
    two = await edge.client(clerk(books, READ, branch=[own, other]))
    assert set(await ids(two, books)) == {v["id"] for v in (whole, mixed, mixed_draft, foreign, draft)}


async def test_a_clerk_of_one_company_reads_that_company(
    books: Books, edge: EdgeUnderTest, api: httpx.AsyncClient
) -> None:
    voucher = await posted(api, books)
    second = add_company(books.db, books.tenant)
    foreign = await edge.client(clerk(books, READ, company=[second]))
    answer = await foreign.get(API, params={"company_id": str(books.company_id)})
    assert answer.status_code == 404
    assert (await foreign.get(f"{API}/{voucher['id']}")).status_code == 404


# ---------------------------------------------------------------- یک بررسی کوتاه از شمارهٔ دنباله‌دار


async def test_discarding_a_draft_burns_no_number(books: Books, api: httpx.AsyncClient) -> None:
    """پیش‌نویس شماره ندارد؛ پس حذفش در دفتر جای خالی نمی‌گذارد (INV-NUM-01)."""
    for _ in range(3):
        draft = await drafted(api, books)
        assert (await api.delete(f"{API}/{draft['id']}", headers=version(draft))).status_code == 204
    assert [(await posted(api, books))["reference_no"] for _ in range(2)] == [1, 2]
