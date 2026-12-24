"""درخواست گروهی: همه یا هیچ، یا هر قلم با SAVEPOINT خودش (INV-API-13)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import text
from tests.support.database import Database
from tests.support.http_sample import DEPOSITS, KEY, Sample, effects
from tests.support.tenants import SeedTenant

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError

pytestmark = pytest.mark.db

BULK = f"{DEPOSITS}/bulk"


def create(ref: str, amount: Any = "100", **data: Any) -> dict[str, Any]:
    return {"ref": ref, "op": "create", "data": {"amount": amount} | data}


async def send(api: httpx.AsyncClient, items: list[dict[str, Any]], **body: Any) -> httpx.Response:
    return await api.post(BULK, json={"items": items} | body, headers={"Idempotency-Key": KEY})


def audits(db: Database, tenant: SeedTenant) -> int:
    with db.admin() as conn:
        row = conn.execute(
            "SELECT count(*) FROM core.audit_log WHERE tenant_id = %s AND action = 'core.deposit.create'", [tenant.id]
        ).fetchone()
    assert row is not None
    return int(str(row[0]))


async def test_an_atomic_bulk_applies_everything(api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant) -> None:
    gone = str(uuid4())
    items = [
        create("a"),
        {"ref": "b", "op": "update", "id": gone, "row_version": 2, "data": {"amount": "5"}},
        {"ref": "c", "op": "upsert", "data": {"amount": "7"}},
        {"ref": "d", "op": "delete", "id": gone, "row_version": 3},
    ]
    response = await send(api, items)
    results = response.json()["results"]
    assert response.status_code == 200
    assert [(r["ref"], r["status"], r["problem"]) for r in results] == [
        ("a", 201, None),
        ("b", 200, None),
        ("c", 201, None),
        ("d", 204, None),
    ]
    assert results[3]["id"] == gone
    assert (effects(db, tenant_a), audits(db, tenant_a)) == (3, 3)
    again = await send(api, items)
    assert (again.json(), again.headers["idempotent-replayed"]) == (response.json(), "true")
    assert effects(db, tenant_a) == 3


async def test_one_bad_item_refuses_an_atomic_bulk(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant, sample: Sample
) -> None:
    items = [create(str(i)) for i in range(7)] + [create("7", amount=12.5), create("8", note="x" * 201)]
    response = await send(api, items)
    assert (response.status_code, response.json()["code"]) == (422, "core.validation.failed")
    # عدد اعشاری پیش از هر چیز، در محاسبهٔ hash، رد می‌شود
    assert [e["pointer"] for e in response.json()["errors"]] == ["/items/7/data/amount"]
    items[7] = create("7", amount="12.55555")
    response = await send(api, items)
    assert [e["pointer"] for e in response.json()["errors"]] == ["/items/7/data/amount", "/items/8/data/note"]
    items[7:] = [create("7", note="refuse")]
    response = await send(api, items)
    assert [(e["pointer"], e["code"]) for e in response.json()["errors"]] == [("/items/7", "core.conflict.duplicate")]
    assert (effects(db, tenant_a), audits(db, tenant_a)) == (0, 0)


@pytest.mark.inv("INV-API-13")
async def test_a_failed_item_leaves_no_event_and_no_audit(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant
) -> None:
    items = [create("ok-1"), create("refused", note="refuse"), create("bad", amount="abc"), create("ok-2")]
    response = await send(api, items, atomic=False)
    assert response.status_code == 200
    results = {r["ref"]: r for r in response.json()["results"]}
    assert {ref: r["status"] for ref, r in results.items()} == {"ok-1": 201, "refused": 409, "bad": 422, "ok-2": 201}
    assert results["refused"]["problem"]["code"] == "core.conflict.duplicate"
    assert results["refused"]["id"] is None
    assert [e["pointer"] for e in results["bad"]["problem"]["errors"]] == ["/items/2/data/amount"]
    assert (effects(db, tenant_a), audits(db, tenant_a)) == (2, 2)
    again = await send(api, items, atomic=False)
    assert (again.json(), again.headers["idempotent-replayed"]) == (response.json(), "true")


@pytest.mark.inv("INV-API-13")
async def test_a_system_error_is_not_the_error_of_one_item(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant, sample: Sample
) -> None:
    async def crash_on_third(uow: UnitOfWork) -> None:
        if sample.calls == 3:
            raise RuntimeError("boom")

    sample.before_reply = crash_on_third
    response = await send(api, [create(str(i)) for i in range(4)], atomic=False)
    assert (response.status_code, response.json()["code"]) == (500, "core.internal.unexpected")
    assert (effects(db, tenant_a), audits(db, tenant_a)) == (0, 0)


async def test_a_database_error_of_an_item_rolls_back_to_its_savepoint(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant, sample: Sample
) -> None:
    async def duplicate_on_second(uow: UnitOfWork) -> None:
        if sample.calls == 2:
            await uow.session.execute(text("DO $$ BEGIN RAISE EXCEPTION 'x' USING ERRCODE = '23505'; END $$"))

    sample.before_reply = duplicate_on_second
    response = await send(api, [create(str(i)) for i in range(3)], atomic=False)
    assert [r["status"] for r in response.json()["results"]] == [201, 409, 201]
    assert (effects(db, tenant_a), audits(db, tenant_a)) == (2, 2)


def _raising(message: str, sqlstate: str) -> str:
    return f"DO $$ BEGIN RAISE EXCEPTION '{message}' USING ERRCODE = '{sqlstate}'; END $$"


@pytest.mark.inv("INV-API-14")
@pytest.mark.parametrize("atomic", [True, False])
@pytest.mark.parametrize(
    ("sql", "status", "expected"),
    [
        (_raising("x", "23505"), 409, "core.conflict.duplicate"),
        ("SELECT CAST(power(10::numeric, 30) AS numeric(10, 2))", 422, "core.validation.failed"),
        (_raising("HK_IMMUTABLE: x", "P0001"), 409, "core.record.immutable"),
    ],
    ids=["unique", "overflow", "guard"],
)
async def test_a_database_refusal_names_its_item(
    api: httpx.AsyncClient,
    db: Database,
    tenant_a: SeedTenant,
    sample: Sample,
    atomic: bool,
    sql: str,
    status: int,
    expected: str,
) -> None:
    """کاربر ۵۰۰ ردیف وارد کرده است: «مقدار تکراری» بی شمارهٔ ردیف به هیچ کاری نمی‌آید."""

    async def refuse_second(uow: UnitOfWork) -> None:
        if sample.calls == 2:
            await uow.session.execute(text(sql))

    sample.before_reply = refuse_second
    response = await send(api, [create(str(i)) for i in range(3)], atomic=atomic)
    if atomic:
        assert (response.status_code, response.json()["code"]) == (422, "core.validation.failed")
        assert [(e["pointer"], e["code"]) for e in response.json()["errors"]] == [("/items/1", expected)]
        assert (effects(db, tenant_a), audits(db, tenant_a)) == (0, 0)
    else:
        results = response.json()["results"]
        assert [r["status"] for r in results] == [201, status, 201]
        assert results[1]["problem"]["code"] == expected
        assert (effects(db, tenant_a), audits(db, tenant_a)) == (2, 2)


@pytest.mark.parametrize("atomic", [True, False])
@pytest.mark.parametrize("pointer", ["/amount", "/items/1/price"])
async def test_a_field_error_of_the_service_is_located_in_the_request(
    api: httpx.AsyncClient, sample: Sample, atomic: bool, pointer: str
) -> None:
    """`data` خودش می‌تواند فهرستی به نام `items` داشته باشد؛ نشانی آن با نشانی قلم درخواست اشتباه نمی‌شود."""

    async def refuse_second(uow: UnitOfWork) -> None:
        if sample.calls == 2:
            field = FieldError(pointer=pointer, code=ErrorCode.VALIDATION_RANGE.value)
            raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=[field])

    sample.before_reply = refuse_second
    response = await send(api, [create(str(i)) for i in range(2)], atomic=atomic)
    body = response.json() if atomic else response.json()["results"][1]["problem"]
    assert [(e["pointer"], e["code"]) for e in body["errors"]] == [(f"/items/1/data{pointer}", "core.validation.range")]


@pytest.mark.parametrize("atomic", [True, False])
async def test_a_deadlock_repeats_the_whole_bulk(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant, sample: Sample, atomic: bool
) -> None:
    async def deadlock_once(uow: UnitOfWork) -> None:
        if sample.calls == 2:
            await uow.session.execute(text("DO $$ BEGIN RAISE EXCEPTION 'x' USING ERRCODE = '40P01'; END $$"))

    sample.before_reply = deadlock_once
    response = await send(api, [create(str(i)) for i in range(3)], atomic=atomic)
    assert [r["status"] for r in response.json()["results"]] == [201, 201, 201]
    assert (sample.calls, effects(db, tenant_a)) == (5, 3)


@pytest.mark.parametrize(
    ("items", "pointer"),
    [
        ([], "/items"),
        ([create(str(i)) for i in range(501)], "/items"),
        ([create("same"), create("same")], ""),
        ([{"ref": "a", "op": "delete", "id": str(UUID(int=1))}], "/items/0"),  # حذف بی row_version
        ([{"ref": "a", "op": "create"}], "/items/0"),
        ([{"ref": "a", "op": "merge", "data": {"amount": "1"}}], "/items/0/op"),
    ],
    ids=["empty", "too_many", "same_ref", "no_version", "no_data", "unknown_op"],
)
@pytest.mark.parametrize("atomic", [True, False])
async def test_the_envelope_is_checked_as_a_whole(
    api: httpx.AsyncClient, items: list[dict[str, Any]], pointer: str, atomic: bool
) -> None:
    response = await send(api, items, atomic=atomic)
    assert (response.status_code, response.json()["code"]) == (422, "core.validation.failed")
    assert [e["pointer"] for e in response.json()["errors"]] == [pointer]


async def test_a_bulk_needs_the_permission(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant, allow_permissions: Callable[..., Any]
) -> None:
    allow_permissions(set())
    response = await send(api, [create("a")])
    assert (response.status_code, response.json()["code"]) == (403, "core.auth.forbidden")
    assert effects(db, tenant_a) == 0


async def test_five_hundred_items_fit_in_one_request(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant
) -> None:
    response = await send(api, [create(str(i)) for i in range(500)])
    assert (response.status_code, len(response.json()["results"])) == (200, 500)
    assert effects(db, tenant_a) == 500
