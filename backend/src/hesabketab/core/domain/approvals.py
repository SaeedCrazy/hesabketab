"""قاعده‌های گردش تأیید که به پایگاه داده نیاز ندارند (۰۲ §۵.۴): چه کسی گام جاری را تأیید می‌کند و گام بعد کدام است."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any, Literal, Self
from uuid import UUID

from hesabketab.core.domain.authz import EffectivePermissions
from hesabketab.kernel.http.authorizer import ScopeRef

__all__ = ["DECIDE", "ApprovalStatus", "ApproverKind", "Decision", "Step", "after_decision", "unfillable_step"]

ApproverKind = Literal["role", "user", "permission"]
ApprovalStatus = Literal["pending", "approved", "rejected", "cancelled", "expired"]
Decision = Literal["approve", "reject"]

DECIDE = "core.approval.request.decide"


@dataclass(frozen=True, slots=True)
class Step:
    """یک گام، همان‌طور که هنگام ساخت درخواست در snapshot ثبت شد."""

    step_no: int
    approver_kind: ApproverKind
    min_approvals: int = 1
    role_id: UUID | None = None
    user_id: UUID | None = None
    permission_code: str | None = None

    @classmethod
    def of(cls, item: Mapping[str, Any]) -> Self:
        return cls(
            step_no=item["step_no"],
            approver_kind=item["approver_kind"],
            min_approvals=item["min_approvals"],
            role_id=UUID(item["role_id"]) if item["role_id"] else None,
            user_id=UUID(item["user_id"]) if item["user_id"] else None,
            permission_code=item["permission_code"],
        )

    def accepts(self, person: EffectivePermissions, company_id: UUID) -> bool:
        """این شخص، در این شرکت، هم اجازهٔ تصمیم دارد و هم تأییدکنندهٔ همین گام است.

        نقش محدود به یک شرکت در شرکت دیگر تأییدکننده نیست؛ پایگاه داده فقط داشتن نقش را می‌سنجد، نه دامنه‌اش را.
        """
        scope = ScopeRef(company_id=company_id)
        if not person.allows(DECIDE, scope):
            return False
        if self.approver_kind == "user":
            return person.user_id is not None and person.user_id == self.user_id
        if self.approver_kind == "role":
            return any(
                g.role_id == self.role_id and company_id in g.scopes.get("company", {company_id}) for g in person.grants
            )
        return self.permission_code is not None and person.allows(self.permission_code, scope)


def after_decision(
    steps: Collection[Step], current: int, approvals: int, decision: Decision
) -> tuple[ApprovalStatus, int]:
    """وضعیت و گام درخواست پس از ثبت یک تصمیم. `approvals` شمار تأییدهای گام جاری با همین تصمیم است."""
    if decision == "reject":
        return "rejected", current
    needed = next(step.min_approvals for step in steps if step.step_no == current)
    if approvals < needed:
        return "pending", current
    return ("approved", current) if current == len(steps) else ("pending", current + 1)


def unfillable_step(steps: Collection[Step], eligible: Mapping[int, Collection[UUID]], *, distinct: bool) -> int | None:
    """نخستین گامی که تأییدکنندهٔ کافی ندارد؛ `eligible` کلیدش شمارهٔ گام است.

    با `distinct` یک نفر فقط یک بار تأیید می‌کند. پس دو گام با یک تأییدکنندهٔ مشترک بن‌بست است، ولی اگر یکی از آن‌ها کس
    دیگری هم دارد نه: افراد با جابه‌جایی در گام‌ها نشانده می‌شوند (تطبیق دوبخشی).
    """
    seated: dict[tuple[UUID, int], tuple[int, int]] = {}

    def seat(slot: tuple[int, int], tried: set[tuple[UUID, int]]) -> bool:
        for person in eligible[slot[0]]:
            chair = (person, 0 if distinct else slot[0])
            if chair in tried:
                continue
            tried.add(chair)
            if chair not in seated or seat(seated[chair], tried):
                seated[chair] = slot
                return True
        return False

    for step in steps:
        if not all(seat((step.step_no, n), set()) for n in range(step.min_approvals)):
            return step.step_no
    return None
