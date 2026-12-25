"""مسیرهای نمونهٔ آزمون لبهٔ HTTP. هر «واریز» یک رویداد در outbox می‌گذارد؛ شمار رویدادها یعنی شمار اثرها."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any, ClassVar
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response, status
from pydantic import Field
from sqlalchemy import Integer, Text, Uuid, column, select, true, values
from tests.support.database import Database
from tests.support.tenants import SeedTenant

from hesabketab.contracts.dto import Dto
from hesabketab.contracts.events import DomainEvent
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork
from hesabketab.kernel.http.bulk import BulkDone, BulkIn, BulkItem, BulkOp, BulkOut, run_bulk
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.http.etag import IfMatch
from hesabketab.kernel.http.listing import FilterSpec, KeysetQuery, ListRequest, SortSpec, choice, ranged, searchable
from hesabketab.kernel.http.page import Page
from hesabketab.kernel.http.route import Idem, RateClass, Uow, hk_route
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.money.amount import Amount

PERMISSION = "core.company.manage"
DEPOSITS = "/api/v1/core/deposits"
KEY = "retry-retry-retry-1"


class DepositMade(DomainEvent):
    EVENT_TYPE: ClassVar[str] = "core.deposit.made"
    amount: Amount


class DepositIn(Dto):
    amount: Amount
    note: Annotated[str, Field(max_length=200)] | None = None
    tags: Annotated[tuple[str, ...], Field(max_length=5)] = ()


class DepositOut(Dto):
    id: UUID
    amount: Amount
    note: str | None
    row_version: int


class SecretOut(Dto):
    id: UUID
    name: str
    secret: str
    otpauth_uri: str
    recovery_codes: tuple[str, ...]
    code: str
    nested: dict[str, Any]


class RowState(StrEnum):
    OPEN = "open"
    CLOSED = "closed"


class RowOut(Dto):
    id: UUID
    rank: int
    state: RowState
    name: str


async def nothing(uow: UnitOfWork) -> None:
    return None


@dataclass
class Sample:
    """حالت مشترک مسیرها با آزمون: `before_reply` پیش از پاسخ درون تراکنش اجرا می‌شود."""

    calls: int = 0
    before_reply: Callable[[UnitOfWork], Awaitable[None]] = nothing
    seen: list[Any] = field(default_factory=list)


ROWS = (
    values(column("id", Uuid), column("rank", Integer), column("state", Text), column("name", Text), name="r")
    .data([(UUID(int=i), i // 4, "open" if i % 3 else "closed", f"نام {i}") for i in range(1, 26)])
    .alias("r")
)
LIST = KeysetQuery(
    SortSpec({"rank": ROWS.c.rank, "name": ROWS.c.name}, id=ROWS.c.id, default="-rank"),
    FilterSpec(
        {
            "state": choice(ROWS.c.state, RowState),
            "rank": ranged(ROWS.c.rank, int, nullable=True),
            "name": searchable(ROWS.c.name),
        },
        search=(ROWS.c.name,),
    ),
)


async def deposit(uow: UnitOfWork, amount: Any) -> UUID:
    deposit_id = uuid7()
    uow.record_event(DepositMade(amount=amount), aggregate_type="core.deposit", aggregate_id=deposit_id)
    uow.record_audit(AuditEntry(action="core.deposit.create", resource_type="core.deposit", resource_id=deposit_id))
    return deposit_id


def sample_router(sample: Sample) -> APIRouter:
    router = APIRouter()

    @router.post("/core/deposits", operation_id="core_deposit_create", status_code=status.HTTP_201_CREATED)
    @hk_route(permission=PERMISSION, tx=TxMode.WRITE, money_moving=True)
    async def create_deposit(body: DepositIn, uow: Uow, response: Response) -> DepositOut:
        sample.calls += 1
        deposit_id = await deposit(uow, body.amount)
        await sample.before_reply(uow)
        response.headers["Location"] = f"{DEPOSITS}/{deposit_id}"
        response.headers["X-Not-Stored"] = "x"
        return DepositOut(id=deposit_id, amount=body.amount, note=body.note, row_version=1)

    @router.patch("/core/deposits/{deposit_id}", operation_id="core_deposit_update")
    @hk_route(permission=PERMISSION, tx=TxMode.WRITE)
    async def change_deposit(deposit_id: UUID, body: DepositIn, version: IfMatch, uow: Uow) -> DepositOut:
        sample.calls += 1
        await deposit(uow, body.amount)
        await sample.before_reply(uow)
        return DepositOut(id=deposit_id, amount=body.amount, note=body.note, row_version=version + 1)

    @router.delete("/core/deposits/{deposit_id}", operation_id="core_deposit_delete", status_code=204)
    @hk_route(permission=PERMISSION, tx=TxMode.WRITE)
    async def delete_deposit(deposit_id: UUID, version: IfMatch, uow: Uow) -> None:
        sample.calls += 1
        await deposit(uow, Decimal(1))

    @router.post("/core/secrets", operation_id="core_secret_rotate", status_code=status.HTTP_201_CREATED)
    @hk_route(
        permission=PERMISSION,
        tx=TxMode.WRITE,
        idempotency=Idem.REQUIRED,
        returns_secret=True,
        replay_fields=("name", "nested"),
    )
    async def rotate_secret(uow: Uow) -> SecretOut:
        sample.calls += 1
        await deposit(uow, Decimal(1))
        nested = {"api_token": "tok-1", "label": "l", "items": [{"password": "p-1", "n": 1}]}
        return SecretOut(
            id=uuid7(),
            name="hook",
            secret="s3cr3t-value",
            otpauth_uri="otpauth://totp/x?secret=ABC",
            recovery_codes=("rc-1", "rc-2"),
            code="c0de",
            nested=nested,
        )

    @router.post("/core/deposits/bulk", operation_id="core_deposit_bulk")
    @hk_route(permission=PERMISSION, tx=TxMode.WRITE, idempotency=Idem.REQUIRED, rate_class=RateClass.BULK)
    async def bulk_deposits(request: Request, body: BulkIn[DepositIn], uow: Uow) -> BulkOut:
        async def apply(item: BulkItem[DepositIn]) -> BulkDone:
            sample.calls += 1
            done = item.id or uuid7()
            if item.op is not BulkOp.DELETE:
                assert item.data is not None
                done = await deposit(uow, item.data.amount)
                if item.data.note == "refuse":
                    raise ProblemError(ErrorCode.CONFLICT_DUPLICATE)
            await sample.before_reply(uow)
            return BulkDone(done, created=item.op is BulkOp.UPSERT)

        return await run_bulk(request, uow, body, apply)

    @router.get("/core/rows", operation_id="core_row_list")
    @hk_route(permission=PERMISSION, tx=TxMode.READ)
    async def list_rows(uow: Uow, req: Annotated[ListRequest, Depends(LIST.request)]) -> Page[RowOut]:
        return await LIST.page(uow, select(ROWS), req, RowOut)

    @router.get("/core/totals", operation_id="core_total_report")
    @hk_route(permission=PERMISSION, tx=TxMode.REPORT)
    async def report(uow: Uow, year: Annotated[int, Query(ge=1300, le=1500)]) -> dict[str, int]:
        return {"year": year}

    @router.get("/core/profile", operation_id="core_profile_get")
    @hk_route(permission=None, tx=TxMode.READ, personal=True)
    async def profile(request: Request) -> dict[str, str | None]:
        context = request.scope["state"]["hk_edge"].context
        sample.seen.append(context)
        return {"ip": context.ip, "tenant": context.tenant.slug if context.tenant else None}

    @router.post("/auth/sample-login", operation_id="auth_sample_login")
    @hk_route(permission=None, tx=TxMode.WRITE, public=True)
    async def login(uow: Uow) -> dict[str, bool]:
        sample.seen.append(uow.ctx)
        return {"ok": bool(await uow.session.scalar(select(true())))}

    return router


def effects(db: Database, tenant: SeedTenant) -> int:
    """شمار واریزهای commitشدهٔ مستأجر."""
    with db.admin() as conn:
        row = conn.execute(
            "SELECT count(*) FROM core.outbox_event WHERE tenant_id = %s AND event_type = 'core.deposit.made'",
            [tenant.id],
        ).fetchone()
    assert row is not None
    return int(str(row[0]))
