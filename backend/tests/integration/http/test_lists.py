"""فهرست‌ها روی مسیر واقعی: صفحه‌بندی keyset، فیلتر، مرتب‌سازی و cursor (INV-API-07، INV-API-08)."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote
from uuid import UUID

import httpx
import pytest
from tests.support.http import EdgeUnderTest
from tests.support.http_sample import Sample
from tests.support.tenants import SeedTenant

pytestmark = pytest.mark.db

ROWS = "/api/v1/core/rows"
IDS = [str(UUID(int=i)) for i in range(1, 26)]
RANK = {row_id: i // 4 for i, row_id in enumerate(IDS, start=1)}


async def walk(api: httpx.AsyncClient, limit: int, **query: Any) -> list[dict[str, Any]]:
    """همهٔ صفحه‌ها تا آخر."""
    rows: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        page = {"cursor": cursor} if cursor else {}
        response = await api.get(ROWS, params={"limit": limit} | query | page)
        assert response.status_code == 200, response.text
        body = response.json()
        assert set(body) == {"data", "page"}
        assert (body["page"]["has_more"], body["page"]["limit"]) == (body["page"]["next_cursor"] is not None, limit)
        rows += body["data"]
        cursor = body["page"]["next_cursor"]
        if cursor is None:
            return rows
        assert len(body["data"]) == limit


def ids(rows: list[dict[str, Any]]) -> list[str]:
    return [row["id"] for row in rows]


@pytest.mark.inv("INV-API-07")
@pytest.mark.parametrize("limit", [1, 4, 5, 24, 25, 200])
async def test_pages_join_to_the_whole_list(api: httpx.AsyncClient, limit: int) -> None:
    expected = sorted(IDS, key=lambda i: (RANK[i], i), reverse=True)  # پیش‌فرض: -rank و id هم‌جهت آن
    assert ids(await walk(api, limit)) == expected


@pytest.mark.inv("INV-API-07")
async def test_mixed_directions(api: httpx.AsyncClient) -> None:
    rows = await walk(api, 3, sort="-rank,name")
    assert [(-row["rank"], row["name"]) for row in rows] == sorted((-row["rank"], row["name"]) for row in rows)
    assert sorted(ids(rows)) == IDS


@pytest.mark.inv("INV-API-08")
@pytest.mark.parametrize(
    ("query", "count"),
    [
        ({"state": "closed"}, 8),
        ({"state__ne": "closed"}, 17),
        ({"state__in": "closed,open"}, 25),
        ({"state__nin": "closed"}, 17),
        ({"rank": "0"}, 3),
        ({"rank__gt": "5"}, 2),
        ({"rank__lte": "0"}, 3),
        ({"rank__between": "1,2"}, 8),
        ({"rank__isnull": "true"}, 0),
        ({"rank__isnull": "false"}, 25),
        ({"name__startswith": "نام 2"}, 7),
        ({"name__contains": "۲۵"}, 1),  # رقم فارسی همان رقم است
        ({"name__contains": "%"}, 0),  # نویسهٔ LIKE متن ساده است
        ({"q": "نام ٢٥"}, 1),
        ({"state": "open", "rank__gte": "6"}, 1),
    ],
)
async def test_filters(api: httpx.AsyncClient, query: dict[str, str], count: int) -> None:
    assert len(await walk(api, 50, **query)) == count


@pytest.mark.inv("INV-API-08")
@pytest.mark.parametrize(
    "query",
    ["colour=red", "state__gt=open", "rank__contains=1", "Rank=1", "sort=state", "sort=rank,rank", "sort=--rank",
     "state=open&state=closed", "limit=5&limit=6", "sort="],
)  # fmt: skip
async def test_unknown_parameters_are_refused(api: httpx.AsyncClient, query: str) -> None:
    response = await api.get(f"{ROWS}?{query}")
    assert (response.status_code, response.json()["code"]) == (400, "core.filter.unsupported"), response.text


@pytest.mark.parametrize(
    ("query", "pointer"),
    [
        ("limit=0", "/query/limit"),
        ("limit=201", "/query/limit"),
        ("rank=x", "/query/rank"),
        ("state=lost", "/query/state"),
        ("state__in=open,lost", "/query/state__in"),
        ("rank__between=1", "/query/rank__between"),
        ("rank__between=1,2,3", "/query/rank__between"),
        ("state__in=" + "open," * 101 + "open", "/query/state__in"),
        # جست‌وجوی خالی یعنی «همه»؛ کاربر آن را نتیجهٔ جست‌وجو می‌پنداشت
        ("q=", "/query/q"),
        ("q=%20%20", "/query/q"),
        ("q=%E2%80%8C", "/query/q"),  # فقط نیم‌فاصله
        ("name__contains=%20", "/query/name__contains"),
        ("name__startswith=%E2%80%8C", "/query/name__startswith"),
    ],
)
async def test_bad_values_name_their_parameter(api: httpx.AsyncClient, query: str, pointer: str) -> None:
    response = await api.get(f"{ROWS}?{query}")
    assert (response.status_code, response.json()["code"]) == (422, "core.validation.failed")
    assert [e["pointer"] for e in response.json()["errors"]] == [pointer]


async def test_totals_are_counted_on_request(api: httpx.AsyncClient) -> None:
    page = (await api.get(ROWS, params={"limit": 2})).json()["page"]
    assert "total" not in page
    page = (await api.get(ROWS, params={"limit": 2, "include_total": "true", "state": "closed"})).json()["page"]
    assert page["total"] == {"value": 8, "relation": "eq"}


async def first_cursor(api: httpx.AsyncClient, **query: Any) -> str:
    return str((await api.get(ROWS, params={"limit": 2} | query)).json()["page"]["next_cursor"])


@pytest.mark.parametrize("change", [{"state": "open"}, {"sort": "rank"}, {"q": "نام"}, {"rank__gt": "1"}])
async def test_a_cursor_belongs_to_its_filters_and_order(api: httpx.AsyncClient, change: dict[str, str]) -> None:
    response = await api.get(ROWS, params={"cursor": await first_cursor(api)} | change)
    assert (response.status_code, response.json()["code"]) == (400, "core.pagination.cursor_mismatch")


async def test_a_page_size_may_change_between_pages(api: httpx.AsyncClient) -> None:
    rest = await api.get(ROWS, params={"cursor": await first_cursor(api), "limit": 200})
    assert (rest.status_code, len(rest.json()["data"])) == (200, 23)


async def test_a_cursor_of_another_tenant_is_refused(
    edge: EdgeUnderTest, api: httpx.AsyncClient, tenant_b: SeedTenant
) -> None:
    stranger = await edge.client(tenant_b.owner)
    response = await stranger.get(ROWS, params={"cursor": await first_cursor(api)})
    assert (response.status_code, response.json()["code"]) == (400, "core.pagination.cursor_mismatch")


@pytest.mark.parametrize("forged", ["", "x", "x.y", "é.é", ".", "a" * 2000, "e30.AAAAAAAAAAAAAAAAAAAAAA"])
async def test_a_forged_cursor_is_refused(api: httpx.AsyncClient, forged: str) -> None:
    response = await api.get(f"{ROWS}?cursor={quote(forged)}")
    assert (response.status_code, response.json()["code"]) == (400, "core.pagination.cursor_invalid")


async def test_a_nul_character_never_reaches_the_database(api: httpx.AsyncClient, sample: Sample) -> None:
    response = await api.get(f"{ROWS}?q=a%00b")
    assert (response.status_code, response.json()["code"]) == (400, "core.request.invalid")
