"""راه‌اندازی نخستین و آمادگی تنظیمات (۰۲ §۵.۲۱؛ D3-7).

هر ماژول گام‌ها و پیش‌نیازهای خودش را در `ModuleSpec` اعلام می‌کند و این سرویس فقط آن‌ها را می‌پرسد. وضعیت از دادهٔ موجود
خوانده می‌شود و جای جدا ندارد.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from typing import Literal, Protocol
from uuid import UUID

from hesabketab.contracts.dto import Dto
from hesabketab.core.infra.tenancy_companies import has_colleague, has_company_identity, known_company
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.authorizer import ScopeRef, current_authorizer
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.installed import InstalledModules, installed_modules
from hesabketab.kernel.modules import ReadinessCheckSpec

__all__ = [
    "OnboardingOut",
    "OnboardingService",
    "OnboardingState",
    "OnboardingStatus",
    "OnboardingStep",
    "ReadinessCheck",
    "ReadinessService",
    "SetupTask",
    "SetupTasksOut",
]

OnboardingState = Literal["done", "pending", "not_needed"]
_READ = "core.setting.read"


class OnboardingStatus(Protocol):
    """`OnboardingStepSpec.status`: مسیر یک تابع `async` که فقط می‌خواند."""

    async def __call__(self, uow: UnitOfWork) -> OnboardingState: ...


class ReadinessCheck(Protocol):
    """`ReadinessCheckSpec.check`: مسیر یک تابع `async` فقط‌خواندنی. `True` یعنی این شرکت این پیش‌نیاز را دارد."""

    async def __call__(self, uow: UnitOfWork, company_id: UUID) -> bool: ...


class OnboardingStep(Dto):
    code: str
    title_key: str
    state: OnboardingState
    link: str


class OnboardingOut(Dto):
    steps: list[OnboardingStep]
    completed: bool


class SetupTask(Dto):
    """کمبود تنظیمی که عملیاتی را پیش از شروع نگه می‌دارد."""

    code: str
    title_key: str
    link: str


class SetupTasksOut(Dto):
    company_id: UUID
    tasks: list[SetupTask]


class OnboardingService:
    def __init__(self, modules: InstalledModules | None = None) -> None:
        self._modules = modules

    async def steps(self, uow: UnitOfWork) -> OnboardingOut:
        modules = self._modules or installed_modules()
        steps: list[OnboardingStep] = []
        for module in modules:
            for spec in module.onboarding_steps:
                status: OnboardingStatus = modules.resolve(spec.status)
                step = OnboardingStep(code=spec.code, title_key=spec.title_key, state=await status(uow), link=spec.link)
                steps.append(step)
        return OnboardingOut(steps=steps, completed=all(s.state != "pending" for s in steps))


class ReadinessService:
    def __init__(self, modules: InstalledModules | None = None) -> None:
        self._modules = modules

    async def setup_tasks(self, uow: UnitOfWork, company_id: UUID) -> list[SetupTask]:
        """همهٔ وظیفه‌های باز یک شرکت، از همهٔ ماژول‌ها."""
        modules = self._modules or installed_modules()
        return await self._open(uow, company_id, modules, (c for m in modules for c in m.readiness_checks))

    async def visible_tasks(self, uow: UnitOfWork, company_id: UUID) -> SetupTasksOut:
        """همان برای کنشگر: شرکتی که نمی‌بیند نیست."""
        scope = ScopeRef(company_id=company_id)
        if not await known_company(uow, company_id) or not await current_authorizer().holds(uow, _READ, scope):
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return SetupTasksOut(company_id=company_id, tasks=await self.setup_tasks(uow, company_id))

    async def require(self, uow: UnitOfWork, company_id: UUID, checks: Collection[str]) -> None:
        """پیش از باز کردن سند: کمبود هر کدام از `checks` (کد وظیفه) `409 core.setup.required` است، نه خطای ثبت."""
        modules = self._modules or installed_modules()
        known = {c.task_code: c for m in modules for c in m.readiness_checks}
        if unknown := set(checks) - known.keys():
            raise LookupError(f"no module declares the readiness checks {sorted(unknown)}")
        tasks = await self._open(uow, company_id, modules, (known[code] for code in dict.fromkeys(checks)))
        if tasks:
            listed = [task.model_dump() for task in tasks]
            raise ProblemError(ErrorCode.SETUP_REQUIRED, params={"setup_tasks": listed})

    @staticmethod
    async def _open(
        uow: UnitOfWork, company_id: UUID, modules: InstalledModules, checks: Iterable[ReadinessCheckSpec]
    ) -> list[SetupTask]:
        tasks = []
        for spec in checks:
            check: ReadinessCheck = modules.resolve(spec.check)
            if not await check(uow, company_id):
                tasks.append(SetupTask(code=spec.task_code, title_key=spec.title_key, link=spec.link))
        return tasks


async def company_identity(uow: UnitOfWork) -> OnboardingState:
    """گام «هویت شرکت»: هر شرکت زنده نام رسمی، شناسهٔ ملی و کد اقتصادی دارد."""
    return "done" if await has_company_identity(uow) else "pending"


async def people_and_roles(uow: UnitOfWork) -> OnboardingState:
    """گام «کاربران و نقش‌ها»: دست‌کم یک نفر جز مالک دعوت شده است."""
    return "done" if await has_colleague(uow) else "pending"
