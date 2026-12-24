"""ناحیهٔ `core.numbering`: سری‌های شماره، تخصیص بی‌فاصله، رزرو بازه و ابطال شمارهٔ دستگاه."""

from hesabketab.kernel.modules import PermissionSpec, SettingSpec, SpecFragment

_SCOPED = frozenset({"company", "branch"})
_READ = ("core.numbering.read",)

FRAGMENT = SpecFragment(
    permissions=(
        PermissionSpec("core.numbering.read", "perm.core.numbering.read", scope_dimensions=_SCOPED),
        PermissionSpec(
            "core.numbering.manage",
            "perm.core.numbering.manage",
            risk="critical",
            scope_dimensions=_SCOPED,
            allow_service_account=False,
        ),
        PermissionSpec(
            "core.numbering.reserve",
            "perm.core.numbering.reserve",
            risk="sensitive",
            scope_dimensions=_SCOPED | {"pos_terminal"},
        ),
        PermissionSpec(
            "core.numbering.void",
            "perm.core.numbering.void",
            risk="critical",
            scope_dimensions=_SCOPED,
            allow_service_account=False,
        ),
    ),
    role_template_grants={
        "admin": ("core.numbering.read", "core.numbering.manage", "core.numbering.reserve", "core.numbering.void"),
        "auditor": _READ,
        "support_readonly": _READ,
    },
    settings=(
        SettingSpec(
            "core.numbering.device_window", "int", frozenset({"tenant", "company", "branch"}), "core.numbering.manage"
        ),
    ),
    publishes=frozenset({"core.number.reservation_closed"}),
    routers=("hesabketab.core.http.numbering:router",),
)
