"""`update_versioned` و `DbFn` روی PostgreSQL واقعی با `hk_app` (برنامهٔ فاز ۱ §۱.۴، §۱.۷)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

import pytest
from sqlalchemy import Integer, Text, Uuid, column, table, text
from tests.support.concurrency import failures, race
from tests.support.problems import raises_problem
from tests.support.tenants import SeedTenant

from hesabketab.kernel.context import RequestContext, TxMode
from hesabketab.kernel.db.fn import DbFn, call_one
from hesabketab.kernel.db.uow import UnitOfWork, unit_of_work
from hesabketab.kernel.db.versioned import update_versioned
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.ids import uuid7

pytestmark = [pytest.mark.db, pytest.mark.usefixtures("db_router")]

Ctx = Callable[..., RequestContext]
COMPANY = table(
    "company", column("id", Uuid), column("legal_name", Text), column("row_version", Integer), schema="core"
)
VERSION = text("SELECT row_version FROM core.company WHERE id = :id")

# ---------------------------------------------------------------- update_versioned (R-CONC، برنامه §۱.۷)


async def test_a_new_version_is_returned(uow: UnitOfWork, tenant_a: SeedTenant) -> None:
    before = await uow.session.scalar(VERSION, {"id": tenant_a.company_id})
    row = await update_versioned(
        uow, COMPANY, id=tenant_a.company_id, expected_version=before, values={"legal_name": "نو"}
    )
    assert dict(row) == {"id": tenant_a.company_id, "legal_name": "نو", "row_version": before + 1}
    with raises_problem(ErrorCode.CONCURRENCY_STALE):
        await update_versioned(
            uow, COMPANY, id=tenant_a.company_id, expected_version=before, values={"legal_name": "کهنه"}
        )


async def test_an_invisible_row_is_not_found(uow: UnitOfWork, tenant_b: SeedTenant) -> None:
    """ردیف مستأجر دیگر با ردیف ناموجود فرقی ندارد، حتی با نسخهٔ درست."""
    for company in (tenant_b.company_id, uuid7()):
        with raises_problem(ErrorCode.RESOURCE_NOT_FOUND):
            await update_versioned(uow, COMPANY, id=company, expected_version=1, values={"legal_name": "x"})


async def test_one_of_many_parallel_writers_wins(tenant_a: SeedTenant, ctx_for: Ctx) -> None:
    ctx = ctx_for(tenant_a.owner)
    async with unit_of_work(ctx, TxMode.READ) as uow:
        version = await uow.session.scalar(VERSION, {"id": tenant_a.company_id})

    async def write(index: int) -> int:
        async with unit_of_work(ctx, TxMode.WRITE) as uow:
            values = {"legal_name": f"نام {index}"}
            row = await update_versioned(uow, COMPANY, id=tenant_a.company_id, expected_version=version, values=values)
        return int(row["row_version"])

    results = await race(6, write)
    lost = failures(results)
    assert len(lost) == 5
    assert all(isinstance(e, ProblemError) and e.code is ErrorCode.CONCURRENCY_STALE for e in lost)
    assert [r for r in results if isinstance(r, int)] == [version + 1]


# ---------------------------------------------------------------- DbFn


@dataclass(frozen=True, slots=True)
class NumberRow:
    number_id: UUID
    value: int
    formatted: str


NUMBER_NEXT = DbFn(
    "core.number_next",
    {"p_series_id": Uuid(), "p_period_key": Text(), "p_template": Text(), "p_doc_type": Text(), "p_doc_id": Uuid()},
    NumberRow,
)
NEW_SERIES = text(
    "INSERT INTO core.number_series (tenant_id, company_id, code, name, doc_type, scope, pattern, reset_policy)"
    " VALUES (core.current_tenant_id(), :company, :code, 'آزمون', 'core.probe', 'company', '{seq:4}', 'never')"
    " RETURNING id"
)


@pytest.mark.fresh_db
async def test_numbers_from_parallel_transactions_have_no_gap(tenant_a: SeedTenant, ctx_for: Ctx) -> None:
    ctx = ctx_for(tenant_a.owner)
    async with unit_of_work(ctx, TxMode.WRITE) as uow:
        series = await uow.session.scalar(NEW_SERIES, {"company": tenant_a.company_id, "code": "probe"})

    async def allocate(index: int) -> NumberRow:
        async with unit_of_work(ctx, TxMode.WRITE) as uow:
            row = await call_one(
                uow, NUMBER_NEXT, p_series_id=series, p_period_key="all", p_template="{seq:4}",
                p_doc_type="core.probe", p_doc_id=uuid7(),
            )  # fmt: skip
            if index == 0:
                raise LookupError("rolled back after the number was taken")
        return row

    results = await race(6, allocate)
    assert [type(e) for e in failures(results)] == [LookupError]
    rows = sorted((r for r in results if isinstance(r, NumberRow)), key=lambda r: r.value)
    assert [(r.value, r.formatted) for r in rows] == [(n, f"{n:04d}") for n in range(1, 6)]


async def test_a_function_error_becomes_its_problem(uow: UnitOfWork) -> None:
    arguments = {"p_period_key": "", "p_template": "{seq}", "p_doc_type": "core.probe", "p_doc_id": uuid7()}
    with raises_problem(ErrorCode.NUMBERING_SERIES_NOT_FOUND):
        async with uow.savepoint():
            await call_one(uow, NUMBER_NEXT, p_series_id=uuid7(), **arguments)
    assert await uow.session.scalar(text("SELECT 1")) == 1  # savepoint برگشت و تراکنش سالم است
