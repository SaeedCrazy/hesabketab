"""خبر کارهای پس‌زمینهٔ دفتر کل: برگشت تسعیر و سند تکرارشونده‌ای که انجام نشد یا به کاربر نیاز دارد."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from typing import Any, Final
from uuid import UUID

from hesabketab.core.api import NotificationService, Recipient, ResourceRef
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import CATALOG, ErrorCode, ProblemError, render_detail
from hesabketab.ledger.domain.closing_texts import day_fa

__all__ = ["ClosingNotices", "why"]

CATEGORY: Final = "core.system"  # گیرنده‌اش تنظیم جدا ندارد؛ خبر کاری است که سامانه از طرف خود کاربر انجام می‌دهد
FX_REVERSAL_FAILED: Final = "ledger.fx_reversal_failed"
RECURRING_DRAFT: Final = "ledger.recurring_draft"
RECURRING_FAILED: Final = "ledger.recurring_failed"


def why(problem: ProblemError) -> dict[str, str]:
    """دلیل خوانا به دو زبان؛ متن همان است که صفحه برای همین خطا نشان می‌دهد."""
    if problem.code is ErrorCode.VALIDATION_FAILED and problem.errors:  # چند ایراد جدا: عنوان نخستینِ آن‌ها
        first = CATALOG[ErrorCode(problem.errors[0].code)]
        return {"reason_fa": first.title_fa, "reason_en": first.title_en}
    code = problem.code
    return {f"reason_{lang}": render_detail(code, lang, problem.params) for lang in ("fa", "en")}


class ClosingNotices:
    def __init__(self) -> None:
        self._notices = NotificationService()

    async def reversal_failed(
        self, uow: UnitOfWork, *, company_id: UUID, run_id: UUID, on: date, problem: ProblemError
    ) -> None:
        """یک خبر برای هر تسعیر؛ کار روزانه هر بار که باز نمی‌شود، خبر تازه نمی‌فرستد."""
        await self._notices.notify_owners(
            uow,
            category=CATEGORY,
            template_code=FX_REVERSAL_FAILED,
            params={"date_fa": day_fa(on), "date": on.isoformat(), **why(problem)},
            resource=ResourceRef("ledger.fx_revaluation_run", run_id),
            dedupe_key=f"{FX_REVERSAL_FAILED}:{run_id}",
            company_id=company_id,
        )

    async def recurring(
        self,
        uow: UnitOfWork,
        *,
        company_id: UUID,
        pattern_id: UUID,
        name: str,
        on: date,
        recipients: Iterable[UUID],
        problem: ProblemError | None = None,
    ) -> None:
        """پیش‌نویس یک نوبت آماده است؛ با `problem` یعنی قرار بود خودش ثبت شود و نشد. بی گیرنده به مالکان می‌رسد."""
        code = RECURRING_DRAFT if problem is None else RECURRING_FAILED
        params = {"name": name, "date_fa": day_fa(on), "date": on.isoformat()}
        notice: dict[str, Any] = {
            "category": CATEGORY,
            "template_code": code,
            "params": params if problem is None else params | why(problem),
            "resource": ResourceRef("ledger.recurring_journal", pattern_id),
            "dedupe_key": f"{code}:{pattern_id}:{on}",
            "company_id": company_id,
        }
        people = [Recipient(user_id=user_id) for user_id in recipients]
        if not await self._notices.notify(uow, recipients=people, **notice):
            await self._notices.notify_owners(uow, **notice)  # سازندهٔ الگو شاید دیگر عضو نباشد؛ خبر گم نمی‌شود
