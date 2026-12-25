"""ناحیهٔ `ledger.master`: کدینگ، بُعد، نگاشت، سال و دورهٔ مالی و نرخ ارز."""

from hesabketab.kernel.modules import (
    ExportTableSpec,
    PermissionSpec,
    ReadinessCheckSpec,
    Risk,
    SpecFragment,
    SubscriptionSpec,
)

_COMPANY = frozenset({"company"})
_API = "hesabketab.ledger.api"
_ACCOUNTING = "/settings/accounting"


def _permission(code: str, *, risk: Risk = "normal", service_account: bool = True) -> PermissionSpec:
    return PermissionSpec(
        code, f"perm.{code}", risk=risk, scope_dimensions=_COMPANY, allow_service_account=service_account
    )


_PERMISSIONS = (
    _permission("ledger.account.read"),
    _permission("ledger.account.manage", risk="sensitive", service_account=False),
    _permission("ledger.coa.setup", risk="critical", service_account=False),
    _permission("ledger.dimension.read"),
    _permission("ledger.dimension.manage", risk="sensitive"),
    _permission("ledger.fiscal.read"),
    _permission("ledger.fiscal.manage", risk="critical", service_account=False),
    _permission("ledger.period.close", risk="sensitive", service_account=False),
    _permission("ledger.period.reopen", risk="critical", service_account=False),
    _permission("ledger.period.lock", risk="critical", service_account=False),
    _permission("ledger.period.unlock", risk="critical", service_account=False),
    _permission("ledger.period.post_soft_closed", risk="sensitive", service_account=False),
    _permission("ledger.fx.manage", risk="sensitive"),
    _permission("ledger.mapping.read"),
    _permission("ledger.mapping.manage", risk="critical", service_account=False),
)
_READ = ("ledger.account.read", "ledger.dimension.read", "ledger.fiscal.read", "ledger.mapping.read")

_ROWS = {
    "rate_type": 300,
    "company_config": 302,
    "coa_level": 304,
    "coa_extension_applied": 305,
    "dimension_type": 306,
    "dimension_value": 308,
    "account": 310,
    "account_dimension_rule": 312,
    "exchange_rate": 314,
    "posting_rule": 316,
    "fiscal_year": 330,
    "fiscal_period": 332,
    "period_status_event": 334,
    "period_module_lock": 336,
}

FRAGMENT = SpecFragment(
    permissions=_PERMISSIONS,
    role_template_grants={
        "admin": tuple(p.code for p in _PERMISSIONS),
        # کدینگ، نگاشت، سال مالی و بازکردن یا قفل دوره کار مدیر است (برنامه ۴.۳، پرسش ۳)
        "accountant": (*_READ, "ledger.period.close", "ledger.period.post_soft_closed", "ledger.fx.manage"),
        "auditor": _READ,
        "support_readonly": _READ,
        "integration": (*_READ, "ledger.dimension.manage", "ledger.fx.manage"),
    },
    publishes=frozenset(
        {
            "ledger.account.changed",
            "ledger.coa.changed",
            "ledger.dimension_value.merged",
            "ledger.mapping.changed",
            "ledger.period.status_changed",
            "ledger.period.module_locked",
            "ledger.period.module_unlocked",
        }
    ),
    event_subscriptions=(
        SubscriptionSpec(
            "ledger.party_dimension",
            frozenset({"parties.party.created", "parties.party.renamed", "parties.party.merged"}),
            ordered=True,
            handler="hesabketab.ledger.jobs.party_dimension:follow_party",
        ),
    ),
    routers=tuple(
        f"hesabketab.ledger.http.{area}:router" for area in ("accounts", "dimensions", "mapping", "calendar", "rates")
    ),
    export_tables=tuple(ExportTableSpec(f"ledger.{table}", "rows", order) for table, order in _ROWS.items()),
    approval_subject_types=("ledger.fiscal_period",),
    on_tenant_provisioned="hesabketab.ledger.jobs.setup:provision_tenant",
    on_company_created="hesabketab.ledger.jobs.setup:provision_company",
    readiness_checks=(
        ReadinessCheckSpec("ledger.chart", "ledger.setup.chart", f"{_API}.setup:chart_ready", f"{_ACCOUNTING}/chart"),
        ReadinessCheckSpec(
            "ledger.fiscal_year",
            "ledger.setup.fiscalYear",
            f"{_API}.setup:fiscal_year_ready",
            f"{_ACCOUNTING}/fiscal-years",
        ),
        ReadinessCheckSpec(
            "ledger.mapping", "ledger.setup.mapping", f"{_API}.setup:mapping_ready", f"{_ACCOUNTING}/mapping"
        ),
    ),
    provides={
        "fiscal_year_lookup": f"{_API}.calendar:FiscalYearQuery",
        "approval_handler": (f"{_API}.calendar:PeriodUnlockApproval",),  # ناحیهٔ posting هم برای سند یکی می‌آورد
    },
)
