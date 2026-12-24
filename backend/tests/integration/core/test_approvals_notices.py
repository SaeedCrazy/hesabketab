"""خبر تأیید از راه رلهٔ محصول: هر گام فقط به تأییدکنندگان خودش و یک بار، و رد به درخواست‌دهنده (۰۲ §۵.۴؛ ADR 0016 §۷)."""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from tests.support.approvals import (
    APPROVALS,
    APPROVER,
    SUBJECT,
    approver_role,
    decide,
    holder,
    make_policy,
    overdue,
    owned_documents,
    step,
    subject,
    submit,
)
from tests.support.authz import new_role
from tests.support.database import Database
from tests.support.identity import person
from tests.support.runtime import rows
from tests.support.tenants import SeedTenant, ctx_for

from hesabketab.app import modules_for
from hesabketab.contracts.events import EventEnvelope
from hesabketab.core.infra.jobs import TenantReader
from hesabketab.core.jobs.approvals import tell_people
from hesabketab.kernel.context import RequestContext, TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.events import DeliveryStore, Relay, SubscriberRegistry
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.modules import Plane, Role
from hesabketab.kernel.time.clock import SystemClock
from hesabketab.registry import resolve_ref

pytestmark = [pytest.mark.db, pytest.mark.usefixtures("db_router", "real_authorizer")]
NEEDED, REJECTED = "core.approval_needed", "core.approval_rejected"


@pytest.fixture(autouse=True)
def documents() -> Iterator[None]:
    with owned_documents():
        yield


def told(db: Database, request_id: UUID) -> list[tuple[str, UUID]]:
    found = rows(
        db, "SELECT template_code, recipient_user_id FROM core.notification WHERE resource_id = %s", request_id
    )
    return sorted((row["template_code"], row["recipient_user_id"]) for row in found)


@pytest.mark.fresh_db
async def test_each_step_tells_exactly_its_approvers_once_and_a_rejection_tells_the_requester(
    db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, db_router: DbRouter
) -> None:
    modules = modules_for(Plane.DATA, Role.WORKER)
    relay = Relay(
        DeliveryStore(db_router.dispatcher, worker="relay-1"),
        SubscriberRegistry.from_modules(modules, resolve_ref),
        TenantReader(),
        cell_id=db_router.cell_id,
    )

    async def relayed() -> None:
        while await relay.run_once():
            pass

    role = approver_role(db, tenant_a)
    first, second, boss = holder(db, tenant_a, role), holder(db, tenant_a, role), holder(db, tenant_a, role)
    holder(db, tenant_b, approver_role(db, tenant_b))
    holder(db, tenant_a, new_role(db, tenant_a, APPROVER[0]))  # می‌بیند و تأییدکننده نیست
    await make_policy(tenant_a, step(role, 2), step(boss))
    clerk = holder(db, tenant_a, role)  # نقش را دارد، ولی خودش درخواست می‌دهد
    request_id = await submit(clerk.member, subject(tenant_a, subject_ref="پرداخت ۱۴۰۵-۰۰۱۲"))
    await relayed()
    opened = [(NEEDED, who) for who in sorted([first.user_id, second.user_id, boss.user_id])]
    assert told(db, request_id) == opened
    [body] = {
        r["rendered_body"] for r in rows(db, "SELECT * FROM core.notification WHERE resource_id = %s", request_id)
    }
    assert body == "پرداخت ۱۴۰۵-۰۰۱۲ منتظر تأیید شماست."

    await decide(first.member, request_id)
    await relayed()
    assert told(db, request_id) == opened  # گام هنوز باز است و خبر تازه‌ای نیست
    await decide(second.member, request_id)
    await relayed()
    assert told(db, request_id) == sorted([*opened, (NEEDED, boss.user_id)])
    await decide(boss.member, request_id, "reject", step_no=2)
    await relayed()
    assert told(db, request_id) == sorted([*opened, (NEEDED, boss.user_id), (REJECTED, clerk.user_id)])
    failed = "SELECT subscriber, status FROM core.outbox_delivery WHERE subscriber = 'core.approval.notify'"
    assert {row["status"] for row in rows(db, failed)} == {"done"}


@pytest.mark.parametrize("why", ["passed", "closed", "overdue", "same"])
async def test_a_late_message_does_not_ask_for_what_is_over(db: Database, tenant_a: SeedTenant, why: str) -> None:
    """رله پس از قطعی یا در کسب‌وکار فقط‌خواندنی دیر می‌رسد؛ خبر گامی که گذشته کسی را به صفحهٔ بسته نمی‌فرستد."""
    role = approver_role(db, tenant_a)
    first, last = holder(db, tenant_a, role), holder(db, tenant_a, role)
    await make_policy(tenant_a, step(first), step(last), expires_after_hours=1)
    clerk = person(db, tenant_a)
    request_id = await submit(clerk.member, subject(tenant_a))
    if why == "passed":
        await decide(first.member, request_id)
    elif why == "closed":
        await decide(first.member, request_id, "reject")
    elif why == "overdue":
        overdue(db, request_id)
    event = EventEnvelope(
        id=uuid7(), type="core.approval.requested", version=1, tenant_id=tenant_a.id, company_id=tenant_a.company_id,
        aggregate_type="core.approval_request", aggregate_id=request_id, occurred_at=SystemClock().now(),
        actor_user_id=None, request_id=None,
        payload={"request_id": str(request_id), "subject_type": SUBJECT, "subject_id": str(uuid7()),
                 "company_id": str(tenant_a.company_id), "step_no": 1},
    )  # fmt: skip
    for _ in range(2):  # رسیدن دوبارهٔ همان رویداد
        async with unit_of_work(RequestContext.system(tenant_a.ref, request_id="r"), TxMode.WRITE) as uow:
            await tell_people(uow, event)
    assert told(db, request_id) == ([(NEEDED, first.user_id)] if why == "same" else [])


async def test_nobody_is_asked_after_the_deadline(db: Database, tenant_a: SeedTenant) -> None:
    """تا کار ده‌دقیقه‌ای برسد وضعیت هنوز `pending` است، ولی پایگاه داده دیگر تصمیمی نمی‌پذیرد."""
    role = approver_role(db, tenant_a)
    judge = holder(db, tenant_a, role)
    await make_policy(tenant_a, step(role), expires_after_hours=1)
    request_id = await submit(tenant_a.owner, subject(tenant_a))

    async def asked() -> list[UUID]:
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.READ) as uow:
            return await APPROVALS.approvers(uow, request_id)

    assert await asked() == [judge.user_id]
    overdue(db, request_id)
    assert await asked() == []
