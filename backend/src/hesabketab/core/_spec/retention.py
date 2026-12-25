"""ناحیهٔ `core.retention`: نگهداری و حذف داده."""

from hesabketab.kernel.modules import PermissionSpec, SpecFragment

_CORE = "hesabketab.core.api.retention_core"

FRAGMENT = SpecFragment(
    permissions=tuple(
        PermissionSpec(code, f"perm.{code}", risk="critical", allow_service_account=False)
        for code in ("core.retention.manage", "core.legal_hold.manage", "core.data_request.manage")
    ),
    # توقیف قانونی به قالب مدیر داده نشده است: فقط مالک، یا نقشی که خودش می‌سازد (۰۲ §۵.۵)
    role_template_grants={"admin": ("core.retention.manage", "core.data_request.manage")},
    publishes=frozenset({"core.data_request.completed"}),
    job_kinds={"core.retention.purge": "hesabketab.core.jobs.retention:RETENTION_PURGE"},
    routers=("hesabketab.core.http.retention:router",),
    retention=(f"{_CORE}:CoreRetention",),
    erasure=(f"{_CORE}:UserErasure",),
)
