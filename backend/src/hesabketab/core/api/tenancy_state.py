"""ساخت مستأجر از فرمان امضاشده و اعمال حالت مطلوب (۰۲ §۵.۲۱؛ INV-TEN-10، ADR 0018).

این دو سرویس تراکنش‌های خودشان را باز می‌کنند، چون هیچ درخواست کاربری پشت آن‌ها نیست: زمان‌بند سلول
(`platform_link`) و `hk tenant` صدایشان می‌زنند. پایگاه داده امضا را نمی‌سنجد، پس `DesiredStateApplier` تنها فراخوان
`core.apply_desired_state` است و سند را خودش باز می‌کند؛ کسی سند بازشده به آن نمی‌دهد.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, Final, Literal

import structlog

from hesabketab.contracts.control import SignedDoc, TenantDesiredState, TenantProvisionCommand
from hesabketab.contracts.control.v1 import SMS_CREDIT, ProvisionAck
from hesabketab.contracts.events.core import TenantDesiredStateApplied, TenantProvisioned
from hesabketab.core.api.notifications import NotificationService
from hesabketab.core.api.tenancy import CompanyHook, CompanyInput, ProvisionInput, TenantProvisionHook
from hesabketab.core.domain.tenancy import ProvisionStatus, StepState
from hesabketab.core.infra.tenancy import (
    ProvisionedTenant,
    ProvisioningRepository,
    ProvisionRow,
    StateRepository,
    StoredState,
)
from hesabketab.core.infra.tenancy_documents import ControlDocuments, keyring_store, parse_signed, signature_bytes
from hesabketab.kernel.context import RequestContext, TenantRef, TenantStatus, TxMode, WriteScope
from hesabketab.kernel.db.retry import is_retryable, run_with_retry
from hesabketab.kernel.db.uow import UnitOfWork, current_db_router, unit_of_work
from hesabketab.kernel.http.errors import CATALOG, ProblemError
from hesabketab.kernel.installed import InstalledModules, installed_modules
from hesabketab.kernel.modules import ModuleSpec
from hesabketab.kernel.security.signing import Keyring, Refusal, UntrustedDocumentError, strict_json
from hesabketab.kernel.settings import Settings
from hesabketab.kernel.time.clock import Clock, SystemClock

__all__ = [
    "ControlDocuments",
    "ControlNotReadyError",
    "DesiredStateApplier",
    "NotYetEffectiveError",
    "ProvisionAck",
    "TenantProvisioningService",
    "parse_signed",
    "trusted_keyring",
]

_STEP_TIMEOUT: Final = timedelta(minutes=5)  # گام ledger هزار حساب از بسته می‌سازد
log = structlog.get_logger("hesabketab.tenancy")


def trusted_keyring(settings: Settings, bundle: bytes | None = None) -> Keyring:
    """keyring همین نصب برای سنجش بستهٔ `.hkx`. `bundle` همان پروندهٔ keyring است که بار نخست همراه بسته می‌آید؛ امضای
    ریشه‌هایش پیش از نصب سنجیده می‌شود."""
    if bundle is not None:
        return ControlDocuments.from_settings(settings).trust(bundle)
    keyring = keyring_store(settings).load()
    if keyring is None:
        raise UntrustedDocumentError(Refusal.UNKNOWN_KEY, "no keyring is installed; give the keyring file once")
    return keyring


class ControlNotReadyError(Exception):
    """سند درست است ولی هنوز وقتش نیست (مستأجر کامل ساخته نشده، زمان اثر نرسیده). فرستنده بعداً دوباره می‌دهد."""


class NotYetEffectiveError(ControlNotReadyError):
    """سند زمان‌دار. تا آن زمان سند پیشین برقرار است، پس فرستنده همان را هم می‌دهد."""


class DesiredStateApplier:
    def __init__(self, documents: ControlDocuments, *, clock: Clock | None = None) -> None:
        self._documents = documents
        self._clock = clock or SystemClock()
        self._rows = StateRepository()
        self._provisioning = ProvisioningRepository()
        self._notifications = NotificationService()

    async def apply(self, doc: SignedDoc) -> Literal["applied", "ignored"]:
        """نسخهٔ کمتر یا همان سند `ignored` است؛ همان نسخه با محتوای دیگر رد می‌شود. وضعیت، حق استفاده‌ها، ممیزی، رویداد و
        آزاد شدن پیامک‌های مانده یک تراکنش‌اند."""
        state = self._documents.open(doc, TenantDesiredState)
        cell = current_db_router().cell_id
        if state.placement.cell_id != cell:
            raise UntrustedDocumentError(Refusal.WRONG_TARGET, f"the state is for cell {state.placement.cell_id}")
        if state.effective_at > self._clock.now():
            raise NotYetEffectiveError(f"the state takes effect at {state.effective_at.isoformat()}")
        # وضعیت واقعی را تراکنش زیر قفل می‌خواند؛ این مقدار فقط نوشتن را ممکن می‌کند و حصار پایگاه داده جای خودش است
        ctx = RequestContext.system(
            TenantRef(state.tenant_id, state.slug, cell, TenantStatus.ACTIVE),
            request_id=f"control:{state.slug}:{state.version}",
        )

        async def attempt() -> tuple[Literal["applied", "ignored"], int]:
            async with unit_of_work(ctx, TxMode.WRITE, write_scope=WriteScope.desired_state()) as uow:
                return await self._apply(uow, state, doc)

        outcome, released = await run_with_retry(attempt, retry_safe=True)
        while released and state.status == "active":  # صف بلند دسته‌دسته، هر دسته با تراکنش خودش
            async with unit_of_work(ctx, TxMode.WRITE) as uow:
                released = await self._notifications.release_held(uow)
        log.info("desired_state", outcome=outcome, tenant_id=str(state.tenant_id), version=state.version)
        return outcome

    async def _apply(
        self, uow: UnitOfWork, state: TenantDesiredState, doc: SignedDoc
    ) -> tuple[Literal["applied", "ignored"], int]:
        tenant = await self._rows.lock_tenant(uow)
        if tenant is None:
            raise ControlNotReadyError("the tenant does not exist in this cell yet")
        if tenant["slug"] != state.slug:
            raise UntrustedDocumentError(Refusal.WRONG_TARGET, "the state names another tenant")
        current = await self._rows.current(uow)
        if current is not None and state.version == current.version and current.doc_sha256.hex() != doc.sha256:
            raise UntrustedDocumentError(Refusal.ROLLBACK, f"version {state.version} is applied with other content")
        if current is not None and state.version <= current.version:
            return "ignored", 0
        if tenant["status"] == TenantStatus.PROVISIONING:
            row = await self._provisioning.read(uow)
            if row is not None and row.status is not ProvisionStatus.COMPLETED:
                raise ControlNotReadyError(f"provisioning is {row.status}")
        if await self._rows.apply(uow, doc.body, signature_bytes(doc), doc.kid) != "applied":
            raise RuntimeError("core.apply_desired_state ignored a newer version")
        released = 0
        if state.status == "active" and state.credit.get(SMS_CREDIT, 0) > _sms_credit(current):
            released = await self._notifications.release_held(uow)
        event = TenantDesiredStateApplied(version=state.version, status=state.status, kid=doc.kid)
        uow.record_event(event, aggregate_type="core.tenant", aggregate_id=state.tenant_id)
        return "applied", released


class TenantProvisioningService:
    """فرمان `tenant.provision`: گام هسته در یک تراکنش، سپس هر ماژول به ترتیب وابستگی در تراکنش خودش.

    گام انجام‌شده در `core.tenant_provisioning.steps` همراه خود گام ذخیره می‌شود؛ پس اجرای دوباره، پس از شکست یا مرگ
    فرایند، از همان‌جا ادامه می‌یابد. دو اجرای هم‌زمان روی همین ردیف پشت سر هم می‌شوند.
    """

    def __init__(self, modules: InstalledModules | None = None, *, clock: Clock | None = None) -> None:
        self._modules = modules
        self._clock = clock or SystemClock()
        self._rows = ProvisioningRepository()

    async def handle(self, cmd: TenantProvisionCommand) -> ProvisionAck:
        """`cmd` را فراخوان با `ControlDocuments.open` باز کرده است. شکست یک ماژول، ردیف را `failed` می‌کند و خطا بالا
        می‌رود؛ تحویل دوبارهٔ همان فرمان از همان گام ادامه می‌دهد."""
        cell = current_db_router().cell_id
        if cmd.cell_id != cell:
            raise UntrustedDocumentError(Refusal.WRONG_TARGET, f"the command is for cell {cmd.cell_id}")
        ctx = RequestContext.system(
            TenantRef(cmd.tenant_id, cmd.slug, cell, TenantStatus.PROVISIONING),
            request_id=f"provision:{cmd.command_id}",
        )
        core = await run_with_retry(lambda: self._create(ctx, cmd), retry_safe=True)
        modules = self._modules or installed_modules()
        steps = [m for m in modules if m.on_tenant_provisioned is not None or m.on_company_created is not None]
        for module in steps:
            await self._step(ctx, cmd, core, modules, module)
        completed = await run_with_retry(lambda: self._complete(ctx, cmd, steps), retry_safe=True)
        return ProvisionAck(
            command_id=cmd.command_id,
            tenant_id=cmd.tenant_id,
            owner_user_id=core.owner_user_id,
            company_id=core.company_id,
            created=completed,
        )

    async def _create(self, ctx: RequestContext, cmd: TenantProvisionCommand) -> ProvisionedTenant:
        async with unit_of_work(ctx, TxMode.WRITE) as uow:
            await self._rows.serialize(uow, cmd.owner_mobile)
            started = await self._rows.read(uow)
            if started is None and self._clock.now() >= cmd.expires_at:
                raise UntrustedDocumentError(Refusal.EXPIRED, "the provisioning command has expired")
            return await self._rows.create(
                uow,
                p_command_id=cmd.command_id,
                p_slug=cmd.slug,
                p_display_name=cmd.display_name,
                p_owner_mobile=cmd.owner_mobile,
                p_owner_name=cmd.owner_name,
                p_company_code=cmd.company_code,
                p_company_name=cmd.company_name,
                p_locale=cmd.locale,
                p_timezone=cmd.timezone,
                p_deployment=cmd.deployment,
            )

    async def _step(
        self,
        ctx: RequestContext,
        cmd: TenantProvisionCommand,
        core: ProvisionedTenant,
        modules: InstalledModules,
        module: ModuleSpec,
    ) -> None:
        async def attempt() -> None:
            async with unit_of_work(ctx, TxMode.WRITE, statement_timeout=_STEP_TIMEOUT) as uow:
                row = await self._locked(uow)
                if row.status is ProvisionStatus.COMPLETED or row.done(module.name):
                    return
                if row.status is not ProvisionStatus.MODULES_RUNNING:
                    await self._rows.advance(uow, ProvisionStatus.MODULES_RUNNING)
                await _run_hooks(uow, cmd, core, modules, module)
                steps = {**row.steps, module.name: StepState.DONE.value}
                await self._rows.advance(uow, ProvisionStatus.MODULES_RUNNING, steps=steps)

        try:
            await run_with_retry(attempt, retry_safe=True)
        except Exception as exc:
            if not _is_transient(exc):
                await self._fail(ctx, module.name, exc)
            raise

    async def _fail(self, ctx: RequestContext, module: str, exc: Exception) -> None:
        """دلیل شکست بی متن خطا (ممکن است دادهٔ مشتری در آن باشد) ثبت می‌شود؛ خود خطا در لاگ فراخوان است."""
        code = exc.code.value if isinstance(exc, ProblemError) else type(exc).__name__
        log.error(
            "provisioning_step_failed", tenant_id=str(ctx.tenant and ctx.tenant.tenant_id), module=module, code=code
        )

        async def attempt() -> None:
            async with unit_of_work(ctx, TxMode.WRITE) as uow:
                row = await self._locked(uow)
                if row.status is ProvisionStatus.COMPLETED or row.done(module):
                    return  # اجرای هم‌زمان دیگر همین گام را تمام کرد
                steps = {**row.steps, module: StepState.FAILED.value}
                error: dict[str, Any] = {"module": module, "code": code}
                await self._rows.advance(uow, ProvisionStatus.FAILED, steps=steps, error=error)

        await run_with_retry(attempt, retry_safe=True)

    async def _complete(self, ctx: RequestContext, cmd: TenantProvisionCommand, steps: list[ModuleSpec]) -> bool:
        async with unit_of_work(ctx, TxMode.WRITE) as uow:
            row = await self._locked(uow)
            if row.status is ProvisionStatus.COMPLETED:
                return False
            if open_steps := [m.name for m in steps if not row.done(m.name)]:
                raise RuntimeError(f"provisioning steps {open_steps} are not done")
            if row.status is not ProvisionStatus.MODULES_RUNNING:  # هیچ ماژولی گام ندارد
                await self._rows.advance(uow, ProvisionStatus.MODULES_RUNNING)
            await self._rows.advance(uow, ProvisionStatus.COMPLETED)
            event = TenantProvisioned(
                command_id=cmd.command_id,
                tenant_id=cmd.tenant_id,
                owner_user_id=row.owner_user_id,
                company_id=row.company_id,
            )
            uow.record_event(event, aggregate_type="core.tenant", aggregate_id=cmd.tenant_id)
            return True

    async def _locked(self, uow: UnitOfWork) -> ProvisionRow:
        row = await self._rows.read(uow, lock=True)
        if row is None:
            raise RuntimeError("the provisioning record is gone")
        return row


async def _run_hooks(
    uow: UnitOfWork,
    cmd: TenantProvisionCommand,
    core: ProvisionedTenant,
    modules: InstalledModules,
    module: ModuleSpec,
) -> None:
    if module.on_tenant_provisioned is not None:
        tenant_hook: TenantProvisionHook = modules.resolve(module.on_tenant_provisioned)
        await tenant_hook(
            uow,
            ProvisionInput(
                command_id=cmd.command_id,
                tenant_id=cmd.tenant_id,
                owner_user_id=core.owner_user_id,
                company_id=core.company_id,
                locale=cmd.locale,
                timezone=cmd.timezone,
                deployment=cmd.deployment,
                industry_packs=cmd.industry_packs,
            ),
        )
    if module.on_company_created is not None:
        company_hook: CompanyHook = modules.resolve(module.on_company_created)
        company = CompanyInput(
            company_id=core.company_id,
            code=cmd.company_code,
            name=cmd.company_name,
            industry_packs=cmd.industry_packs,
            first_fiscal_year=cmd.first_fiscal_year,
        )
        await company_hook(uow, company)


def _is_transient(exc: Exception) -> bool:
    """قفل دیگری، پایگاه پر یا قطع: تلاش بعدی همین گام را انجام می‌دهد و چیزی شکست نخورده است."""
    return is_retryable(exc) or (isinstance(exc, ProblemError) and CATALOG[exc.code].retryable)


def _sms_credit(current: StoredState | None) -> int:
    """اعتبار سند پیشین؛ همان متنی که پایگاه داده پس از امضا نگه داشته است."""
    if current is None:
        return 0
    credit = strict_json(current.document.encode()).get("credit") or {}
    return int(credit.get(SMS_CREDIT, 0))
