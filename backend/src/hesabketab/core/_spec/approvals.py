"""ناحیهٔ `core.approvals`: سیاست تأیید، درخواست و تصمیم."""

from hesabketab.kernel.modules import NotificationTemplateSpec, PermissionSpec, SpecFragment, SubscriptionSpec

_COMPANY = frozenset({"company"})
_READ = ("core.approval.request.read",)

FRAGMENT = SpecFragment(
    permissions=(
        PermissionSpec(
            "core.approval.policy.manage",
            "perm.core.approval.policy.manage",
            risk="critical",
            scope_dimensions=_COMPANY,
            allow_service_account=False,
        ),
        PermissionSpec("core.approval.request.read", "perm.core.approval.request.read", scope_dimensions=_COMPANY),
        PermissionSpec(
            "core.approval.request.decide",
            "perm.core.approval.request.decide",
            risk="sensitive",
            scope_dimensions=_COMPANY,
            allow_service_account=False,
        ),
    ),
    role_template_grants={
        "admin": ("core.approval.policy.manage", "core.approval.request.read", "core.approval.request.decide"),
        "auditor": _READ,
        "support_readonly": _READ,
    },
    publishes=frozenset(
        {
            "core.approval.requested",
            "core.approval.approved",
            "core.approval.rejected",
            "core.approval.cancelled",
            "core.approval.expired",
        }
    ),
    event_subscriptions=(
        SubscriptionSpec(
            "core.approval.notify",
            frozenset({"core.approval.requested", "core.approval.rejected"}),
            ordered=False,
            handler="hesabketab.core.jobs.approvals:tell_people",
        ),
    ),
    notification_templates=(
        NotificationTemplateSpec("core.approval_rejected", "core.approval", "in_app", frozenset({"subject"})),
    ),
    job_kinds={"core.approval.expire": "hesabketab.core.jobs.approvals:APPROVAL_EXPIRE"},
    routers=("hesabketab.core.http.approvals:router",),
)
