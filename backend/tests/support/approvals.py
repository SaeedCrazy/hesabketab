"""جای ماژول صاحب سند در آزمون گردش تأیید: گیرنده‌ای که نتیجه‌ها را نگه می‌دارد، و ساخت سیاست و درخواست."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from tests.support.authz import assign, new_role
from tests.support.database import Database
from tests.support.identity import Person, person
from tests.support.tenants import Member, SeedTenant, ctx_for

from hesabketab.core.api.approvals import (
    ApprovalRequestOut,
    ApprovalService,
    ApprovalSubject,
    DecisionIn,
    approval_handler,
    content_fingerprint,
)
from hesabketab.core.api.approvals_policies import ApprovalPolicyIn, ApprovalPolicyOut, ApprovalPolicyService
from hesabketab.core.domain.approvals import Decision
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork, unit_of_work
from hesabketab.kernel.http.errors import ErrorCode, ProblemError

SUBJECT = "ledger.journal"
APPROVER = ("core.approval.request.read", "core.approval.request.decide")
APPROVALS = ApprovalService()
POLICIES = ApprovalPolicyService()


@dataclass
class Documents:
    """`ApprovalHandler` آزمون. اثرش یک ردیف ممیزی در همان تراکنش است، پس دیده می‌شود با تصمیم مانده یا برگشته است."""

    subject_type: str = SUBJECT
    closed: list[ApprovalRequestOut] = field(default_factory=list)
    actors: list[UUID | None] = field(default_factory=list)
    refuses: set[UUID] = field(default_factory=set)
    breaks: set[UUID] = field(default_factory=set)  # کد ماژول برای این سندها خطای پیش‌بینی‌نشده می‌دهد

    async def on_decided(self, uow: UnitOfWork, request: ApprovalRequestOut) -> None:
        self.closed.append(request)
        self.actors.append(uow.ctx.principal.user_id)
        uow.record_audit(AuditEntry(action=f"core.test.document_{request.status}", resource_id=request.subject_id))
        if request.subject_id in self.refuses:
            raise ProblemError(ErrorCode.STATE_INVALID_TRANSITION)
        if request.subject_id in self.breaks:
            raise KeyError(request.subject_id)


@contextmanager
def owned_documents(*others: str) -> Iterator[Documents]:
    """گیرندهٔ سندهای آزمون. اگر آزمون برنامه می‌سازد، پس از ساختن آن: `create_app` درگاه‌ها را از نو می‌بندد."""
    documents = Documents()
    approval_handler.clear()
    approval_handler.bind(documents)
    for subject_type in others:
        approval_handler.bind(Documents(subject_type))
    try:
        yield documents
    finally:
        approval_handler.clear()


def step(who: UUID | str | Person, least: int = 1) -> dict[str, Any]:
    """گام با نقش (UUID)، شخص یا مجوز (رشته)."""
    if isinstance(who, Person):
        return {"approver_kind": "user", "user_id": who.user_id, "min_approvals": least}
    kind = {"approver_kind": "role", "role_id": who} if isinstance(who, UUID) else {"permission": who}
    return {"approver_kind": "permission", "min_approvals": least} | kind


def approver_role(db: Database, tenant: SeedTenant, *more: str) -> UUID:
    return new_role(db, tenant, *APPROVER, *more, name="تأییدکننده")


def holder(db: Database, tenant: SeedTenant, role: UUID, **scopes: Any) -> Person:
    """عضوی تازه با این نقش."""
    who = person(db, tenant)
    assign(db, tenant, who.membership_id, role, **scopes)
    return who


def add_company(db: Database, tenant: SeedTenant) -> UUID:
    company_id = uuid4()
    with db.admin() as conn:
        conn.execute(
            "INSERT INTO core.company (id, tenant_id, code, name, legal_name) VALUES (%s, %s, %s, 'شرکت دوم', 'دوم')",
            (company_id, tenant.id, f"c{company_id.hex[:8]}"),
        )
    return company_id


async def make_policy(tenant: SeedTenant, *steps: dict[str, Any], **values: Any) -> ApprovalPolicyOut:
    body = {"subject_type": SUBJECT, "name": "تأیید سند", "steps": list(steps)} | values
    async with unit_of_work(ctx_for(tenant.owner), TxMode.WRITE) as uow:
        return await POLICIES.create(uow, ApprovalPolicyIn.model_validate(body))


def subject(tenant: SeedTenant, amount: str | None = "1000", **values: Any) -> ApprovalSubject:
    money = {} if amount is None else {"amount_base": Decimal(amount), "currency": "IRR"}
    base = {
        "subject_type": SUBJECT,
        "subject_id": uuid4(),
        "company_id": tenant.company_id,
        "subject_ref": "سند ۱۲",
        "fingerprint": content_fingerprint({"payee": "شرکت نمونه", "amount": amount}),
    }
    return ApprovalSubject.model_validate({**base, **money, **values})


async def submit(by: Member, document: ApprovalSubject) -> UUID:
    async with unit_of_work(ctx_for(by), TxMode.WRITE) as uow:
        return await APPROVALS.request(uow, document)


async def decide(
    by: Member, request_id: UUID, decision: Decision = "approve", *, step_no: int = 1, comment: str | None = None
) -> ApprovalRequestOut:
    comment = "درست نیست" if decision == "reject" and comment is None else comment
    async with unit_of_work(ctx_for(by), TxMode.WRITE) as uow:
        return await APPROVALS.decide(uow, request_id, DecisionIn(step_no=step_no, decision=decision, comment=comment))


async def read_request(by: Member, request_id: UUID) -> ApprovalRequestOut:
    async with unit_of_work(ctx_for(by), TxMode.READ) as uow:
        return await APPROVALS.get(uow, request_id)


def overdue(db: Database, request_id: UUID, since: datetime | None = None) -> None:
    with db.admin() as conn:
        conn.execute("SET session_replication_role = replica")
        conn.execute(
            "UPDATE core.approval_request SET created_at = now() - interval '2 hours',"
            " expires_at = coalesce(%s, now() - interval '1 second') WHERE id = %s",
            (since, request_id),
        )
