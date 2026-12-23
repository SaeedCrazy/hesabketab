"""اثبات درزهای S01: یک مسیر و یک کار نمونه روی رابط‌های منتشرشدهٔ هسته، با PostgreSQL و نقش‌های واقعی.

`hk_route`، `Uow`، `run_idempotent` (S02) و `JobSpec`، `JobContext`، صف و worker (S03) هنوز ساخته نشده‌اند. بدل‌های بخش
نخست امضای همان‌ها در برنامهٔ فاز ۱ را دارند و فقط با API عمومی هسته نوشته شده‌اند؛ پس برش‌های بعدی می‌دانند که این شکل کار
می‌کند. مسیر و کار نمونه بخش دوم‌اند: همان کدی که برش‌های بعدی می‌نویسند.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from functools import wraps
from typing import Annotated, Any, ClassVar, Literal, cast
from uuid import UUID

import httpx
import pytest
from fastapi import APIRouter, Depends, Header, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import Boolean, Integer, Text, Uuid, column, select, table, text
from tests.support import tenants
from tests.support.clock import FrozenClock
from tests.support.database import Database
from tests.support.tenants import Member, SeedTenant

from hesabketab.app import create_app
from hesabketab.contracts.dto import Dto
from hesabketab.contracts.events import DomainEvent
from hesabketab.kernel.canonical import jcs
from hesabketab.kernel.context import RequestContext, TenantStatus, TxMode, WriteScope
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.fn import DbFn, call_one
from hesabketab.kernel.db.retry import run_with_retry
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork, unit_of_work
from hesabketab.kernel.db.versioned import update_versioned
from hesabketab.kernel.http.authorizer import ScopeRef, current_authorizer
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.money.amount import Amount
from hesabketab.kernel.money.money import CurrencyRef, Money
from hesabketab.kernel.settings import Settings
from hesabketab.kernel.time.clock import Clock, business_date

pytestmark = [pytest.mark.db, pytest.mark.fresh_db]

# ================================================================ بدل‌های S02


class Idem(StrEnum):
    OPTIONAL = "optional"
    REQUIRED = "required"


async def _placeholder(request: Request) -> Any:
    """hk_route پیش از هر تلاش `uow` واقعی را جای این می‌گذارد، چون تکرار تراکنش UnitOfWork تازه می‌خواهد."""
    return request


Uow = Annotated[UnitOfWork, Depends(_placeholder)]


@dataclass(frozen=True, slots=True)
class IdempotentRequest:
    key: str
    route: str
    request_hash: bytes


_CLAIM = text(
    "INSERT INTO core.idempotency_key (tenant_id, principal_id, idem_key, method, route, request_hash, expires_at)"
    " VALUES (core.current_tenant_id(), :principal, :key, 'PATCH', :route, :hash, now() + interval '1 day')"
    " ON CONFLICT (tenant_id, principal_id, idem_key) DO NOTHING RETURNING id"
)
_STORED = text("SELECT request_hash, response_body FROM core.idempotency_key WHERE idem_key = :key")
_COMPLETE = text(
    "UPDATE core.idempotency_key SET response_status = 200, response_body = CAST(:body AS jsonb) WHERE id = :id"
)


async def run_idempotent(
    uow: UnitOfWork, req: IdempotentRequest, handler: Callable[[], Awaitable[Response]]
) -> Response:
    params = {"principal": uow.ctx.principal.id, "key": req.key, "route": req.route, "hash": req.request_hash}
    claimed = await uow.session.scalar(_CLAIM, params)
    if claimed is None:
        stored, body = (await uow.session.execute(_STORED, {"key": req.key})).one()
        if bytes(stored) != req.request_hash:
            raise ProblemError(ErrorCode.IDEMPOTENCY_KEY_REUSED)
        return JSONResponse(body, headers={"Idempotency-Replayed": "true"})
    response = await handler()

    async def complete() -> None:
        await uow.session.execute(_COMPLETE, {"id": claimed, "body": bytes(response.body).decode()})

    uow.on_complete(complete)
    return response


def hk_route(
    *, permission: str, tx: TxMode, idempotency: Idem = Idem.OPTIONAL, retry_safe: bool = True
) -> Callable[[Callable[..., Awaitable[Any]]], Callable[..., Awaitable[Any]]]:
    """زنجیرهٔ واقعی S02 کوتاه‌شده: زمینه از کاربر آزمون، مجوز کلی، idempotency و تکرار برخورد."""

    def decorate(handler: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        @wraps(handler)
        async def endpoint(**arguments: Any) -> Response:
            request = cast("Request", arguments["uow"])
            ctx: RequestContext = request.app.state.test_context()
            key = request.headers.get("idempotency-key")
            if key is None and idempotency is Idem.REQUIRED:
                raise ProblemError(ErrorCode.IDEMPOTENCY_KEY_REQUIRED)
            route = f"{request.method} {request.scope['route'].path}"
            digest = hashlib.sha256(jcs([route, request.path_params, json.loads(await request.body())])).digest()

            async def attempt() -> Response:
                async with unit_of_work(ctx, tx) as uow:
                    await current_authorizer().scope_filter(uow, permission)

                    async def run() -> Response:
                        result: BaseModel = await handler(**(arguments | {"uow": uow}))
                        return JSONResponse(result.model_dump(mode="json"))

                    if key is None:
                        return await run()
                    return await run_idempotent(uow, IdempotentRequest(key, route, digest), run)

            return await run_with_retry(attempt, retry_safe=retry_safe)

        return endpoint

    return decorate


async def if_match(value: Annotated[str | None, Header(alias="If-Match")] = None) -> int | None:
    return int(value.strip('"')) if value else None


IfMatch = Annotated[int | None, Depends(if_match)]

# ================================================================ بدل‌های S03


@dataclass(frozen=True, slots=True)
class JobContext:
    job_id: UUID
    tenant_id: UUID
    attempt: int


@dataclass(frozen=True, slots=True)
class JobSpec[P: BaseModel]:
    kind: str
    queue: str
    payload_model: type[P]
    handler: Callable[[UnitOfWork, P, JobContext], Awaitable[Mapping[str, Any] | None]]
    read_only_tenant: Literal["pause", "read", "write"] = "pause"


_ENQUEUE = text(
    "INSERT INTO core.job (tenant_id, queue, kind, payload, created_by, request_id)"
    " VALUES (core.current_tenant_id(), :queue, :kind, CAST(:payload AS jsonb), :created_by, :request_id) RETURNING id"
)
_CLAIM_JOB = text("SELECT id, tenant_id, payload, attempts, lock_token FROM core.job_claim(ARRAY[:queue], 'test', 1)")
_FINISH_JOB = text(
    "UPDATE core.job SET status = 'succeeded', finished_at = now(), lease_owner = NULL, lease_expires_at = NULL,"
    " lock_token = NULL, result = CAST(:result AS jsonb) WHERE id = :id AND lock_token = :token"
)


async def enqueue[P: BaseModel](uow: UnitOfWork, spec: JobSpec[P], payload: P) -> UUID:
    job_id = await uow.session.scalar(
        _ENQUEUE,
        {
            "queue": spec.queue,
            "kind": spec.kind,
            "payload": payload.model_dump_json(),
            "created_by": uow.ctx.principal.user_id,
            "request_id": uow.ctx.request_id,
        },
    )
    uow.request_wake()
    return cast("UUID", job_id)


async def run_worker_once[P: BaseModel](router: DbRouter, spec: JobSpec[P], tenant: SeedTenant) -> bool:
    """claim با `hk_dispatcher`، اجرا با `hk_app` زیر زمینهٔ مستأجر؛ پایان کار و اثرش یک COMMIT هستند."""
    async with router.dispatcher.begin() as conn:
        claimed = (await conn.execute(_CLAIM_JOB, {"queue": spec.queue})).one_or_none()
    if claimed is None:
        return False
    ctx = RequestContext.system(tenant.ref, request_id=f"job-{claimed.id}")
    scope = WriteScope.job(claimed.id, claimed.lock_token)
    async with unit_of_work(ctx, TxMode.WRITE, write_scope=scope) as uow:
        payload = spec.payload_model.model_validate(claimed.payload)
        result = await spec.handler(uow, payload, JobContext(claimed.id, claimed.tenant_id, claimed.attempts))

        async def complete() -> None:
            done = {"id": claimed.id, "token": claimed.lock_token, "result": json.dumps(result)}
            await uow.session.execute(_FINISH_JOB, done)

        uow.on_complete(complete)
    return True


# ================================================================ کد نمونهٔ یک برش: ماژول، مسیر، سرویس و کار

COMPANY = table(
    "company",
    column("id", Uuid),
    column("legal_name", Text),
    column("is_active", Boolean),
    column("row_version", Integer),
    schema="core",
)
NORMALIZE: DbFn[str] = DbFn("core.fa_normalize_text", {"p": Text()}, str)
RIAL = CurrencyRef("IRR", 0)


class RenameIn(Dto):
    legal_name: str
    credit_limit: Amount


class RenameOut(Dto):
    id: UUID
    legal_name: str
    credit_limit: Amount
    effective_on: date
    row_version: int


class CompanyRenamed(DomainEvent):
    EVENT_TYPE: ClassVar[str] = "core.company.renamed"
    company_id: UUID
    credit_limit: Amount


class NotifyIn(Dto):
    company_id: UUID


class CompanyService:
    """سرویس کاربردی: `uow` آرگومان نخست، زمینه از `uow.ctx`، نه تراکنش باز می‌کند و نه commit."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.conflicts = 0  # آزمون تکرار: این تعداد بار با 40001 می‌شکند

    async def rename(self, uow: UnitOfWork, company_id: UUID, body: RenameIn, version: int | None) -> RenameOut:
        if await uow.session.scalar(select(COMPANY.c.id).where(COMPANY.c.id == company_id)) is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        await current_authorizer().require(uow, "core.company.manage", ScopeRef(company_id=company_id))
        limit = Money.parse(body.credit_limit, RIAL, pointer="/credit_limit")
        name = await call_one(uow, NORMALIZE, p=body.legal_name)
        row = await update_versioned(uow, COMPANY, id=company_id, expected_version=version, values={"legal_name": name})
        uow.record_event(
            CompanyRenamed(company_id=company_id, credit_limit=limit.amount),
            aggregate_type="core.company",
            aggregate_id=company_id,
            company_id=company_id,
        )
        uow.record_audit(
            AuditEntry(
                action="core.company.manage",
                resource_type="core.company",
                resource_id=company_id,
                company_id=company_id,
                details={"changes": {"legal_name": [None, name]}, "credit_limit": limit.amount},
            )
        )
        await enqueue(uow, NOTIFY, NotifyIn(company_id=company_id))
        if self.conflicts > 0:
            self.conflicts -= 1
            await uow.session.execute(text("DO $$ BEGIN RAISE EXCEPTION 'x' USING ERRCODE = '40001'; END $$"))
        return RenameOut(
            id=company_id,
            legal_name=row["legal_name"],
            credit_limit=limit.amount,
            effective_on=business_date(self.clock),
            row_version=row["row_version"],
        )


