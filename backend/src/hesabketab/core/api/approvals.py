"""گردش تأیید (۰۲ §۵.۴؛ INV-APR-01 تا ۰۵، INV-SOD-01 و ۰۲؛ ADR 0016).

ماژول صاحب سند پیش از قطعی‌کردن `requirement` را می‌پرسد، با `request` درخواست می‌سازد و نتیجه را در `ApprovalHandler` خودش
می‌گیرد. درخواست عکس سیاست را با خود دارد: تغییر سیاست درخواست باز را عوض نمی‌کند.
"""

from __future__ import annotations

import hashlib
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Annotated, Any, Final, Protocol, Self, assert_never
from uuid import UUID

import structlog
from pydantic import AwareDatetime, Field, StrictInt, StringConstraints, model_validator
from sqlalchemy import Row, RowMapping, Select, false

from hesabketab.contracts.dto import Dto
from hesabketab.contracts.events import DomainEvent
from hesabketab.contracts.events.core import (
    ApprovalApproved,
    ApprovalCancelled,
    ApprovalExpired,
    ApprovalRejected,
    ApprovalRequested,
)
from hesabketab.core.api.authz import AuthzService, EffectivePermissions, ScopedQuery
from hesabketab.core.api.identity_sessions import actor_id, require_live_actor, require_recent_mfa
from hesabketab.core.domain.approvals import (
    DECIDE,
    ApprovalStatus,
    ApproverKind,
    Decision,
    Step,
    after_decision,
    unfillable_step,
)
from hesabketab.core.domain.authz import Caller
from hesabketab.core.infra.approvals import (
    REQUEST_SCOPE,
    add_decision,
    assert_approved,
    decisions_of,
    find_request,
    insert_request,
    is_overdue,
    latest_request,
    matching_policy,
    overdue_requests,
    request_listing,
    set_request,
    step_approvals,
    waiting_for,
)
from hesabketab.core.infra.authz import load_catalog
from hesabketab.core.infra.authz_roles import member_grants
from hesabketab.kernel.canonical import jcs
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork
from hesabketab.kernel.http.authorizer import ScopeRef, current_authorizer
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError
from hesabketab.kernel.money import Amount
from hesabketab.kernel.ports import Port, declare_port

__all__ = [
    "ApprovalHandler",
    "ApprovalNotice",
    "ApprovalPolicyRef",
    "ApprovalRequestOut",
    "ApprovalRequestSummary",
    "ApprovalService",
    "ApprovalSubject",
    "CancelIn",
    "DecisionIn",
    "approval_handler",
    "content_fingerprint",
]

READ: Final = "core.approval.request.read"
MANAGE: Final = "core.approval.policy.manage"
_VISIBLE = ScopedQuery(READ, REQUEST_SCOPE)
_DECIDABLE = ScopedQuery(DECIDE, REQUEST_SCOPE)
_EXPIRE_BATCH: Final = 500
log = structlog.get_logger(__name__)

