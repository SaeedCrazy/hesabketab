"""سری‌ها، انتخاب پیش‌فرض، تخصیص و مسیرهای HTTP شماره‌گذاری (INV-NUM-01، 02، 04)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import replace
from datetime import date
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from sqlalchemy import text
from tests.support.concurrency import failures, race
from tests.support.database import Database
from tests.support.http import EdgeUnderTest, serving
from tests.support.numbering import (
    INVOICE,
    NOWRUZ_1405,
    JalaliFiscalYears,
    add_branch,
    add_device,
    counters,
    device_spec,
    ensure,
    issued,
    series_spec,
)
from tests.support.runtime import rows
from tests.support.scopes import allow_scopes
from tests.support.settings import replacing
from tests.support.tenants import SeedTenant, ctx_for

from hesabketab.core.api.numbering import (
    AllocatedNumber,
    Allocation,
    NumberingService,
    ResetPolicy,
    SeriesScope,
    SeriesSpec,
)
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import UnitOfWork, unit_of_work
from hesabketab.kernel.http.errors import CATALOG, ErrorCode, ProblemError
from hesabketab.kernel.ports import fiscal_year_lookup
from hesabketab.kernel.settings import Settings

pytestmark = pytest.mark.db
SERIES = "/api/v1/core/number-series"
RESERVATIONS = "/api/v1/core/number-reservations"
MANAGER = {"core.numbering.read", "core.numbering.manage", "core.numbering.reserve", "core.numbering.void"}
NUMBERS = NumberingService()
DAY = date(2026, 11, 22)  # ۱ آذر ۱۴۰۵
Allow = Callable[..., Any]
# خط تازه، زنگ، جهت‌گردان، نشان ترتیب، عرض صفر، فاصله، فاصلهٔ نشکن، نیم‌فاصله، آکولاد، رقم فارسی و عربی
HIDDEN = ["\n", "\x07", "\u202e", "\u2066", "\u200b", " ", "\xa0", "\u200c", "{", "۱", "\u0663"]


@pytest.fixture
def years() -> Iterator[JalaliFiscalYears]:
    fake = JalaliFiscalYears()
    fiscal_year_lookup.clear()
    fiscal_year_lookup.bind(fake)
    yield fake
    fiscal_year_lookup.clear()


async def take(tenant: SeedTenant, day: date = DAY, **values: Any) -> AllocatedNumber:
    async with unit_of_work(ctx_for(tenant.owner), TxMode.WRITE) as uow:
        return await allocate(uow, tenant, day, **values)


async def allocate(uow: UnitOfWork, tenant: SeedTenant, day: date = DAY, **values: Any) -> AllocatedNumber:
    wanted: dict[str, Any] = {
        "company_id": tenant.company_id,
        "doc_type": INVOICE,
        "doc_id": uuid4(),
        "doc_date": day,
    } | values
    return await NUMBERS.allocate(uow, **wanted)


async def refused(awaitable: Any) -> ErrorCode:
    with pytest.raises(ProblemError) as caught:
        await awaitable
    return caught.value.code


# ---------------------------------------------------------------- تخصیص


@pytest.mark.inv("INV-NUM-02")
async def test_a_document_has_one_number_in_a_series(db: Database, db_router: DbRouter, tenant_a: SeedTenant) -> None:
    series_id = await ensure(tenant_a, series_spec(tenant_a))
    document = uuid4()
    first = await take(tenant_a, doc_id=document)
    assert (first.value, first.formatted, first.series_id) == (1, "1405-0001", series_id)
    assert await refused(take(tenant_a, doc_id=document)) is ErrorCode.NUMBERING_ALREADY_ISSUED
    assert (await take(tenant_a)).value == 2  # شمارهٔ تلاش ردشده نسوخته است
    [row] = [r for r in issued(db, series_id) if r["doc_id"] == document]
    assert (row["id"], row["doc_type"], row["issued_by"]) == (first.number_id, INVOICE, tenant_a.owner.user_id)
    # همان سند در سری دیگر (مثل شمارهٔ دائم سند حسابداری) آزاد است
    other = await ensure(tenant_a, series_spec(tenant_a, code="second", is_default=False, pattern="B-{seq}"))
    assert (await take(tenant_a, doc_id=document, series_id=other)).formatted == "B-1"


@pytest.mark.inv("INV-NUM-02")
async def test_two_requests_for_one_document_give_one_number(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    series_id = await ensure(tenant_a, series_spec(tenant_a))
    document = uuid4()
    found = await race(6, lambda _: take(tenant_a, doc_id=document))
    assert [f.code for f in failures(found) if isinstance(f, ProblemError)] == [ErrorCode.NUMBERING_ALREADY_ISSUED] * 5
    assert (len(issued(db, series_id)), counters(db, series_id)) == (1, {"jy:1405": 2})


async def test_the_most_specific_default_series_wins(db: Database, db_router: DbRouter, tenant_a: SeedTenant) -> None:
    await ensure(tenant_a, series_spec(tenant_a, pattern="C-{seq}"))
    place = {"scope": SeriesScope.BRANCH, "branch_id": tenant_a.branch_id}
    await ensure(tenant_a, series_spec(tenant_a, code="branch", pattern="{branch}-{seq}", **place))
    assert (await take(tenant_a)).formatted == "C-1"
    assert (await take(tenant_a, branch_id=tenant_a.branch_id)).formatted.endswith("-1")
    assert (await take(tenant_a, branch_id=tenant_a.branch_id)).formatted != "C-2"
    assert (await take(tenant_a)).formatted == "C-2"
    device = add_device(db, tenant_a)
    await ensure(tenant_a, device_spec(tenant_a, device))
    late = take(tenant_a, branch_id=tenant_a.branch_id, device_id=device)
    assert await refused(late) is ErrorCode.NUMBERING_ALLOCATION_MODE  # شمارهٔ صندوق را خود صندوق می‌دهد


async def test_a_series_is_never_used_outside_its_place(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    branch = await ensure(
        tenant_a, series_spec(tenant_a, code="branch", scope=SeriesScope.BRANCH, branch_id=tenant_a.branch_id)
    )
    not_found = ErrorCode.NUMBERING_SERIES_NOT_FOUND
    assert await refused(take(tenant_a, series_id=branch)) is not_found  # سند بی شعبه
    assert (
        await refused(take(tenant_a, series_id=branch, company_id=uuid4(), branch_id=tenant_a.branch_id)) is not_found
    )
    assert await refused(take(tenant_b, series_id=branch, branch_id=tenant_a.branch_id)) is not_found
    assert await refused(take(tenant_a, doc_type="test.unknown")) is not_found
    allocated = await take(tenant_a, series_id=branch, branch_id=tenant_a.branch_id)
    assert allocated.value == 1
    wrong = take(tenant_a, series_id=branch, branch_id=tenant_a.branch_id, doc_type="test.other")
    assert await refused(wrong) is ErrorCode.NUMBERING_ALLOCATION_MODE


async def test_a_missing_fiscal_year_is_said_before_any_lock(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, years: JalaliFiscalYears
) -> None:
    fiscal = series_spec(tenant_a, reset_policy=ResetPolicy.FISCAL_YEAR, pattern="{fy}/{seq:3}")
    series_id = await ensure(tenant_a, fiscal)
    years.missing = {1406}
    with pytest.raises(ProblemError) as caught:
        await take(tenant_a, date(2027, 3, 21))
    assert caught.value.code is ErrorCode.NUMBERING_FISCAL_YEAR_NOT_FOUND
    assert caught.value.params == {"date": "2027-03-21"}
    assert counters(db, series_id) == {}
    assert (await take(tenant_a, date(2027, 3, 20))).formatted == "1405/001"
    assert counters(db, series_id) == {years.key(tenant_a.company_id, 1405): 2}


async def test_a_document_dated_in_a_past_period_continues_that_period(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    await ensure(tenant_a, series_spec(tenant_a))
    before = date(2026, 3, 20)
    formatted = [(await take(tenant_a, day)).formatted for day in (before, NOWRUZ_1405, before, NOWRUZ_1405)]
    assert formatted == ["1404-0001", "1405-0001", "1404-0002", "1405-0002"]


# ---------------------------------------------------------------- ساخت و تغییر سری


async def test_ensure_series_is_idempotent_and_keeps_the_edits_of_the_user(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    spec = series_spec(tenant_a)
    found = await race(6, lambda _: ensure(tenant_a, spec))
    assert failures(found) == []
    assert len(set(found)) == 1
    series_id = found[0]
    with db.admin() as conn:
        conn.execute(
            "UPDATE core.number_series SET name = 'نام کاربر', pattern = 'U-{seq}' WHERE id = %s", (series_id,)
        )
    assert await ensure(tenant_a, spec) == series_id
    assert rows(db, "SELECT name, pattern FROM core.number_series WHERE id = %s", series_id) == [
        {"name": "نام کاربر", "pattern": "U-{seq}"}
    ]
    # کاربر پیش‌تر پیش‌فرض دیگری دارد: سری تازهٔ ماژول آن را کنار نمی‌زند
    late = await ensure(tenant_a, series_spec(tenant_a, code="late"))
    assert rows(db, "SELECT is_default FROM core.number_series WHERE id = %s", late) == [{"is_default": False}]
    audited = "SELECT count(*) AS n FROM core.audit_log WHERE tenant_id = %s AND action = 'core.number_series.create'"
    assert rows(db, audited, tenant_a.id) == [{"n": 2}]


@pytest.mark.parametrize(
    "edit",
    [{"start_value": 1000}, {"reset_policy": "never", "pattern": "S-{seq}"}, {"name": "نام کاربر"}, {"prefix": "Z"},
     {"is_default": False}, {"is_active": False}],
    ids="-".join,
)  # fmt: skip
async def test_a_series_the_user_edited_is_still_the_series_of_the_module(
    api: httpx.AsyncClient, tenant_a: SeedTenant, edit: dict[str, Any]
) -> None:
    """هر ویرایشی که PATCH می‌پذیرد؛ وگرنه نصب دوبارهٔ ماژول پس از ارتقا با «سری تکراری» می‌ایستاد."""
    spec = series_spec(tenant_a, pattern="{jy}-{seq}")
    series_id = await ensure(tenant_a, spec)
    assert (await api.patch(f"{SERIES}/{series_id}", json=edit, headers=replacing(1))).status_code == 200
    assert await ensure(tenant_a, spec) == series_id


async def test_a_till_moved_to_another_branch_keeps_its_series(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    device = add_device(db, tenant_a)
    spec = device_spec(tenant_a, device)
    series_id = await ensure(tenant_a, spec)
    other = add_branch(db, tenant_a)
    with db.admin() as conn:
        conn.execute("UPDATE core.device SET branch_id = %s WHERE id = %s", (other, device))
    assert await ensure(tenant_a, spec) == series_id
    assert await ensure(tenant_a, replace(spec, branch_id=other)) == series_id


async def test_a_series_of_another_kind_with_the_same_code_is_refused(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    spec = series_spec(tenant_a)
    await ensure(tenant_a, spec)
    branch = {"scope": SeriesScope.BRANCH, "branch_id": tenant_a.branch_id}
    till = device_spec(tenant_a, add_device(db, tenant_a), code="K1")
    for wrong in (
        series_spec(tenant_a, doc_type="test.other"),
        series_spec(tenant_a, **branch),
        series_spec(tenant_a, allocation=Allocation.RESERVED_RANGES),
        replace(till, code=spec.code),
    ):
        assert await refused(ensure(tenant_a, wrong)) is ErrorCode.NUMBERING_SERIES_TAKEN
    of_branch = series_spec(tenant_a, code="branch", **branch)
    await ensure(tenant_a, of_branch)
    moved = replace(of_branch, branch_id=add_branch(db, tenant_a))
    assert await refused(ensure(tenant_a, moved)) is ErrorCode.NUMBERING_SERIES_TAKEN
    await ensure(tenant_a, till)
    stolen = replace(till, device_id=add_device(db, tenant_a, "صندوق دوم"))
    assert await refused(ensure(tenant_a, stolen)) is ErrorCode.NUMBERING_SERIES_TAKEN


async def test_a_spec_of_another_tenant_is_refused(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    async def with_company(spec: SeriesSpec) -> None:
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            await NUMBERS.ensure_series(uow, spec)

    assert await refused(with_company(series_spec(tenant_b))) is ErrorCode.RESOURCE_NOT_FOUND
    foreign = add_device(db, tenant_b)
    spec = device_spec(tenant_a, foreign)
    assert await refused(with_company(spec)) is ErrorCode.NUMBERING_DEVICE_MISMATCH


@pytest.mark.inv("INV-NUM-04")
async def test_a_used_series_keeps_its_structure(db: Database, db_router: DbRouter, tenant_a: SeedTenant) -> None:
    series_id = await ensure(tenant_a, series_spec(tenant_a))
    change = "UPDATE core.number_series SET start_value = 9 WHERE id = %s"
    with db.admin() as conn:
        conn.execute(change, (series_id,))
    assert (await take(tenant_a)).value == 9
    for column, value in (("start_value", "3"), ("reset_policy", "'never'"), ("doc_type", "'test.other'")):
        with db.admin() as conn, pytest.raises(Exception, match="HK_NUM_SERIES_IN_USE"):
            conn.execute(f"UPDATE core.number_series SET {column} = {value} WHERE id = %s", (series_id,))
    with db.admin() as conn:  # نام و الگو ساختار نیستند
        conn.execute("UPDATE core.number_series SET name = 'تازه', pattern = 'N-{seq}' WHERE id = %s", (series_id,))
    assert (await take(tenant_a)).formatted == "N-10"


@pytest.mark.inv("INV-NUM-01", "INV-NUM-04")
@pytest.mark.parametrize("first", ["change", "number"])
@pytest.mark.parametrize(
    ("change", "period", "start"), [("start_value = 50", "jy:1405", 50), ("reset_policy = 'never'", "all", 1)]
)
async def test_the_structure_and_the_first_number_exclude_each_other(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, first: str, change: str, period: str, start: int
) -> None:
    """بی قفل، هر دو سنجش رد می‌شد و سری با کسری جعلی {۱..۴۹} می‌ماند."""
    series_id = await ensure(tenant_a, series_spec(tenant_a))
    ready = asyncio.Event()

    async def changing() -> None:
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            if first == "number":
                await ready.wait()
            await uow.session.execute(text(f"UPDATE core.number_series SET {change} WHERE id = :id"), {"id": series_id})
            ready.set()
            if first == "change":
                await asyncio.sleep(0.3)

    async def numbering() -> AllocatedNumber:
        if first == "change":
            await ready.wait()
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            number = await allocate(uow, tenant_a)
            ready.set()
            if first == "number":
                await asyncio.sleep(0.3)
            return number

    changed, number = await asyncio.gather(changing(), numbering(), return_exceptions=True)
    if first == "number":
        assert isinstance(changed, ProblemError)
        assert changed.code is ErrorCode.NUMBERING_SERIES_IN_USE
        assert isinstance(number, AllocatedNumber)
        assert number.value == 1
        assert counters(db, series_id) == {"jy:1405": 2}
        return
    # سند سری را پیش از تغییر خوانده بود: «دوباره بفرست» می‌گیرد، نه خطای برنامه و نه شماره‌ای که با شمارنده نمی‌خواند
    assert changed is None
    assert isinstance(number, ProblemError)
    assert (number.code, CATALOG[number.code].status) == (ErrorCode.CONCURRENCY_CONFLICT, 409)
    assert CATALOG[number.code].retryable
    assert (await take(tenant_a)).value == start
    assert counters(db, series_id) == {period: start + 1}
    assert rows(db, "SELECT * FROM core.number_gaps(%s, %s)", series_id, period) == []


@pytest.mark.inv("INV-NUM-01")
async def test_only_the_first_number_of_a_period_waits_for_an_edit_of_the_series(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    await ensure(tenant_a, series_spec(tenant_a))
    held = text("SELECT count(*) FROM pg_locks WHERE pid = pg_backend_pid() AND classid = 1314213203")
    found = []
    for day in (DAY, DAY, date(2027, 4, 1), DAY):
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            await allocate(uow, tenant_a, day)
            found.append(await uow.session.scalar(held))
    assert found == [1, 0, 1, 0]


@pytest.mark.inv("INV-NUM-03")
async def test_no_number_exists_in_a_period_that_issued_none(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    """سندی که شماره‌اش بعدتر داده می‌شود نباید در دورهٔ بی‌شمارنده جا باز کند؛ پیش از این خطای ۵۰۰ کلید خارجی بود."""

    async def void(series_id: UUID, period: str) -> None:
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            await NUMBERS.void_range(uow, series_id=series_id, period_key=period, first=1, last=2, reason="گم شده است")

    yearly = await ensure(tenant_a, device_spec(tenant_a, add_device(db, tenant_a)))
    fiscal_device = add_device(db, tenant_a, "صندوق دوم")
    fiscal = device_spec(tenant_a, fiscal_device, "K2", reset_policy=ResetPolicy.FISCAL_YEAR, pattern="{device}-{seq}")
    fiscal_id = await ensure(tenant_a, fiscal)
    for series_id, period in ((yearly, "jy:1404"), (yearly, "jy:9999"), (fiscal_id, f"fy:{uuid4()}")):
        assert await refused(void(series_id, period)) is ErrorCode.NUMBERING_OUT_OF_RANGE
    assert issued(db, yearly) == issued(db, fiscal_id) == []


# ---------------------------------------------------------------- الگویی که شمارهٔ تکراری می‌سازد


@pytest.mark.inv("INV-NUM-02")
async def test_a_new_pattern_never_repeats_an_issued_number(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant
) -> None:
    """`A-1{seq}` تا «A-13» رفته است؛ با `A-{seq}` شمارهٔ ۱۱ دوباره «A-11» می‌شد و همهٔ سندهای بعد می‌ماندند."""
    series = await created(api, tenant_a, pattern="A-1{seq}")
    path = f"{SERIES}/{series['id']}"
    assert [(await take(tenant_a)).formatted for _ in range(3)] == ["A-11", "A-12", "A-13"]
    for change, pointer in (({"pattern": "A-{seq}"}, "/pattern"), ({"pattern": "A-{seq:2}", "name": "نو"}, "/pattern")):
        response = await api.patch(path, json=change, headers=replacing(1))
        assert (response.status_code, response.json()["errors"][0]) == (
            409,
            {"pointer": pointer, "code": "core.numbering.pattern_repeats"}
            | {"detail": response.json()["errors"][0]["detail"]},
        )
        assert response.json()["params"]["formatted"] in {"A-11", "A-12", "A-13"}
    # آنچه تکرار نمی‌سازد آزاد است، و شماره‌های بعد واقعاً صادر می‌شوند
    for version, pattern, number in ((1, "A-2{seq}", "A-24"), (2, "B-{seq}", "B-5"), (3, "A-0{seq:3}", "A-0006")):
        response = await api.patch(path, json={"pattern": pattern}, headers=replacing(version))
        assert response.status_code == 200, response.text
        assert (await take(tenant_a)).formatted == number


@pytest.mark.inv("INV-NUM-02")
async def test_a_pattern_is_compared_period_by_period(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant, years: JalaliFiscalYears
) -> None:
    series = await created(api, tenant_a, pattern="{prefix}{jy2}{seq}", prefix="")
    path = f"{SERIES}/{series['id']}"
    past = date(2026, 3, 20)  # آخرین روز ۱۴۰۴
    assert [(await take(tenant_a, d)).formatted for d in (past, DAY, DAY)] == ["041", "051", "052"]
    # «051» در دورهٔ ۱۴۰۵ صادر شده و عدد ۵۱ هنوز در راه است
    clash = await api.patch(path, json={"pattern": "0{seq}"}, headers=replacing(1))
    assert code_of(clash) == (409, "core.numbering.pattern_repeats")
    by_prefix = await api.patch(path, json={"prefix": "0"}, headers=replacing(1))
    assert by_prefix.status_code == 200, by_prefix.text  # «0051» با هیچ شماره‌ای یکی نیست
    # الگویی که دیگر با شماره‌های صادرشده جور نیست، بی بن‌بست تا پایان دوره پیش می‌رود
    free = await api.patch(path, json={"pattern": "{jy}/{seq}"}, headers=replacing(2))
    assert free.status_code == 200, free.text
    assert (await take(tenant_a)).formatted == "1405/3"


# ---------------------------------------------------------------- HTTP


@pytest.fixture
async def edge(app_settings: Settings) -> AsyncIterator[EdgeUnderTest]:
    async with serving(app_settings) as served:
        yield served


@pytest.fixture
async def api(edge: EdgeUnderTest, tenant_a: SeedTenant, allow_permissions: Allow) -> httpx.AsyncClient:
    allow_permissions(MANAGER | {"core.audit.read"})
    return await edge.client(tenant_a.owner)


def body(tenant: SeedTenant, **values: Any) -> dict[str, Any]:
    base = {
        "company_id": str(tenant.company_id),
        "code": "invoice",
        "name": "فاکتور فروش",
        "doc_type": INVOICE,
        "pattern": "{prefix}{jy}-{seq:4}",
        "prefix": "F",
        "reset_policy": "jalali_year",
    }
    return base | values


def key(name: str) -> dict[str, str]:
    return {"Idempotency-Key": f"numbering-test-{name}"}


def code_of(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["code"]


async def created(api: httpx.AsyncClient, tenant: SeedTenant, **values: Any) -> dict[str, Any]:
    response = await api.post(SERIES, json=body(tenant, **values))
    assert response.status_code == 201, response.text
    series: dict[str, Any] = response.json()
    return series


async def test_a_series_is_created_read_listed_and_changed(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant
) -> None:
    response = await api.post(SERIES, json=body(tenant_a, name="فاكتور  فروش"), headers=key("create"))
    assert response.status_code == 201, response.text
    series = response.json()
    assert series["name"] == "فاکتور فروش"  # ي و ك عربی و فاصلهٔ اضافه یکدست می‌شود
    assert response.headers["Location"] == f"{SERIES}/{series['id']}"
    replay = await api.post(SERIES, json=body(tenant_a, name="فاكتور  فروش"), headers=key("create"))
    assert (replay.status_code, replay.json()["id"], replay.headers["Idempotent-Replayed"]) == (
        201,
        series["id"],
        "true",
    )
    assert (await api.get(f"{SERIES}/{series['id']}")).json() == series
    listed = (await api.get(SERIES, params={"doc_type": INVOICE, "is_active": "true"})).json()["data"]
    assert [s["id"] for s in listed] == [series["id"]]

    preview = f"{SERIES}/{series['id']}/preview"
    assert (await api.get(preview, params={"date": "2026-11-22"})).json() == {
        "period_key": "jy:1405",
        "value": 1,
        "formatted": "F1405-0001",
    }
    for wrong in ("0", "86400", "1405-09-01T00:00:00", "۲۰۲۶-۱۱-۲۲"):  # نه ۱۹۷۰
        assert (await api.get(preview, params={"date": wrong})).status_code == 422, wrong
    change = {"pattern": "{prefix}-{seq}", "prefix": "FA", "start_value": 40}
    assert code_of(await api.patch(f"{SERIES}/{series['id']}", json=change)) == (
        428,
        "core.concurrency.precondition_required",
    )
    changed = await api.patch(f"{SERIES}/{series['id']}", json=change, headers=replacing(series["row_version"]))
    assert changed.status_code == 200, changed.text
    assert (changed.json()["pattern"], changed.json()["row_version"]) == ("{prefix}-{seq}", series["row_version"] + 1)
    assert (await take(tenant_a)).formatted == "FA-40"
    assert (await api.get(preview, params={"date": "2026-11-22"})).json()["formatted"] == "FA-41"
    [_, audited] = rows(
        db, "SELECT details FROM core.audit_log WHERE resource_id = %s ORDER BY seq", UUID(series["id"])
    )
    assert '"start_value":[1,40]' in audited["details"]


async def test_changes_that_would_break_a_series_are_refused(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant
) -> None:
    series = await created(api, tenant_a)
    path, version = f"{SERIES}/{series['id']}", series["row_version"]
    current = replacing(version)
    stale = await api.patch(path, json={"name": "نو"}, headers=replacing(99))
    assert code_of(stale) == (412, "core.concurrency.stale")
    assert (await api.patch(path, json={"name": "نو", "row_version": version}, headers=current)).status_code == 422
    bad = await api.patch(path, json={"pattern": "{month}-{seq}"}, headers=current)
    assert (bad.status_code, bad.json()["errors"][0]["pointer"]) == (422, "/pattern")
    assert bad.json()["errors"][0]["code"] == "core.numbering.pattern_invalid"
    same = await api.patch(path, json={"name": series["name"]}, headers=current)
    assert (same.status_code, same.json()["row_version"]) == (200, version)  # بی تغییر، بی نسخهٔ تازه
    await take(tenant_a)
    for change in ({"start_value": 2}, {"reset_policy": "never"}):
        response = await api.patch(path, json=change, headers=current)
        assert code_of(response) == (409, "core.numbering.series_in_use")
    assert code_of(await api.post(SERIES, json=body(tenant_a))) == (409, "core.numbering.series_taken")
    assert (await api.patch(path, json={"is_active": False}, headers=current)).status_code == 200
    assert await refused(take(tenant_a)) is ErrorCode.NUMBERING_SERIES_NOT_FOUND
    inactive = take(tenant_a, series_id=UUID(series["id"]))
    assert await refused(inactive) is ErrorCode.NUMBERING_SERIES_INACTIVE


async def test_a_new_default_replaces_the_old_one_at_once(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant
) -> None:
    old = await created(api, tenant_a)
    new = await created(api, tenant_a, code="new", pattern="N-{seq}")
    assert (await api.get(f"{SERIES}/{old['id']}")).json()["is_default"] is False
    assert (await take(tenant_a)).formatted == "N-1"
    current = (await api.get(f"{SERIES}/{old['id']}")).json()
    back = await api.patch(
        f"{SERIES}/{old['id']}", json={"is_default": True}, headers=replacing(current["row_version"])
    )
    assert back.status_code == 200, back.text
    assert (await take(tenant_a)).formatted.startswith("F1405-")
    assert (await api.get(f"{SERIES}/{new['id']}")).json()["is_default"] is False
    # دو مدیر هم‌زمان: یکی می‌ماند، هیچ‌وقت دو پیش‌فرض یا هیچ
    found = await asyncio.gather(
        *(api.post(SERIES, json=body(tenant_a, code=f"race{n}", pattern=f"R{n}x-{{seq}}")) for n in range(4))
    )
    assert {r.status_code for r in found} <= {201, 409}
    sql = "SELECT count(*) AS n FROM core.number_series WHERE tenant_id = %s AND doc_type = %s AND is_default"
    assert rows(db, sql, tenant_a.id, INVOICE) == [{"n": 1}]


@pytest.mark.parametrize(
    ("values", "pointer"),
    [
        ({"scope": "branch"}, "/branch_id"),
        ({"scope": "device", "allocation": "device"}, "/device_id"),
        ({"allocation": "device"}, "/allocation"),
        ({"pattern": "{seq}{seq}"}, "/pattern"),
        ({"pattern": "{branch}-{seq}"}, "/pattern"),
        *(({"prefix": f"F{bad}"}, "/prefix") for bad in HIDDEN),
        *(({"name": f"فاک{bad}تور"}, "/name") for bad in ("\n", "\x01", "\x1b", "\x9f", "\ue000")),
        *(({"pattern": f"F{bad}{{seq}}"}, "/pattern") for bad in HIDDEN if bad not in {"{", " "}),
        ({"start_value": 0}, "/start_value"),
        ({"code": "کد"}, "/code"),
        ({"name": " \u200c "}, "/name"),
        ({"doc_type": "invoice"}, "/doc_type"),
    ],
)
async def test_a_wrong_field_is_named(
    api: httpx.AsyncClient, tenant_a: SeedTenant, values: dict[str, Any], pointer: str
) -> None:
    response = await api.post(SERIES, json=body(tenant_a, **values))
    assert response.status_code == 422, response.text
    assert pointer in [e["pointer"] for e in response.json()["errors"]]


@pytest.mark.parametrize("bad", HIDDEN)
async def test_the_prefix_of_a_series_has_only_visible_text(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant, bad: str
) -> None:
    """پیشوند درون شمارهٔ چاپ‌شده می‌نشیند؛ ساخت، تغییر، سرویس و خود جدول یک قاعده دارند."""
    series = await created(api, tenant_a, prefix="فا-A1/")
    response = await api.patch(f"{SERIES}/{series['id']}", json={"prefix": f"F{bad}"}, headers=replacing(1))
    assert (response.status_code, response.json()["errors"][0]["pointer"]) == (422, "/prefix"), response.text
    with pytest.raises(ProblemError) as caught:
        await ensure(tenant_a, series_spec(tenant_a, code="other", pattern="{prefix}{seq}", prefix=f"F{bad}"))
    assert [e.pointer for e in caught.value.errors or []] == ["/prefix"]
    with db.admin() as conn, pytest.raises(psycopg.errors.CheckViolation, match="prefix"):
        conn.execute("UPDATE core.number_series SET prefix = %s WHERE id = %s", (f"F{bad}", series["id"]))


async def test_a_branch_code_with_hidden_text_prints_only_what_is_seen(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    """کد شعبه متن آزاد است؛ نویسهٔ جهت‌گردان آن نباید در شماره‌ای بنشیند که دیگر عوض نمی‌شود."""
    branch = add_branch(db, tenant_a, code="T\u202e۱\u200b")
    place = {"scope": SeriesScope.BRANCH, "branch_id": branch}
    await ensure(tenant_a, series_spec(tenant_a, pattern="{branch}-{seq}", **place))
    assert (await take(tenant_a, branch_id=branch)).formatted == "T1-1"


async def test_gaps_reservations_and_voids_over_http(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant
) -> None:
    device = add_device(db, tenant_a)
    series = await created(api, tenant_a, allocation="reserved_ranges", pattern="{prefix}-{seq}")
    assert series["pattern"] == "F-{seq}"  # دستگاه الگویی را چاپ می‌کند که دیگر با تغییر پیشوند عوض نمی‌شود
    path = f"{SERIES}/{series['id']}"
    wanted = {"device_id": str(device), "date": "2026-11-22", "size": 5}
    assert code_of(await api.post(f"{path}/reservations", json=wanted)) == (428, "core.idempotency.key_required")
    first = await api.post(f"{path}/reservations", json=wanted, headers=key("reserve"))
    replay = await api.post(f"{path}/reservations", json=wanted, headers=key("reserve"))
    assert first.status_code == replay.status_code == 201, first.text
    assert first.json() == replay.json()  # تکرار، بازهٔ دوم نمی‌سازد
    reservation = first.json()
    assert (reservation["range_start"], reservation["range_end"], reservation["status"]) == (1, 5, "active")
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        await NUMBERS.record_device_number(
            uow, series_id=UUID(series["id"]), period_key="jy:1405", value=2, formatted="F-2", doc_type=INVOICE,
            doc_id=uuid4(), device_id=device, reservation_id=UUID(reservation["id"]),
        )  # fmt: skip
    gaps = (await api.get(f"{path}/gaps", params={"period": "jy:1405"})).json()
    assert (gaps["missing_count"], gaps["next_value"], len(gaps["active_reservations"])) == (0, 6, 1)
    void = {"period_key": "jy:1405", "first": 1, "reason": "گم شده است"}
    response = await api.post(f"{path}/voids", json=void, headers=key("void"))
    assert code_of(response) == (409, "core.numbering.reservation_invalid")

    close = f"{RESERVATIONS}/{reservation['id']}/close"
    assert (await api.post(close, json={"reason": "کم"}, headers=key("short"))).status_code == 422
    closed = await api.post(close, json={"reason": "پایان شیفت"}, headers=key("close"))
    assert (closed.status_code, closed.json()["voided_count"]) == (200, 4), closed.text
    assert (closed.json()["reservation"]["status"], closed.json()["reservation"]["close_reason"]) == (
        "closed",
        "پایان شیفت",
    )
    again = await api.post(close, json={"reason": "پایان شیفت"}, headers=key("close-again"))
    assert code_of(again) == (409, "core.numbering.reservation_invalid")
    assert (await api.post(close, json={"reason": "پایان شیفت"}, headers=key("close"))).json() == closed.json()
    assert (await api.get(f"{path}/gaps", params={"period": "jy:1405"})).json()["gaps"] == []
    [event] = rows(
        db, "SELECT payload, company_id FROM core.outbox_event WHERE tenant_id = %s AND event_type = %s",
        tenant_a.id, "core.number.reservation_closed",
    )  # fmt: skip
    assert (event["payload"]["voided_count"], event["company_id"]) == (4, tenant_a.company_id)
    actions = {
        r["action"]: r["reason"]
        for r in rows(db, "SELECT action, reason FROM core.audit_log WHERE resource_id = %s", UUID(series["id"]))
    }
    assert actions == {
        "core.number_series.create": None,
        "core.number.reserve": None,
        "core.number.reservation_close": "پایان شیفت",
    }
    wrong = await api.get(f"{path}/gaps", params={"period": "jm:1405-01"})
    assert wrong.status_code == 422


async def test_a_device_series_shows_its_gaps_and_takes_a_reasoned_void(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant
) -> None:
    device = add_device(db, tenant_a)
    place = {"scope": "device", "allocation": "device", "device_id": str(device), "device_code": "K1"}
    series = await created(api, tenant_a, pattern="{device}-{jy}-{seq}", **place)
    assert (series["pattern"], series["branch_id"]) == ("K1-{jy}-{seq}", str(tenant_a.branch_id))
    path = f"{SERIES}/{series['id']}"
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        for value in (1, 2, 6):
            await NUMBERS.record_device_number(
                uow, series_id=UUID(series["id"]), period_key="jy:1405", value=value, formatted=f"K1-1405-{value}",
                doc_type=INVOICE, doc_id=uuid4(), device_id=device,
            )  # fmt: skip
    found = (await api.get(f"{path}/gaps", params={"period": "jy:1405"})).json()
    assert (found["gaps"], found["missing_count"], found["more"]) == ([{"first": 3, "last": 5}], 3, False)
    void = {"period_key": "jy:1405", "first": 3, "last": 5, "reason": "حافظهٔ صندوق پاک شد"}
    keyless = await api.post(f"{path}/voids", json=void)
    assert code_of(keyless) == (428, "core.idempotency.key_required")
    done = await api.post(f"{path}/voids", json=void, headers=key("void-range"))
    assert (done.status_code, done.json()["voided_count"]) == (201, 3), done.text
    replay = await api.post(f"{path}/voids", json=void, headers=key("void-range"))
    assert (replay.status_code, replay.json()) == (201, done.json())
    assert (replay.headers["Idempotent-Replayed"], "Idempotent-Replayed" in done.headers) == ("true", False)
    voids = "SELECT count(*) AS n FROM core.audit_log WHERE resource_id = %s AND action = 'core.number.void'"
    assert rows(db, voids, UUID(series["id"])) == [{"n": 1}]
    reused = await api.post(f"{path}/voids", json=void | {"last": 4}, headers=key("void-range"))
    assert code_of(reused) == (422, "core.idempotency.key_reused")
    assert (await api.get(f"{path}/gaps", params={"period": "jy:1405"})).json()["missing_count"] == 0
    twice = await api.post(f"{path}/voids", json=void, headers=key("void-again"))
    assert code_of(twice) == (409, "core.numbering.already_issued")
    backwards = await api.post(f"{path}/voids", json=void | {"first": 9}, headers=key("void-back"))
    assert (backwards.status_code, backwards.json()["errors"][0]["pointer"]) == (422, "/last")
    fixed = await api.patch(path, json={"pattern": "Z-{seq}"}, headers=replacing(series["row_version"]))
    assert code_of(fixed) == (409, "core.numbering.series_in_use")  # صندوق آفلاین هنوز الگوی قدیم را چاپ می‌کند


async def test_permission_scope_and_tenant_of_every_route(
    edge: EdgeUnderTest, api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant,
    allow_permissions: Allow, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    device = add_device(db, tenant_a)
    series = await created(api, tenant_a, allocation="reserved_ranges", pattern="A-{seq}")
    path, version = f"{SERIES}/{series['id']}", series["row_version"]
    reserve = {"device_id": str(device), "date": "2026-11-22", "size": 5}
    reservation = (await api.post(f"{path}/reservations", json=reserve, headers=key("r"))).json()
    void = {"period_key": "jy:1405", "first": 1, "reason": "گم شده است"}

    async def every(client: httpx.AsyncClient, tag: str) -> list[httpx.Response]:
        return [
            await client.get(path),
            await client.get(f"{path}/preview", params={"date": "2026-11-22"}),
            await client.get(f"{path}/gaps", params={"period": "jy:1405"}),
            await client.patch(path, json={"name": "نام"}, headers=replacing(version)),
            await client.post(f"{path}/reservations", json=reserve, headers=key(f"{tag}-reserve")),
            await client.post(f"{path}/voids", json=void, headers=key(f"{tag}-void")),
            await client.post(
                f"{RESERVATIONS}/{reservation['id']}/close", json={"reason": "پایان"}, headers=key(f"{tag}-close")
            ),
        ]

    foreigner = await edge.client(tenant_b.owner)
    assert {code_of(r) for r in await every(foreigner, "foreign")} == {(404, "core.resource.not_found")}
    assert (await foreigner.get(SERIES)).json()["data"] == []
    into_a = await foreigner.post(SERIES, json=body(tenant_a, code="steal"))
    assert code_of(into_a) == (404, "core.resource.not_found")

    allow_permissions(MANAGER, scopes={"company_id": [uuid4()]})
    outside = await every(await edge.client(tenant_a.owner), "outside")
    assert {code_of(r) for r in outside} == {(404, "core.resource.not_found")}  # نه ۴۰۳ که می‌گوید چنین سری‌ای هست
    assert (await api.get(SERIES)).json()["data"] == []
    assert (await api.post(SERIES, json=body(tenant_a, code="other"))).status_code == 403

    allow_permissions({"core.company.read"})
    nobody = await edge.client(tenant_a.owner)
    denied = [*await every(nobody, "denied"), await nobody.get(SERIES), await nobody.post(SERIES, json=body(tenant_a))]
    assert {code_of(r) for r in denied} == {(403, "core.auth.forbidden")}
    allow_permissions({"core.numbering.read", "core.numbering.manage"})
    clerk = await edge.client(tenant_a.owner)
    assert [r.status_code for r in await every(clerk, "clerk")] == [200, 200, 200, 200, 403, 403, 403]
    # مجوز فرمان به مجوز خواندن وابسته نیست، ولی بی آن هم سری شرکت دیگر دیده نمی‌شود
    only_reserve = "core.numbering.reserve"
    allow_scopes(allow_permissions, monkeypatch, {only_reserve: tenant_a.company_id})
    till = await edge.client(tenant_a.owner)
    reserved = await till.post(f"{path}/reservations", json=reserve, headers=key("till"))
    assert reserved.status_code == 201, reserved.text
    allow_scopes(allow_permissions, monkeypatch, {only_reserve: uuid4()})
    hidden = await till.post(f"{path}/reservations", json=reserve, headers=key("till-outside"))
    assert code_of(hidden) == (404, "core.resource.not_found")
    allow_scopes(allow_permissions, monkeypatch, {only_reserve: uuid4(), "core.numbering.read": tenant_a.company_id})
    seen = await till.post(f"{path}/reservations", json=reserve, headers=key("till-reads"))
    assert code_of(seen) == (403, "core.auth.forbidden")


async def test_the_preview_reserves_nothing(api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant) -> None:
    series = await created(api, tenant_a)
    for _ in range(3):
        shown = (await api.get(f"{SERIES}/{series['id']}/preview", params={"date": "2026-11-22"})).json()
        assert shown["value"] == 1
    assert counters(db, UUID(series["id"])) == {}
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        assert await NUMBERS.preview(uow, UUID(series["id"]), DAY) == "F1405-0001"
        assert (await allocate(uow, tenant_a)).formatted == "F1405-0001"
        assert (await NUMBERS.gaps(uow, UUID(series["id"]), "jy:1405")) == []


async def test_allocation_specs_are_checked_before_the_table(db_router: DbRouter, tenant_a: SeedTenant) -> None:
    with pytest.raises(ProblemError) as caught:
        await ensure(tenant_a, series_spec(tenant_a, pattern="{seq}-{seq}"))
    assert [e.code for e in caught.value.errors or []] == [ErrorCode.NUMBERING_PATTERN_INVALID]
    with pytest.raises(ValueError, match="device code"):
        await ensure(tenant_a, series_spec(tenant_a, allocation=Allocation.RESERVED_RANGES, device_code="ک ۱"))