service = CompanyService(FrozenClock())
router = APIRouter()


@router.patch("/core/companies/{company_id}", operation_id="core_company_update", response_model=RenameOut)
@hk_route(permission="core.company.manage", tx=TxMode.WRITE, idempotency=Idem.REQUIRED)
async def rename_company(
    company_id: UUID,
    body: RenameIn,
    version: IfMatch,
    uow: Uow,
    svc: Annotated[CompanyService, Depends(lambda: service)],
) -> RenameOut:
    return await svc.rename(uow, company_id, body, version)


async def notify_renamed(uow: UnitOfWork, payload: NotifyIn, job: JobContext) -> Mapping[str, Any]:
    name = await uow.session.scalar(select(COMPANY.c.legal_name).where(COMPANY.c.id == payload.company_id))
    uow.record_audit(AuditEntry(action="core.company.notify", resource_id=payload.company_id))
    return {"legal_name": name, "attempt": job.attempt}


NOTIFY: JobSpec[NotifyIn] = JobSpec("core.company.notify", "notify", NotifyIn, notify_renamed)
DIAGNOSE: JobSpec[NotifyIn] = JobSpec("core.diagnostics.probe", "notify", NotifyIn, notify_renamed, "write")

# ================================================================ آزمون‌ها


class Api:
    """کلاینت مسیر نمونه در همان حلقهٔ رویداد آزمون، با کاربر جاری قابل تعویض."""

    def __init__(self, client: httpx.AsyncClient, member: Member) -> None:
        self.client = client
        self.member = member

    async def rename(self, company: UUID, *, key: str = "k" * 16, version: int = 1, **body: Any) -> httpx.Response:
        payload = {"legal_name": "شركت  نمونه", "credit_limit": "1500000"} | body
        headers = {"Idempotency-Key": key, "If-Match": f'"{version}"', "Content-Type": "application/json"}
        content = json.dumps(payload)  # با گریز ASCII، تا جانشین تنها هم فرستادنی باشد
        return await self.client.patch(f"/api/v1/core/companies/{company}", content=content, headers=headers)


