"""دسترسی به دادهٔ پایهٔ دفتر کل: مجوز در دامنهٔ شرکت، و بسته بودن دست دستیار.

سرویس‌های این ناحیه را ماژول‌های دیگر و قلاب‌های راه‌اندازی هم صدا می‌زنند، گاهی بی کاربر؛ پس خودشان مجوز نمی‌سنجند. هر
مسیر HTTP پیش از صدا زدن سرویس از `permit` می‌گذرد.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any, Final
from uuid import UUID

from hesabketab.core.api import critical_actor
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork
from hesabketab.kernel.http.authorizer import ScopeRef, current_authorizer
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError
from hesabketab.kernel.time.clock import Clock, SystemClock, business_date
from hesabketab.ledger.infra.company import CompanyLock, base_currency_of, lock_company

__all__ = ["forbid_assistant_actor"]  # بقیه فقط برای مسیرهای HTTP همین ماژول است

ACCOUNT_READ: Final = "ledger.account.read"
ACCOUNT_MANAGE: Final = "ledger.account.manage"
COA_SETUP: Final = "ledger.coa.setup"
DIMENSION_READ: Final = "ledger.dimension.read"
DIMENSION_MANAGE: Final = "ledger.dimension.manage"
FISCAL_READ: Final = "ledger.fiscal.read"
FISCAL_MANAGE: Final = "ledger.fiscal.manage"
PERIOD_CLOSE: Final = "ledger.period.close"
PERIOD_REOPEN: Final = "ledger.period.reopen"
PERIOD_LOCK: Final = "ledger.period.lock"
PERIOD_UNLOCK: Final = "ledger.period.unlock"
FX_MANAGE: Final = "ledger.fx.manage"
MAPPING_READ: Final = "ledger.mapping.read"
MAPPING_MANAGE: Final = "ledger.mapping.manage"
FINALIZE: Final = "ledger.journal.finalize"
YEAR_CLOSE: Final = "ledger.year.close"
YEAR_REOPEN: Final = "ledger.year.reopen"
YEAR_LOCK: Final = "ledger.year.lock"
FX_REVALUE: Final = "ledger.fx.revalue"
OPENING_IMPORT: Final = "ledger.opening.import"
RECURRING_MANAGE: Final = "ledger.recurring.manage"

# مجوزی که رد شدنش می‌تواند بگوید «چنین شرکتی هست»: کسی که خواندن را هم ندارد ۴۰۴ می‌گیرد، نه ۴۰۳
_READ_OF: Final = {
    ACCOUNT_MANAGE: ACCOUNT_READ,
    COA_SETUP: ACCOUNT_READ,
    DIMENSION_MANAGE: DIMENSION_READ,
    FISCAL_MANAGE: FISCAL_READ,
    PERIOD_CLOSE: FISCAL_READ,
    PERIOD_REOPEN: FISCAL_READ,
    PERIOD_LOCK: FISCAL_READ,
    PERIOD_UNLOCK: FISCAL_READ,
    MAPPING_MANAGE: MAPPING_READ,
    FINALIZE: FISCAL_READ,
    YEAR_CLOSE: FISCAL_READ,
    YEAR_REOPEN: FISCAL_READ,
    YEAR_LOCK: FISCAL_READ,
    FX_REVALUE: FISCAL_READ,
    OPENING_IMPORT: FISCAL_READ,
    RECURRING_MANAGE: FISCAL_READ,
}
# همان‌ها که در `core.permission` بحرانی‌اند (`tests/integration/ledger/test_accounts_roles.py` برابری را می‌سنجد)
CRITICAL: Final = frozenset(
    {
        COA_SETUP,
        FISCAL_MANAGE,
        PERIOD_REOPEN,
        PERIOD_LOCK,
        PERIOD_UNLOCK,
        MAPPING_MANAGE,
        FINALIZE,
        YEAR_CLOSE,
        YEAR_REOPEN,
        YEAR_LOCK,
        OPENING_IMPORT,
    }
)

_clock: Clock = SystemClock()


def today() -> date:
    """تاریخ کاری تهران؛ از نیمه‌شب تهران روز تازه است، هرچند UTC هنوز دیروز باشد."""
    return business_date(_clock)


def forbid_assistant_actor(uow: UnitOfWork) -> None:
    """دستیار هوشمند دادهٔ پایهٔ دفتر را عوض نمی‌کند، حتی با تأیید کاربر (۰۳ §۵-۱۸). لایهٔ دوم، تریگر همان جدول‌هاست."""
    if uow.ctx.actor_via != "direct":
        raise ProblemError(ErrorCode.ASSISTANT_PRINCIPAL_WRITE_FORBIDDEN)


def audited(
    uow: UnitOfWork,
    action: str,
    resource_id: UUID | None,
    company_id: UUID | None,
    *,
    changes: Mapping[str, Sequence[Any]] | None = None,
    reason: str | None = None,
    **details: Any,
) -> None:
    """ردیف ممیزی یک تغییر دادهٔ پایه. نوع منبع دو بخش اول نام کار است: `ledger.account.updated` ← `ledger.account`."""
    if changes is not None:
        details["changes"] = {name: list(pair) for name, pair in changes.items()}
    resource_type = action.rpartition(".")[0]
    uow.record_audit(
        AuditEntry(
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            company_id=company_id,
            reason=reason,
            details=details,
        )
    )


def changed_values(before: Mapping[Any, Any], values: Mapping[str, Any]) -> dict[str, Any]:
    """آنچه واقعاً عوض می‌شود؛ PATCH با همان مقدارهای پیشین نه نسخه می‌سازد و نه ممیزی و رویداد."""
    return {name: value for name, value in values.items() if value != before[name]}


def same_version(row: Mapping[Any, Any], row_version: int) -> None:
    """`If-Match` کهنه همیشه ۴۱۲ است، حتی وقتی درخواست چیزی را عوض نمی‌کند."""
    if row["row_version"] != row_version:
        raise ProblemError(ErrorCode.CONCURRENCY_STALE)


def refused(pointer: str, code: ErrorCode) -> ProblemError:
    """خطای یک فیلد بدنه یا query."""
    return ProblemError(ErrorCode.VALIDATION_FAILED, errors=[FieldError(pointer=pointer, code=code)])


async def permit(uow: UnitOfWork, permission: str, company_id: UUID | None, *locks: CompanyLock) -> None:
    """کنشگر این مجوز را در این شرکت دارد؛ وگرنه ۴۰۳، و اگر شرکت را اصلاً نمی‌بیند ۴۰۴.

    `company_id=None` یعنی چیزی که مال همهٔ شرکت‌هاست (نوع بُعد، نوع نرخ): مجوز محدود به یک شرکت برای آن بس نیست.
    قفل‌ها پیش از خواندن دوبارهٔ مجوز بحرانی گرفته می‌شوند: کسی که پشت قفل مانده و در این میان نقشش گرفته شده رد می‌شود.
    """
    scope = ScopeRef(company_id=company_id)
    if company_id is not None and await base_currency_of(uow, company_id) is None:
        raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
    try:
        await current_authorizer().require(uow, permission, scope)
    except ProblemError as exc:
        if exc.code is not ErrorCode.AUTH_FORBIDDEN:
            raise
        read = _READ_OF.get(permission, permission)
        if company_id is not None and not await current_authorizer().holds(uow, read, scope):
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND) from None
        raise
    if company_id is not None:
        await lock_company(uow, company_id, *locks)
    if permission in CRITICAL:
        await critical_actor(uow, permission, scope)
