"""ناحیهٔ `core.audit`: دیدن رد کارها، راستی‌آزمایی زنجیره و خروجی ممیزی."""

from hesabketab.kernel.modules import PermissionSpec, SettingSpec, SpecFragment

_SCOPED = frozenset({"company", "branch"})

FRAGMENT = SpecFragment(
    permissions=(
        PermissionSpec("core.audit.read", "perm.core.audit.read", risk="sensitive", scope_dimensions=_SCOPED),
        PermissionSpec("core.audit.verify", "perm.core.audit.verify"),
        PermissionSpec("core.audit.export", "perm.core.audit.export", risk="sensitive", allow_service_account=False),
    ),
    role_template_grants={
        "admin": ("core.audit.read", "core.audit.verify", "core.audit.export"),
        "auditor": ("core.audit.read", "core.audit.verify"),
        "support_readonly": ("core.audit.read",),
    },
    settings=(
        SettingSpec(
            "core.audit.business_hours", "json", frozenset({"tenant", "company", "branch"}), "core.setting.manage"
        ),
    ),
    publishes=frozenset({"core.audit.checkpoint_created", "core.audit.chain_broken"}),
    job_kinds={"core.audit.verify": "hesabketab.core.jobs.audit:AUDIT_VERIFY"},
    routers=("hesabketab.core.http.audit:router",),
)