@pytest.fixture
async def api(app_settings: Settings, tenant_a: SeedTenant) -> AsyncIterator[Api]:
    app = create_app(app_settings.plane, app_settings.role, settings=app_settings)
    app.include_router(router, prefix="/api/v1")
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        sample = Api(client, tenant_a.owner)
        app.state.test_context = lambda: tenants.ctx_for(sample.member)
        yield sample


@pytest.fixture(autouse=True)
def _permissions(allow_permissions: Callable[..., Any]) -> None:
    allow_permissions({"core.company.manage"})


def rows(db: Database, sql: str) -> list[tuple[Any, ...]]:
    with db.admin() as conn:
        return conn.execute(sql).fetchall()


AUDIT = "SELECT action, outcome, details FROM core.audit_log WHERE action LIKE 'core.company.%' ORDER BY seq"
EVENTS = (
    "SELECT event_type, payload ->> 'credit_limit' FROM core.outbox_event WHERE event_type = 'core.company.renamed'"
)


async def test_a_command_route(api: Api, db: Database, tenant_a: SeedTenant) -> None:
    response = await api.rename(tenant_a.company_id)
    assert response.status_code == 200, response.text
    assert response.json() == {
        "id": str(tenant_a.company_id),
        "legal_name": "شرکت نمونه",
        "credit_limit": "1500000",
        "effective_on": "2026-11-22",
        "row_version": 2,
    }
    (audit,) = rows(db, AUDIT)
    assert (audit[0], audit[1]) == ("core.company.manage", "success")
    assert json.loads(audit[2])["credit_limit"] == "1500000"
    assert rows(db, EVENTS) == [("core.company.renamed", "1500000")]
    assert rows(db, "SELECT count(*) FROM core.job WHERE kind = 'core.company.notify'") == [(1,)]


