"""ناحیهٔ `core.support`: رضایت و ورود پشتیبانی."""

from hesabketab.kernel.modules import PermissionSpec, SettingSpec, SpecFragment, SubscriptionSpec

FRAGMENT = SpecFragment(
    permissions=(
        PermissionSpec(
            "core.support_access.grant", "perm.core.support_access.grant", risk="critical", allow_service_account=False
        ),
        PermissionSpec("core.impersonation.read", "perm.core.impersonation.read", allow_service_account=False),
        # همهٔ تنظیم‌های امنیتی، از جمله سقف رضایت پشتیبانی و دانلود پیش از اسکن. مالک و مدیر آن را دارند
        PermissionSpec(
            "core.security.manage", "perm.core.security.manage", risk="critical", allow_service_account=False
        ),
    ),
    # رضایت دادن به قالب مدیر داده نشده است: فقط مالک، یا نقشی که خودش می‌سازد (۰۲ §۵.۵)
    role_template_grants={
        "admin": ("core.impersonation.read", "core.security.manage"),
        "auditor": ("core.impersonation.read",),
    },
    settings=(SettingSpec("core.security.support_grant_max_h", "int", frozenset({"tenant"}), "core.security.manage"),),
    publishes=frozenset(
        {
            "core.support_access.granted",
            "core.support_access.revoked",
            "core.impersonation.started",
            "core.impersonation.ended",
        }
    ),
    event_subscriptions=(
        SubscriptionSpec(
            "core.support.session_expiry",
            frozenset({"core.impersonation.started"}),
            ordered=False,
            handler="hesabketab.core.jobs.support:watch_expiry",
        ),
    ),
    job_kinds={"core.impersonation.expire": "hesabketab.core.jobs.support:IMPERSONATION_EXPIRE"},
    routers=("hesabketab.core.http.support:router",),
    internal_routers=("hesabketab.core.http.support_internal:internal_router",),
)