SubjectType = Annotated[str, Field(max_length=100, pattern=r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$")]
Text500 = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class ApprovalSubject(Dto):
    """سندی که شاید تأیید بخواهد. ماژول صاحبش آن را در همان تراکنشی می‌سازد که وضعیت سند را عوض می‌کند."""

    subject_type: SubjectType
    subject_id: UUID
    subject_ref: str = Field(min_length=1, max_length=200, description="What the approver reads.")
    company_id: UUID
    fingerprint: str = Field(
        pattern=r"^[0-9a-f]{64}$", description="`content_fingerprint` of everything the approver agrees to."
    )
    amount_base: Amount | None = Field(default=None, description="In the base currency of the company.")
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    created_by: UUID | None = None

    @model_validator(mode="after")
    def _money(self) -> Self:
        if (self.amount_base is None) != (self.currency is None):
            raise ValueError("an amount needs its currency")
        if self.amount_base is not None and self.amount_base < 0:
            raise ValueError("give the amount without its sign")  # وگرنه برگشتی منفی زیر هر کفی می‌رفت
        return self


def content_fingerprint(content: Mapping[str, Any]) -> str:
    """اثرانگشت آنچه تأییدکننده به آن رأی می‌دهد: مبلغ‌ها، طرف حساب، حساب بانکی، تاریخ و ردیف‌ها. ماژول صاحب سند همان
    فیلدها را هنگام درخواست و پیش از قطعی‌کردن می‌دهد؛ فیلدی که در آن نباشد پس از تأیید بی‌خبر عوض می‌شود."""
    return hashlib.sha256(jcs(content)).hexdigest()


class ApprovalPolicyRef(Dto):
    id: UUID
    name: str
    version: int
    step_count: int


class ApprovalStepOut(Dto):
    step_no: int
    approver_kind: ApproverKind
    role_id: UUID | None
    user_id: UUID | None
    permission_code: str | None
    min_approvals: int


class ApprovalDecisionOut(Dto):
    step_no: int
    decided_by: UUID
    decision: Decision
    comment: str | None
    decided_at: AwareDatetime


class ApprovalRequestSummary(Dto):
    id: UUID
    company_id: UUID
    subject_type: str
    subject_id: UUID
    subject_ref: str | None
    amount: Amount | None
    currency: str | None
    requested_by: UUID
    subject_created_by: UUID | None
    status: ApprovalStatus
    current_step: int
    step_count: int
    expires_at: AwareDatetime | None
    created_at: AwareDatetime
    decided_at: AwareDatetime | None

    @classmethod
    def from_row(cls, row: Mapping[Any, Any] | RowMapping | Row[Any]) -> Self:
        return cls(**_shown(row))


class ApprovalRequestOut(ApprovalRequestSummary):
    policy_id: UUID
    policy_version: int
    enforce_sod: bool = Field(description="The requester and the creator of the document may not decide.")
    distinct_approvers: bool = Field(description="One person decides at most once.")
    cancel_reason: str | None
    steps: list[ApprovalStepOut]
    decisions: list[ApprovalDecisionOut]


class DecisionIn(Dto):
    step_no: StrictInt = Field(ge=1, le=10, description="The step you were looking at. Refused when it has passed.")
    decision: Decision
    comment: Text500 | None = Field(default=None, description="Needed for a rejection.")


class CancelIn(Dto):
    reason: Text500


@dataclass(frozen=True, slots=True)
class ApprovalNotice:
    """یک خبر دربارهٔ درخواست و کسانی که باید آن را بخوانند."""

    subject_ref: str
    company_id: UUID
    people: list[UUID]


class ApprovalHandler(Protocol):
    """ماژول صاحب سند برای هر نوع سند یکی دارد و با `provides={"approval_handler": ("...",)}` می‌بندد؛ هر ناحیهٔ ماژول
    چندتایی خودش را می‌نویسد."""

    subject_type: str

    async def on_decided(self, uow: UnitOfWork, request: ApprovalRequestOut) -> None:
        """در همان تراکنشی که درخواست بسته شد: `approved`، `rejected`، `cancelled` یا `expired`. خطایش همه را
        برمی‌گرداند.

        پیش از قطعی‌کردن `ApprovalService.require_approved` را با سند کنونی صدا بزن: شاید سند پس از درخواست عوض شده باشد.
        کنشگر تراکنش آخرین تأییدکننده است (در انقضا: سامانه)؛ درخواست‌دهنده در `request.requested_by` است."""


approval_handler: Port[ApprovalHandler] = declare_port("approval_handler", key="subject_type")


class ApprovalService:
    def __init__(self) -> None:
        self._authz = AuthzService()

    # ------------------------------------------------------------ برای ماژول صاحب سند

    async def requirement(self, uow: UnitOfWork, subject: ApprovalSubject) -> ApprovalPolicyRef | None:
        """سیاستی که این سند را پیش از قطعی‌شدن منتظر تأیید نگه می‌دارد؛ None یعنی تأیید لازم نیست."""
        row = await matching_policy(uow, subject.subject_type, subject.company_id, subject.amount_base)
        if row is None:
            return None
        return ApprovalPolicyRef(
            id=row["id"], name=row["name"], version=row["version"], step_count=len(row["steps"] or ())
        )

    async def request(self, uow: UnitOfWork, subject: ApprovalSubject) -> UUID:
        """درخواست تأیید به نام کنشگر همین تراکنش. اجازهٔ فرستادن سند را ماژول صاحبش سنجیده است."""
        approval_handler.get(subject.subject_type)  # بی گیرنده، سند پس از تأیید برای همیشه می‌ماند
        requester = actor_id(uow)
        policy = await self.requirement(uow, subject)
        if policy is None:
            raise ProblemError(ErrorCode.APPROVAL_POLICY_MISMATCH)
        values = {
            "company_id": subject.company_id,
            "subject_type": subject.subject_type,
            "subject_id": subject.subject_id,
            "subject_ref": subject.subject_ref,
            "subject_fingerprint": subject.fingerprint,
            "amount": subject.amount_base,
            "currency": subject.currency,
            "requested_by": requester,
            "subject_created_by": subject.created_by,
            "policy_id": policy.id,
        }
        row = await insert_request(uow, values)
        if row is None:
            raise ProblemError(ErrorCode.APPROVAL_ALREADY_PENDING)
        await self._refuse_stuck(uow, row, policy)
        self._record(uow, row, "requested", {"policy_id": policy.id, "policy_version": row["policy_version"]})
        self._announce(uow, row, ApprovalRequested(**_ref(row), step_no=1))
        request_id: UUID = row["id"]
        return request_id

    async def require_approved(self, uow: UnitOfWork, subject: ApprovalSubject) -> UUID:
        """شناسهٔ درخواست تأییدشدهٔ سند؛ وگرنه `core.approval.required`. پیش از قطعی‌کردن و در همان تراکنش.

        `subject` سند است، همان‌طور که همین حالا هست. تأیید برای محتوای دیگر، مبلغ دیگر یا شرکت دیگر بس نیست، و فقط
        تازه‌ترین درخواست شمرده می‌شود.
        """
        row = await latest_request(uow, subject.subject_type, subject.subject_id)
        if row is None or any(row[name] != value for name, value in _agreed(subject).items()):
            raise ProblemError(ErrorCode.APPROVAL_REQUIRED)
        request_id: UUID = row["id"]
        await assert_approved(uow, request_id, subject.subject_type, subject.subject_id)
        return request_id

    async def withdraw(self, uow: UnitOfWork, subject_type: str, subject_id: UUID, reason: str) -> UUID | None:
        """سند عوض یا حذف شد: درخواست بازش لغو می‌شود. ماژول صاحب سند صدا می‌زند، پس گیرنده‌اش دوباره خبر نمی‌شود.

        تأییدی که پیش‌تر داده شده دست نمی‌خورد؛ `require_approved` آن را برای محتوای تازه نمی‌پذیرد.
        """
        row = await latest_request(uow, subject_type, subject_id, lock=True)
        if row is None or row["status"] != "pending":
            return None
        return (await self._close(uow, row, "cancelled", {"cancel_reason": reason}, tell_owner=False)).id

    async def approvers(self, uow: UnitOfWork, request_id: UUID) -> list[UUID]:
        """کسانی که همین حالا می‌توانند گام جاری را تأیید کنند."""
        row = await find_request(uow, request_id)
        if row["status"] != "pending" or await is_overdue(uow, row):
            return []
        people = await self._people(uow)
        decided = {d["decided_by"] for d in await decisions_of(uow, request_id) if _counts(row, d["step_no"])}
        return sorted(_eligible(row, _step(row), people) - decided)

    async def notice(self, uow: UnitOfWork, request_id: UUID, *, step_no: int | None = None) -> ApprovalNotice:
        """خبر باز شدن گام `step_no` برای تأییدکنندگان کنونی‌اش، و برای هیچ‌کس اگر آن گام گذشته است؛ بی گام، خبر نتیجه
        برای درخواست‌دهنده."""
        row = await find_request(uow, request_id)
        people = [row["requested_by"]]
        if step_no is not None:
            people = await self.approvers(uow, request_id) if row["current_step"] == step_no else []
        return ApprovalNotice(row["subject_ref"] or row["subject_type"], row["company_id"], people)

    # ------------------------------------------------------------ دیدن

    async def requests(self, uow: UnitOfWork, *, inbox: bool = False) -> Select[Any]:
        """درخواست‌های شرکت‌هایی که کنشگر می‌بیند؛ `inbox` فقط آن‌ها که منتظر تصمیم خود اویند."""
        stmt = await _VISIBLE.apply(uow, request_listing(uow.tenant_id))
        if not inbox:
            return stmt
        person = await self._authz.effective(uow)
        if person.user_id is None or not person.holds(DECIDE):
            return stmt.where(false())
        return await waiting_for(uow, await _DECIDABLE.apply(uow, stmt), person)

    async def get(self, uow: UnitOfWork, request_id: UUID) -> ApprovalRequestOut:
        row = await find_request(uow, request_id)
        if not await current_authorizer().holds(uow, READ, ScopeRef(company_id=row["company_id"])):
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return await self._out(uow, row)

    # ------------------------------------------------------------ تصمیم

    async def decide(self, uow: UnitOfWork, request_id: UUID, body: DecisionIn) -> ApprovalRequestOut:
        """تأیید یا رد گام جاری. تریگر پایگاه داده همهٔ قیدها را یک بار دیگر می‌سنجد (INV-APR-01، ۰۳؛ INV-SOD-01، ۰۲)."""
        if body.decision == "reject" and body.comment is None:
            error = FieldError(pointer="/comment", code=ErrorCode.VALIDATION_MISSING)
            raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=[error])
        if uow.ctx.principal.device_id is not None:
            require_recent_mfa(uow.ctx)  # نشست صندوق با PIN چهاررقمی باز می‌شود؛ برای تأیید پول کم است
        await require_live_actor(uow)
        row = await self._reach(uow, request_id)
        scope = ScopeRef(company_id=row["company_id"])
        await current_authorizer().require(uow, DECIDE, scope)
        by = actor_id(uow)
        if row["status"] != "pending":
            raise ProblemError(ErrorCode.APPROVAL_CLOSED)
        if by in _parties(row):
            details = {"request_id": request_id, "subject_type": row["subject_type"]}
            denied = AuditEntry(
                action="core.sod.violation", outcome="denied", company_id=row["company_id"], details=details
            )
            uow.record_audit(denied)
            raise ProblemError(ErrorCode.SOD_VIOLATION)
        step = _step(row)
        if body.step_no == step.step_no and not step.accepts(await self._authz.effective(uow), row["company_id"]):
            raise ProblemError(ErrorCode.APPROVAL_NOT_ELIGIBLE)
        decision = {"step_no": body.step_no, "decided_by": by, "decision": body.decision, "comment": body.comment}
        await add_decision(uow, request_id, decision)
        self._record(uow, row, "decided", {"step_no": step.step_no, "decision": body.decision, "comment": body.comment})
        approvals = await step_approvals(uow, request_id, step.step_no)
        status, current = after_decision(_steps(row), step.step_no, approvals, body.decision)
        if status != "pending":
            return await self._close(uow, row, status)
        if current != step.step_no:
            row = await set_request(uow, request_id, {"current_step": current})
            self._announce(uow, row, ApprovalRequested(**_ref(row), step_no=current))
        return await self._out(uow, row)

    async def cancel(self, uow: UnitOfWork, request_id: UUID, reason: str) -> ApprovalRequestOut:
        """درخواست‌دهنده، یا مدیر سیاست‌های تأیید: تنها راه درخواستی که دیگر تأییدکننده‌ای ندارد.

        درخواست‌دهنده برای پس گرفتن درخواست خودش مجوزی نمی‌خواهد. ولی کلید API و پشتیبان خود او نیستند: کلید باید اجازهٔ
        دیدن درخواست را داشته باشد، و پشتیبان مثل هر کس دیگری مجوز مدیریت می‌خواهد (INV-AUTHZ-04).
        """
        await require_live_actor(uow)
        row = await find_request(uow, request_id, lock=True)
        scope = ScopeRef(company_id=row["company_id"])
        if row["requested_by"] != actor_id(uow) or uow.ctx.impersonation is not None:
            if not await self._sees(uow, scope):
                raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
            await current_authorizer().require(uow, MANAGE, scope)
        elif uow.ctx.principal.api_key_id is not None:
            await current_authorizer().require(uow, READ, scope)
        if row["status"] != "pending":
            raise ProblemError(ErrorCode.APPROVAL_CLOSED)
        return await self._close(uow, row, "cancelled", {"cancel_reason": reason})

    async def expire_overdue(self, uow: UnitOfWork) -> int:
        """درخواست‌های گذشته از مهلت را می‌بندد؛ کار زمان‌بند هر ده دقیقه صدا می‌زند. بیش از یک دسته به نوبت بعد می‌ماند.

        سندی که ماژولش همین حالا نمی‌تواند آزادش کند، یا ماژولی که خطا دارد، جلوی بقیه را نمی‌گیرد: از آن می‌گذرد و نوبت
        بعد دوباره امتحان می‌کند.
        """
        expired, last = 0, None
        while expired < _EXPIRE_BATCH and (found := await overdue_requests(uow, _EXPIRE_BATCH, after=last)):
            for row in found:
                expired += await self._expire(uow, row)
            last = found[-1]
        return expired

    async def _expire(self, uow: UnitOfWork, row: RowMapping) -> bool:
        try:
            async with uow.savepoint():
                await self._close(uow, row, "expired")
        except ProblemError as exc:
            log.warning("approval_expire_refused", request_id=str(row["id"]), code=exc.code.value)
            return False
        except Exception:  # خطای کد ماژول صاحب سند؛ فقط همین درخواست می‌ماند
            log.exception("approval_expire_failed", request_id=str(row["id"]), subject_type=row["subject_type"])
            return False
        return True

    # ------------------------------------------------------------ درونی

    async def _reach(self, uow: UnitOfWork, request_id: UUID) -> RowMapping:
        """ردیف قفل‌شده. دو تأییدکنندهٔ هم‌زمان پشت سر هم می‌شوند و دومی وضعیت تازه را می‌بیند (INV-APR-04)."""
        row = await find_request(uow, request_id, lock=True)
        if not await self._sees(uow, ScopeRef(company_id=row["company_id"])):
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return row

    @staticmethod
    async def _sees(uow: UnitOfWork, scope: ScopeRef) -> bool:
        authorizer = current_authorizer()
        return any([await authorizer.holds(uow, permission, scope) for permission in (READ, DECIDE, MANAGE)])

    async def _close(
        self,
        uow: UnitOfWork,
        row: RowMapping,
        status: ApprovalStatus,
        values: Mapping[str, Any] | None = None,
        *,
        tell_owner: bool = True,
    ) -> ApprovalRequestOut:
        extra = dict(values or {})
        closed = await set_request(uow, row["id"], {"status": status, **extra})
        self._record(uow, closed, status, extra)
        self._announce(uow, closed, _closing_event(closed, status))
        out = await self._out(uow, closed)
        if tell_owner:
            await approval_handler.get(out.subject_type).on_decided(uow, out)
        return out

    async def _out(self, uow: UnitOfWork, row: RowMapping) -> ApprovalRequestOut:
        return ApprovalRequestOut(
            **_shown(row),
            **{name: row[name] for name in _DETAIL_FIELDS},
            steps=[ApprovalStepOut(**item) for item in row["steps_snapshot"]],
            decisions=[
                ApprovalDecisionOut(**{name: d[name] for name in ApprovalDecisionOut.model_fields})
                for d in await decisions_of(uow, row["id"])
            ],
        )

    async def _people(self, uow: UnitOfWork) -> list[EffectivePermissions]:
        """دسترسی کنونی همهٔ عضوهای فعال. حساب سرویس تأیید نمی‌کند، چون کاتالوگ این مجوز را برایش باز نگذاشته است."""
        catalog = await load_catalog(uow)
        return [
            EffectivePermissions(uow.tenant_id, m.user_id, m.grants, catalog, Caller(service=m.is_service))
            for m in await member_grants(uow, planned=False)
        ]

    async def _refuse_stuck(self, uow: UnitOfWork, row: RowMapping, policy: ApprovalPolicyRef) -> None:
        """سیاستی که عضوهای کنونی نمی‌توانند تا آخر تأییدش کنند همین‌جا گفته می‌شود، نه روزها بعد."""
        people, steps = await self._people(uow), _steps(row)
        eligible = {step.step_no: _eligible(row, step, people) for step in steps}
        stuck = unfillable_step(steps, eligible, distinct=row["distinct_approvers"])
        if stuck is not None:
            raise ProblemError(ErrorCode.APPROVAL_NO_APPROVER, params={"step": stuck, "policy": policy.name})

    @staticmethod
    def _record(uow: UnitOfWork, row: RowMapping, action: str, details: Mapping[str, Any]) -> None:
        subject = {"subject_type": row["subject_type"], "subject_id": row["subject_id"]}
        uow.record_audit(
            AuditEntry(
                action=f"core.approval.{action}",
                resource_type="core.approval_request",
                resource_id=row["id"],
                company_id=row["company_id"],
                details={**subject, **details},
            )
        )

    @staticmethod
    def _announce(uow: UnitOfWork, row: RowMapping, event: DomainEvent) -> None:
        uow.record_event(
            event, aggregate_type="core.approval_request", aggregate_id=row["id"], company_id=row["company_id"]
        )


_DETAIL_FIELDS: Final = ("policy_id", "policy_version", "enforce_sod", "distinct_approvers", "cancel_reason")


def _shown(row: Mapping[Any, Any] | RowMapping | Row[Any]) -> dict[str, Any]:
    names = ApprovalRequestSummary.model_fields.keys() - {"step_count"}
    values: Any = row
    return {name: values[name] for name in names} | {"step_count": len(values["steps_snapshot"])}


def _ref(row: RowMapping) -> dict[str, Any]:
    return {"request_id": row["id"], **{name: row[name] for name in ("subject_type", "subject_id", "company_id")}}


def _closing_event(row: RowMapping, status: ApprovalStatus) -> DomainEvent:
    match status:
        case "approved":
            return ApprovalApproved(**_ref(row))
        case "rejected":
            return ApprovalRejected(**_ref(row))
        case "cancelled":
            return ApprovalCancelled(**_ref(row))
        case "expired":
            return ApprovalExpired(**_ref(row))
        case "pending":
            raise ValueError("a pending request is not closed")
        case _:
            assert_never(status)


def _steps(row: RowMapping) -> list[Step]:
    return [Step.of(item) for item in row["steps_snapshot"]]


def _step(row: RowMapping) -> Step:
    """گام جاری."""
    current: int = row["current_step"]
    return _steps(row)[current - 1]


def _agreed(subject: ApprovalSubject) -> dict[str, Any]:
    """آنچه تأییدکننده پذیرفته است، با نام ستون‌های درخواست."""
    return {
        "company_id": subject.company_id,
        "subject_fingerprint": subject.fingerprint,
        "amount": subject.amount_base,
        "currency": subject.currency,
    }


def _parties(row: RowMapping) -> set[UUID]:
    """کسانی که دربارهٔ این درخواست حق تصمیم ندارند: درخواست‌دهنده، سازندهٔ سند، و اگر یکی از این دو حساب سرویس است،
    سازندگان کلیدهایش: با همان کلید خودشان می‌توانستند بفرستند."""
    if not row["enforce_sod"]:
        return set()
    return {row["requested_by"], row["subject_created_by"], *row["key_makers"]} - {None}


def _counts(row: RowMapping, step_no: int) -> bool:
    """آیا تصمیم پیشین کسی در این گام، راه تصمیم دوباره‌اش را بسته است؟"""
    return bool(row["distinct_approvers"]) or step_no == row["current_step"]


def _eligible(row: RowMapping, step: Step, people: Collection[EffectivePermissions]) -> set[UUID]:
    accepted = {p.user_id for p in people if p.user_id is not None and step.accepts(p, row["company_id"])}
    return accepted - _parties(row)