async def test_a_replay_has_one_effect(api: Api, db: Database, tenant_a: SeedTenant) -> None:
    first, second = await api.rename(tenant_a.company_id), await api.rename(tenant_a.company_id)
    assert second.json() == first.json()
    assert (first.status_code, second.status_code, second.headers["idempotency-replayed"]) == (200, 200, "true")
    assert len(rows(db, AUDIT)) == len(rows(db, EVENTS)) == 1
    reused = await api.rename(tenant_a.company_id, legal_name="دیگر")
    assert (reused.status_code, reused.json()["code"]) == (422, "core.idempotency.key_reused")


async def test_a_conflict_runs_the_whole_handler_again(
    api: Api, db: Database, tenant_a: SeedTenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "conflicts", 2)
    assert (await api.rename(tenant_a.company_id)).status_code == 200
    assert len(rows(db, AUDIT)) == len(rows(db, EVENTS)) == 1
    assert rows(db, "SELECT count(*) FROM core.job WHERE kind = 'core.company.notify'") == [(1,)]


@pytest.mark.parametrize(
    ("arguments", "status", "code", "pointer"),
    [
        ({"version": 7}, 412, "core.concurrency.stale", None),
        ({"credit_limit": "10.5"}, 422, "core.validation.failed", "/credit_limit"),
        ({"credit_limit": 1500000}, 422, "core.validation.failed", "/credit_limit"),
        ({"tenant_id": "x"}, 422, "core.validation.failed", "/tenant_id"),
        ({"legal_name": "a\x00b"}, 422, "core.validation.failed", "/legal_name"),
        ({"legal_name": "a\ud800b"}, 422, "core.validation.failed", "/legal_name"),
    ],
)
async def test_errors_are_problems_and_leave_nothing(
    api: Api, db: Database, tenant_a: SeedTenant, arguments: dict[str, Any], status: int, code: str, pointer: str | None
) -> None:
    response = await api.rename(tenant_a.company_id, **arguments)
    problem = response.json()
    assert (response.status_code, problem["code"]) == (status, code)
    assert response.headers["content-type"] == "application/problem+json"
    assert [e["pointer"] for e in problem.get("errors", [])] == ([pointer] if pointer else [])
    assert rows(db, AUDIT) == rows(db, EVENTS) == []
    assert rows(db, "SELECT count(*) FROM core.idempotency_key") == [(0,)]


