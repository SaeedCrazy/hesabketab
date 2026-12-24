"""ناحیهٔ `core.custom_fields`: تعریف فیلد سفارشی، سنجش مقدار و جست‌وجو روی آن."""

from hesabketab.kernel.modules import PermissionSpec, SpecFragment

_READ = ("core.custom_field.read",)

FRAGMENT = SpecFragment(
    permissions=(
        PermissionSpec("core.custom_field.read", "perm.core.custom_field.read"),
        PermissionSpec(
            "core.custom_field.manage", "perm.core.custom_field.manage", risk="sensitive", allow_service_account=False
        ),
    ),
    role_template_grants={
        "admin": ("core.custom_field.read", "core.custom_field.manage"),
        "auditor": _READ,
        "support_readonly": _READ,
        "member": _READ,
        "accountant": _READ,
        "cashier": _READ,
        "sales_clerk": _READ,
        "purchaser": _READ,
        "warehouse_keeper": _READ,
        "payroll_officer": _READ,
    },
    routers=("hesabketab.core.http.custom_fields:router",),
)
