"""ناحیهٔ `core.authz`: نقش، انتساب، مجوز مؤثر و تفکیک وظیفه."""

from hesabketab.kernel.modules import FieldGuardSpec, PermissionSpec, SpecFragment, SubscriptionSpec

_READ = ("core.role.read",)


def _contact(field: str) -> FieldGuardSpec:
    return FieldGuardSpec("core.member", field, "core.member.contact.read", "core.member.manage", "partial_last4")


FRAGMENT = SpecFragment(
    permissions=(
        PermissionSpec("core.role.read", "perm.core.role.read"),
        PermissionSpec("core.role.manage", "perm.core.role.manage", risk="critical", allow_service_account=False),
        PermissionSpec(
            "core.role.assign",
            "perm.core.role.assign",
            risk="critical",
            scope_dimensions=frozenset({"company", "branch"}),
            allow_service_account=False,
        ),
        PermissionSpec("core.sod.manage", "perm.core.sod.manage", risk="critical", allow_service_account=False),
    ),
    role_template_grants={
        "admin": ("core.role.read", "core.role.manage", "core.role.assign", "core.sod.manage"),
        "auditor": _READ,
        "support_readonly": _READ,
    },
    field_guards=(_contact("phone"), _contact("email")),
    event_subscriptions=(
        SubscriptionSpec(
            "core.authz.cache_invalidate",
            frozenset({"core.authz.changed"}),
            ordered=False,
            handler="hesabketab.core.jobs.authz:forget_changed_roles",
        ),
    ),
    routers=("hesabketab.core.http.authz:router",),
    provides={"authorizer": "hesabketab.core.api.authz:AuthzService"},
)