async def test_another_tenant_sees_nothing(api: Api, db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant) -> None:
    api.member = tenant_b.owner
    response = await api.rename(tenant_a.company_id)
    assert (response.status_code, response.json()["code"]) == (404, "core.resource.not_found")


async def test_permission_and_scope(api: Api, tenant_a: SeedTenant, allow_permissions: Callable[..., Any]) -> None:
    allow_permissions(set())
    assert (await api.rename(tenant_a.company_id)).status_code == 403
    authorizer = allow_permissions({"core.company.manage"}, scopes={"company_id": {UUID(int=1)}})
    assert (await api.rename(tenant_a.company_id)).status_code == 403
    assert authorizer.checked[-1] == ("core.company.manage", ScopeRef(company_id=tenant_a.company_id))


async def test_a_read_only_tenant_gets_423(api: Api, db: Database, tenant_a: SeedTenant) -> None:
    api.member = Member(tenants.set_status(db, tenant_a, TenantStatus.READ_ONLY), tenant_a.owner.user_id)
    response = await api.rename(tenant_a.company_id)
    assert (response.status_code, response.json()["code"]) == (423, "core.tenant.read_only")


async def test_a_job_runs_with_its_effect(api: Api, db: Database, tenant_a: SeedTenant, db_router: DbRouter) -> None:
    await api.rename(tenant_a.company_id)
    assert await run_worker_once(db_router, NOTIFY, tenant_a)
    assert not await run_worker_once(db_router, NOTIFY, tenant_a)
    job = rows(db, "SELECT status, result FROM core.job WHERE kind = 'core.company.notify'")
    assert job == [("succeeded", {"attempt": 1, "legal_name": "شرکت نمونه"})]
    actor = rows(db, "SELECT actor_kind FROM core.audit_log WHERE action = 'core.company.notify'")
    assert actor == [("system",)]


async def test_an_allowed_job_writes_in_a_read_only_tenant(
    db: Database, tenant_a: SeedTenant, db_router: DbRouter
) -> None:
    async with unit_of_work(tenants.ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        await enqueue(uow, DIAGNOSE, NotifyIn(company_id=tenant_a.company_id))
    read_only = SeedTenant(
        tenants.set_status(db, tenant_a, TenantStatus.READ_ONLY),
        tenant_a.company_id,
        tenant_a.branch_id,
        tenant_a.owner,
    )
    assert await run_worker_once(db_router, DIAGNOSE, read_only)
    assert rows(db, "SELECT status FROM core.job WHERE kind = 'core.diagnostics.probe'") == [("succeeded",)]
    assert len(rows(db, "SELECT 1 FROM core.audit_log WHERE action = 'core.company.notify'")) == 1
