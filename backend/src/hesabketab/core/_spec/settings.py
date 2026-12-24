"""ناحیهٔ `core.settings`: رجیستر تنظیمات، تاریخچه و سقف پلتفرم."""

from hesabketab.kernel.modules import PermissionSpec, SettingSpec, SpecFragment

_SCOPED = frozenset({"company", "branch"})
# خواندن تنظیم شرکت و شعبه برای همهٔ نقش‌های عادی: صفحهٔ «تنظیمات من» و فرم‌ها به آن نیاز دارند. مقدار راز و تنظیمی که مجوز
# خواندن جدا دارد پوشیده می‌ماند
_ORDINARY = ("core.setting.read", "core.setting.self")

FRAGMENT = SpecFragment(
    permissions=(
        PermissionSpec("core.setting.read", "perm.core.setting.read", scope_dimensions=_SCOPED),
        PermissionSpec(
            "core.setting.manage",
            "perm.core.setting.manage",
            risk="sensitive",
            scope_dimensions=_SCOPED,
            allow_service_account=False,
        ),
        PermissionSpec(
            "core.setting.self", "perm.core.setting.self", allow_service_account=False, allow_impersonation_write=True
        ),
    ),
    role_template_grants={
        "admin": ("core.setting.read", "core.setting.manage", "core.setting.self"),
        "auditor": ("core.setting.read",),
        "support_readonly": ("core.setting.read",),
        "member": _ORDINARY,
        "accountant": _ORDINARY,
        "cashier": _ORDINARY,
        "sales_clerk": _ORDINARY,
        "purchaser": _ORDINARY,
        "warehouse_keeper": _ORDINARY,
        "payroll_officer": _ORDINARY,
    },
    settings=(
        SettingSpec("core.locale", "enum", frozenset({"tenant", "user"}), "core.setting.manage"),
        SettingSpec("core.calendar_display", "enum", frozenset({"tenant", "user"}), "core.setting.manage"),
        SettingSpec(
            "core.amount_display_unit", "enum", frozenset({"tenant", "company", "user"}), "core.setting.manage"
        ),
        SettingSpec("core.idempotency.retention_s", "duration_s", frozenset({"tenant"}), "core.setting.manage"),
    ),
    publishes=frozenset({"core.setting.changed"}),
    routers=("hesabketab.core.http.settings:router",),
)
