"""جایگزین مستأجر برای یک کلید قواعد (۰۷ §۵-۳؛ INV-RUL-12)؛ ADR 0015 §۲.

کلیدی که قانون کف یا سقفش را بسته، و هر پیمان دسته‌جمعی، تأییدکنندهٔ دوم می‌خواهد: ثبت‌کننده پیشنهاد (`pending`) می‌گذارد
و عضو دیگری با همان مجوز آن را تأیید می‌کند. تا پیش از تأیید هیچ محاسبه‌ای آن را نمی‌بیند، و هنگام تأیید همهٔ بررسی‌ها با
بستهٔ قواعد همان لحظه دوباره انجام می‌شود. ثبت، تأیید و لغو کار بحرانی‌اند و در ممیزی می‌مانند.

فایل مبنا با فعال شدن جایگزین قفل می‌شود، نه با پیشنهاد: پیشنهادی که هیچ محاسبه‌ای ندیده فایل را برای همیشه نگه نمی‌دارد
و با پس گرفتنش فایل آزاد می‌شود. تأییدکننده اگر فایل برداشته شده باشد نمی‌تواند تأیید کند.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, StringConstraints, model_validator
from sqlalchemy import Select, func

from hesabketab.contracts.dto import Dto, IsoDate
from hesabketab.core.api import (
    AttachmentService,
    DocumentOwner,
    OwnerRef,
    critical_actor,
    register_attachment_owner,
)
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork
from hesabketab.kernel.http.authorizer import ScopeRef
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError
from hesabketab.rules.domain.evaluation import RuleData
from hesabketab.rules.domain.values import binary_numbers, fields_problem, oversized, value_valid
from hesabketab.rules.infra.base import RulesRepository, load_definitions

__all__ = ["BasisKind", "OverrideIn", "OverrideOut", "OverrideService", "OverrideStatus", "RevokeIn", "ScopeLevel"]

READ, MANAGE = "rules.package.read", "rules.override.manage"
MIN_REASON = 10
OWNER_TYPE = "rules.param_override"

type BasisKind = Literal["company_policy", "collective_agreement", "tax_ruling", "court_ruling", "advisor_opinion"]
type OverrideStatus = Literal["pending", "active", "revoked"]
type ScopeLevel = Literal["tenant", "company", "workshop"]


class OverrideIn(Dto):
    company_id: UUID | None = Field(default=None, description="Empty: the whole business.")
    workshop_id: UUID | None = Field(default=None, description="Needs company_id.")
    key: Annotated[str, StringConstraints(min_length=3, max_length=200)]
    qualifier: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.:-]{0,120}$")] = ""
    effective_from: IsoDate
    effective_to: IsoDate | None = Field(default=None, description="First day it no longer applies.")
    value: Annotated[dict[str, Any], Field(max_length=20)] = Field(
        description='{"amount": "1200000", "unit": "IRR"}, {"rows": […]} or {"v": …}: the type its definition names.'
    )
    basis_kind: BasisKind
    basis_ref: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=200)]
    attachment_id: UUID | None = None

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.effective_to is not None and self.effective_to <= self.effective_from:
            raise ValueError("effective_to must follow effective_from")
        if self.workshop_id is not None and self.company_id is None:
            raise ValueError("a workshop belongs to a company")
        return self

    @property
    def level(self) -> ScopeLevel:
        if self.workshop_id is not None:
            return "workshop"
        return "company" if self.company_id is not None else "tenant"


class RevokeIn(Dto):
    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]


class OverrideOut(Dto):
    id: UUID
    scope_level: ScopeLevel
    company_id: UUID | None
    workshop_id: UUID | None
    key: str
    qualifier: str
    effective_from: IsoDate
    effective_to: IsoDate | None
    value: dict[str, Any]
    basis_kind: BasisKind
    basis_ref: str
    attachment_id: UUID | None
    status: OverrideStatus = Field(description="pending: waits for a second member to approve it.")
    created_by: UUID
    created_at: AwareDatetime
    approved_by: UUID | None
    revoked_by: UUID | None
    revoked_at: AwareDatetime | None
    revoke_reason: str | None

    @classmethod
    def from_row(cls, row: Mapping[Any, Any]) -> Self:
        values = {name: row[name] for name in cls.model_fields if name != "workshop_id"}
        return cls(**values, workshop_id=row["workshop_ref"])


async def _scope(uow: UnitOfWork, override_id: UUID) -> ScopeRef | None:
    row = await RulesRepository().override(uow, override_id)
    return None if row is None else ScopeRef(company_id=row["company_id"])


register_attachment_owner(OWNER_TYPE, DocumentOwner(read=READ, edit=MANAGE, scope=_scope))


class OverrideService:
    def __init__(self) -> None:
        self._rules = RulesRepository()
        self._attachments = AttachmentService()

    def list_overrides(self, uow: UnitOfWork) -> Select[Any]:
        return self._rules.overrides(uow.tenant_id)

    async def create(self, uow: UnitOfWork, body: OverrideIn) -> OverrideOut:
        author = await critical_actor(uow, MANAGE, ScopeRef(company_id=body.company_id))
        second = await self._needs_second(uow, body)
        if body.attachment_id is not None:
            await self._attachments.require_linkable(uow, body.attachment_id)
        row = await self._rules.insert_override(
            uow,
            {
                "scope_level": body.level, "company_id": body.company_id, "workshop_ref": body.workshop_id,
                "key": body.key, "qualifier": body.qualifier, "effective_from": body.effective_from,
                "effective_to": body.effective_to, "value": body.value, "basis_kind": body.basis_kind,
                "basis_ref": body.basis_ref, "attachment_id": body.attachment_id, "created_by": author,
                "status": "pending" if second else "active", "approved_by": None if second else author,
            },
        )  # fmt: skip
        if body.attachment_id is not None:
            document = OwnerRef(OWNER_TYPE, row["id"])
            await self._attachments.link(uow, body.attachment_id, document, "basis")
            if not second:
                await self._attachments.lock_links(uow, document)
        return self._done(uow, row, "rules.override.proposed" if second else "rules.override.created")

    async def approve(self, uow: UnitOfWork, override_id: UUID) -> OverrideOut:
        row, approver = await self._locked(uow, override_id)
        if row["status"] != "pending":
            raise ProblemError(ErrorCode.RULES_OVERRIDE_NOT_ALLOWED, params={"reason": f"status_{row['status']}"})
        if row["created_by"] == approver:
            raise ProblemError(ErrorCode.RULES_OVERRIDE_SECOND_APPROVER_REQUIRED)
        if row["attachment_id"] is not None:
            await self._keep_basis(uow, override_id, row["attachment_id"])
        row = await self._rules.set_override(uow, override_id, {"status": "active", "approved_by": approver})
        return self._done(uow, row, "rules.override.approved")

    async def revoke(self, uow: UnitOfWork, override_id: UUID, reason: str) -> OverrideOut:
        """لغو جایگزین فعال، یا پس گرفتن پیشنهادی که هنوز تأیید نشده است."""
        row, by = await self._locked(uow, override_id)
        if len(reason.strip()) < MIN_REASON:
            raise ProblemError(ErrorCode.RULES_REQUEST_REASON_REQUIRED)
        if row["status"] == "revoked":
            raise ProblemError(ErrorCode.RULES_OVERRIDE_NOT_ALLOWED, params={"reason": "status_revoked"})
        if row["status"] == "pending":
            await self._attachments.release_links(uow, OwnerRef(OWNER_TYPE, override_id))
        values = {"status": "revoked", "revoked_by": by, "revoked_at": func.now(), "revoke_reason": reason.strip()}
        return self._done(uow, await self._rules.set_override(uow, override_id, values), "rules.override.revoked")

    async def _keep_basis(self, uow: UnitOfWork, override_id: UUID, attachment_id: UUID) -> None:
        """قفل پیوندها؛ اگر خود فایل مبنا میان پیشنهاد و تأیید برداشته یا آلوده شناخته شده باشد تأیید رد می‌شود."""
        document = OwnerRef(OWNER_TYPE, override_id)
        await self._attachments.lock_links(uow, document)
        kept = (await self._attachments.of_owners(uow, [document]))[document]
        if not any(basis.id == attachment_id and basis.status != "infected" for basis in kept):
            raise ProblemError(ErrorCode.RULES_OVERRIDE_NOT_ALLOWED, params={"reason": "basis_missing"})

    async def _locked(self, uow: UnitOfWork, override_id: UUID) -> tuple[Mapping[Any, Any], UUID]:
        """ردیف قفل‌شده و کنشگر؛ مجوز پس از قفل سنجیده می‌شود."""
        row = await self._rules.override(uow, override_id, lock=True)
        if row is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return row, await critical_actor(uow, MANAGE, ScopeRef(company_id=row["company_id"]))

    async def _needs_second(self, uow: UnitOfWork, body: OverrideIn) -> bool:
        data = RuleData()
        await load_definitions(uow.session, data, [body.key])
        definition = data.defs.get(body.key)
        if definition is None:
            raise ProblemError(ErrorCode.RULES_PARAMETER_UNKNOWN, params={"key": body.key})
        if body.level not in definition.override_levels:
            raise ProblemError(ErrorCode.RULES_OVERRIDE_NOT_ALLOWED, params={"reason": "level"})
        shaped = value_valid(definition.value_type, definition.enum_values, body.value)
        qualified = (definition.qualifier_kind != "none") == (body.qualifier != "")
        incomplete = shaped and fields_problem(definition.value_fields, body.value) is not None
        if not shaped or incomplete or any(binary_numbers(body.value)):
            raise _invalid("/value")
        if not qualified:
            raise _invalid("/qualifier")
        if (part := oversized(definition.value_type, body.value)) is not None:
            raise _invalid(f"/value{part}")
        return definition.bounded or body.basis_kind == "collective_agreement"

    def _done(self, uow: UnitOfWork, row: Mapping[Any, Any], action: str) -> OverrideOut:
        out = OverrideOut.from_row(row)
        uow.record_audit(
            AuditEntry(
                action=action, resource_type="rules.param_override", resource_id=out.id, company_id=out.company_id,
                reason=out.revoke_reason,
                details={
                    "key": out.key, "qualifier": out.qualifier, "value": out.value, "basis_kind": out.basis_kind,
                    "basis_ref": out.basis_ref, "effective_from": out.effective_from, "effective_to": out.effective_to,
                    "scope_level": out.scope_level, "workshop_id": out.workshop_id, "created_by": out.created_by,
                },
            )
        )  # fmt: skip
        return out


def _invalid(pointer: str) -> ProblemError:
    return ProblemError(
        ErrorCode.VALIDATION_FAILED, errors=[FieldError(pointer=pointer, code=ErrorCode.RULES_VALUE_INVALID)]
    )
