"""ناحیهٔ `rules.base`: بستهٔ قواعد، مقدار مؤثر، جایگزین و snapshot محاسبه."""

from hesabketab.kernel.modules import (
    NotificationCategorySpec,
    NotificationTemplateSpec,
    PermissionSpec,
    SpecFragment,
    SubscriptionSpec,
)
from hesabketab.rules.api.golden import golden_calculators

_READ = ("rules.package.read",)

FRAGMENT = SpecFragment(
    permissions=(
        PermissionSpec("rules.package.read", "perm.rules.package.read", scope_dimensions=frozenset({"company"})),
        PermissionSpec(
            "rules.override.manage",
            "perm.rules.override.manage",
            risk="critical",
            scope_dimensions=frozenset({"company"}),
            allow_service_account=False,
        ),
    ),
    role_template_grants={
        "admin": ("rules.package.read", "rules.override.manage"),
        "accountant": _READ,
        "payroll_officer": _READ,
        "auditor": _READ,
    },
    publishes=frozenset({"rules.package.activated", "rules.golden.failed"}),
    event_subscriptions=(
        SubscriptionSpec(
            "rules.golden_notice",
            frozenset({"rules.golden.failed"}),
            ordered=False,
            handler="hesabketab.rules.jobs.golden:tell_owners",
        ),
    ),
    notification_categories=(
        NotificationCategorySpec(
            "rules.golden_failed", frozenset({"in_app"}), "ntf.rules.golden_failed", is_mandatory=True
        ),
    ),
    notification_templates=(
        NotificationTemplateSpec(
            "rules.golden_failed", "rules.golden_failed", "in_app", frozenset({"code", "version"})
        ),
    ),
    routers=("hesabketab.rules.http.base:router",),
    provides={golden_calculators.name: "hesabketab.rules.api.golden:RulesCalculators"},
)
