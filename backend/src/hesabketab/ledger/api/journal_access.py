"""دسترسی به سند و گزارش ایرادهای آن: مجوز با شرکت و شعبه، و جای هر ایراد در بدنهٔ درخواست.

سندی که حتی یک سطرش در شعبهٔ بیرون از دامنهٔ کاربر است به‌تمامی پنهان است: سند نیمه‌دیده نه تراز است و نه قابل فهم. نوشتن
هم همین‌طور است و شعبهٔ سرسند و تک‌تک سطرها سنجیده می‌شود (INV-LED-38).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Final
from uuid import UUID

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.authorizer import ScopeRef, current_authorizer
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError
from hesabketab.ledger.domain.posting import ProblemItem
from hesabketab.ledger.infra.company import base_currency_of

__all__ = ()  # فقط برای سرویس‌ها و مسیرهای HTTP سند

JOURNAL_READ: Final = "ledger.journal.read"
JOURNAL_CREATE: Final = "ledger.journal.create"
JOURNAL_POST: Final = "ledger.journal.post"
JOURNAL_REVIEW: Final = "ledger.journal.review"
JOURNAL_VOID: Final = "ledger.journal.void"
JOURNAL_REVERSE: Final = "ledger.journal.reverse"
POST_SOFT_CLOSED: Final = "ledger.period.post_soft_closed"


class Problems:
    """ایرادهای یک سند با جای هرکدام. خطای نهایی همان کد مشترک است، یا «داده درست نیست» وقتی ایرادها چندگونه‌اند."""

    _MAX = 100  # سند بیست‌هزارسطری با یک اشتباه تکراری، بیست هزار خطا نمی‌سازد

    def __init__(self) -> None:
        self.items: list[ProblemItem] = []
        self._first: ProblemError | None = None

    def __bool__(self) -> bool:
        return bool(self.items)

    @property
    def full(self) -> bool:
        return len(self.items) >= self._MAX

    def add(self, pointer: str, code: ErrorCode, **params: Any) -> None:
        self.copy(pointer, ProblemError(code, params=params))

    def copy(self, pointer: str, problem: ProblemError) -> None:
        """ایرادی که سرویس دیگری ساخته، با جای آن در این بدنه."""
        if self.full:
            return
        self._first = self._first or problem
        self.items.append(ProblemItem(pointer=pointer, code=problem.code.value, params=problem.params))

    def error(self) -> ProblemError:
        errors = [FieldError(pointer=item.pointer, code=item.code) for item in self.items]
        if self._first is None or any(item.code != self._first.code for item in self.items):
            return ProblemError(ErrorCode.VALIDATION_FAILED, errors=errors)
        self._first.errors = errors
        return self._first

    def raise_if_any(self) -> None:
        if self.items:
            raise self.error()


async def permit_voucher(
    uow: UnitOfWork, permission: str, company_id: UUID, branches: Mapping[UUID | None, str]
) -> None:
    """کنشگر این مجوز را برای سرسند و همهٔ سطرها دارد. `branches`: شعبهٔ مؤثر ← جای نخستین آن در بدنه.

    شعبهٔ مؤثر سطر، شعبهٔ خودش یا شعبهٔ سرسند است؛ `None` یعنی سند شعبه ندارد و مال همهٔ شرکت است، پس کاربر محدود به یک
    شعبه برای آن رد می‌شود. شرکتی که کنشگر اصلاً نمی‌بیند ۴۰۴ است.
    """
    if await base_currency_of(uow, company_id) is None:
        raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
    for branch_id in sorted(branches, key=str):
        try:
            await current_authorizer().require(uow, permission, ScopeRef(company_id=company_id, branch_id=branch_id))
        except ProblemError as exc:
            if exc.code is not ErrorCode.AUTH_FORBIDDEN:
                raise
            if not await sees_company(uow, company_id):
                raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND) from None
            raise ProblemError(
                exc.code, errors=[FieldError(pointer=branches[branch_id], code=ErrorCode.AUTH_FORBIDDEN)]
            ) from None


async def sees_company(uow: UnitOfWork, company_id: UUID) -> bool:
    """آیا کنشگر در این شرکت، دست‌کم در یک شعبه‌اش، سند می‌بیند؟"""
    if not await current_authorizer().holds(uow, JOURNAL_READ):
        return False
    scope = await current_authorizer().scope_filter(uow, JOURNAL_READ)
    return any(company_id in grant.get("company_id", {company_id}) for grant in scope.grants)


async def sees_voucher(uow: UnitOfWork, company_id: UUID, branch_ids: Iterable[UUID | None]) -> bool:
    """آیا کنشگر سندی با این شعبه‌های مؤثر را می‌بیند؟"""
    if not await current_authorizer().holds(uow, JOURNAL_READ):
        return False
    scope = await current_authorizer().scope_filter(uow, JOURNAL_READ)
    return all(scope.allows(ScopeRef(company_id=company_id, branch_id=branch_id)) for branch_id in set(branch_ids))


async def may_post_soft_closed(uow: UnitOfWork, company_id: UUID) -> bool:
    """مجوز ثبت در دورهٔ نیمه‌بسته. دوره مال همهٔ شرکت است، پس این مجوز هم فقط دامنهٔ شرکت دارد."""
    return await current_authorizer().holds(uow, POST_SOFT_CLOSED, ScopeRef(company_id))


async def require_soft_closed(uow: UnitOfWork, company_id: UUID) -> None:
    """خواستهٔ صریح ثبت در دورهٔ نیمه‌بسته، مجوز جدا می‌خواهد. کار پس‌زمینهٔ خود سامانه (برگشت تسعیر) کاربر و مجوز ندارد؛
    آن را کاربری که تسعیر کرده پیش‌تر پذیرفته است."""
    if uow.ctx.principal.kind != "system":
        await current_authorizer().require(uow, POST_SOFT_CLOSED, ScopeRef(company_id))
