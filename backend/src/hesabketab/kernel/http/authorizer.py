"""درگاه مجوز (برنامهٔ فاز ۱ §۱.۸؛ D-08): `require` برای فرمان و خواندن یک شیء، `scope_filter` برای فهرست و `holds` برای
پرسیدن بی رد کردن.

تا `core` پیاده‌سازی واقعی را با `ModuleSpec.provides["authorizer"]` نبندد، همه‌چیز منع است: هیچ مسیری اتفاقی باز نمی‌ماند.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, Self
from uuid import UUID

from hesabketab.kernel.http.errors import ErrorCode, ProblemError

if TYPE_CHECKING:
    from hesabketab.kernel.db.uow import UnitOfWork

__all__ = ["Authorizer", "DenyAll", "ScopeFilter", "ScopeRef", "configure_authorizer", "current_authorizer"]


@dataclass(frozen=True, slots=True)
class ScopeRef:
    """بُعدهای شیء موردنظر. بُعد خالی یعنی «ندارد»: انتسابی که همان بُعد را محدود کرده است منع می‌شود (fail-closed)."""

    company_id: UUID | None = None
    branch_id: UUID | None = None
    warehouse_id: UUID | None = None
    cash_box_id: UUID | None = None
    pos_terminal_id: UUID | None = None
    cost_center_id: UUID | None = None
    project_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class ScopeFilter:
    """اجتماع انتساب‌هایی که مجوز را دارند. هر انتساب نگاشت «نام فیلد ScopeRef ← مقدارهای مجاز» است؛ بُعد غایب = همه."""

    grants: tuple[Mapping[str, frozenset[UUID]], ...]

    @classmethod
    def unrestricted(cls) -> Self:
        return cls(grants=({},))

    @property
    def is_unrestricted(self) -> bool:
        return any(not grant for grant in self.grants)

    def allows(self, scope: ScopeRef) -> bool:
        return any(all(getattr(scope, dim) in allowed for dim, allowed in grant.items()) for grant in self.grants)


class Authorizer(Protocol):
    async def require(self, uow: UnitOfWork, permission: str, scope: ScopeRef) -> None:
        """بی مجوز در این دامنه ← `ProblemError(AUTH_FORBIDDEN)`. رد مجوز حساس یا بحرانی یک ردیف ممیزی دارد."""

    async def scope_filter(self, uow: UnitOfWork, permission: str) -> ScopeFilter:
        """دامنهٔ مجاز برای فهرست. کاربری که مجوز را هیچ‌جا ندارد هم `AUTH_FORBIDDEN` می‌گیرد (بررسی کلی hk_route)."""

    async def holds(self, uow: UnitOfWork, permission: str, scope: ScopeRef | None = None) -> bool:
        """آیا کنشگر مجوز را در این دامنه دارد؟ (بی `scope`: دست‌کم یک جا). برای کدی که پاسخ «نه» را خودش مدیریت می‌کند:
        نه خطا می‌دهد و نه در ممیزی «ردشده» می‌نویسد."""


class DenyAll:
    async def require(self, uow: UnitOfWork, permission: str, scope: ScopeRef) -> None:
        raise ProblemError(ErrorCode.AUTH_FORBIDDEN)

    async def scope_filter(self, uow: UnitOfWork, permission: str) -> ScopeFilter:
        raise ProblemError(ErrorCode.AUTH_FORBIDDEN)

    async def holds(self, uow: UnitOfWork, permission: str, scope: ScopeRef | None = None) -> bool:
        return False


_authorizer: Authorizer = DenyAll()


def configure_authorizer(authorizer: Authorizer) -> Authorizer:
    """ریشهٔ ترکیب پیاده‌سازی را می‌گذارد؛ مقدار پیشین برمی‌گردد (برای آزمون)."""
    global _authorizer
    previous, _authorizer = _authorizer, authorizer
    return previous


def current_authorizer() -> Authorizer:
    return _authorizer
