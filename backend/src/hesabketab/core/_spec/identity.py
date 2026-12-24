"""ناحیهٔ `core.identity`: هویت، عضویت، نشست و دستگاه."""

from hesabketab.kernel.http.credentials import credential_resolver
from hesabketab.kernel.modules import PermissionSpec, SpecFragment

_MANAGED = (
    "core.member.read",
    "core.member.invite",
    "core.member.manage",
    "core.member.contact.read",
    "core.api_key.manage",
    "core.device.manage",
)

FRAGMENT = SpecFragment(
    permissions=(
        PermissionSpec("core.member.read", "perm.core.member.read"),
        PermissionSpec("core.member.invite", "perm.core.member.invite", risk="sensitive", allow_service_account=False),
        PermissionSpec("core.member.manage", "perm.core.member.manage", risk="critical", allow_service_account=False),
        PermissionSpec("core.member.contact.read", "perm.core.member.contact.read", risk="sensitive"),
        PermissionSpec("core.api_key.manage", "perm.core.api_key.manage", risk="critical", allow_service_account=False),
        PermissionSpec(
            "core.device.manage",
            "perm.core.device.manage",
            risk="sensitive",
            scope_dimensions=frozenset({"company", "branch"}),
            allow_service_account=False,
        ),
    ),
    role_template_grants={
        "admin": _MANAGED,
        "auditor": ("core.member.read",),
        "support_readonly": ("core.member.read",),
    },
    publishes=frozenset(
        {
            "core.member.invited",
            "core.member.joined",
            "core.member.suspended",
            "core.member.removed",
            "core.authz.changed",
            "core.device.activated",
            "core.device.revoked",
        }
    ),
    routers=(
        "hesabketab.core.http.identity_auth:router",
        "hesabketab.core.http.identity_me:router",
        "hesabketab.core.http.identity_members:router",
        "hesabketab.core.http.identity_devices:router",
        "hesabketab.core.http.identity_keys:router",
    ),
    provides={credential_resolver.name: "hesabketab.core.api.identity_sessions:SessionResolver"},
)
