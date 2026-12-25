"""ناحیهٔ `ledger.reporting`: گزارش‌ها، صورت‌های مالی، دفتر الکترونیکی و درستی دفتر."""

from hesabketab.kernel.modules import PermissionSpec, Risk, SpecFragment

_PARTS = frozenset({"company", "branch", "cost_center"})
_WHOLE = frozenset({"company"})


def _permission(code: str, *, risk: Risk, scope: frozenset[str], service_account: bool) -> PermissionSpec:
    return PermissionSpec(
        code, f"perm.{code}", risk=risk, scope_dimensions=scope, allow_service_account=service_account
    )


_READ = _permission("ledger.report.read", risk="normal", scope=_PARTS, service_account=True)
_EXPORT = _permission("ledger.report.export", risk="sensitive", scope=_PARTS, service_account=True)
_ELEDGER = _permission("ledger.eledger.export", risk="critical", scope=_WHOLE, service_account=False)
_INTEGRITY = _permission("ledger.integrity.verify", risk="normal", scope=_WHOLE, service_account=True)
_WITHOUT_ELEDGER = (_READ.code, _EXPORT.code, _INTEGRITY.code)

FRAGMENT = SpecFragment(
    permissions=(_READ, _EXPORT, _ELEDGER, _INTEGRITY),
    role_template_grants={
        "admin": (*_WITHOUT_ELEDGER, _ELEDGER.code),
        "accountant": _WITHOUT_ELEDGER,
        "auditor": _WITHOUT_ELEDGER,
        "support_readonly": (_READ.code,),
        "integration": _WITHOUT_ELEDGER,
    },
    job_kinds={"ledger.report.export": "hesabketab.ledger.jobs.report_export:REPORT_EXPORT_JOB"},
    retention=("hesabketab.ledger.api.report_export:LedgerRetention",),
    routers=("hesabketab.ledger.http.reports:router", "hesabketab.ledger.http.report_exports:router"),
)
