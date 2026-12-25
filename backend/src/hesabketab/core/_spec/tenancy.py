"""ناحیهٔ `core.tenancy`: ساخت مستأجر، حالت مطلوب، مسیریابی، شرکت، شعبه و راه‌اندازی نخستین."""

from hesabketab.kernel.modules import OnboardingStepSpec, PermissionSpec, SpecFragment

_SETUP = "hesabketab.core.api.tenancy_setup"
_ENTITLEMENTS = "hesabketab.core.api.tenancy_entitlements:TenantEntitlements"

FRAGMENT = SpecFragment(
    permissions=(
        PermissionSpec(
            "core.company.manage",
            "perm.core.company.manage",
            risk="critical",
            scope_dimensions=frozenset({"company"}),
            allow_service_account=False,
        ),
        PermissionSpec(
            "core.branch.manage",
            "perm.core.branch.manage",
            risk="sensitive",
            scope_dimensions=frozenset({"company", "branch"}),
            allow_service_account=False,
        ),
    ),
    role_template_grants={"admin": ("core.company.manage", "core.branch.manage")},
    publishes=frozenset({"core.tenant.provisioned", "core.tenant.desired_state_applied"}),
    routers=("hesabketab.core.http.tenancy:router",),
    on_tenant_provisioned="hesabketab.core.jobs.tenancy:provision_core",
    onboarding_steps=(
        OnboardingStepSpec(
            "core.company_identity",
            "onboarding.core.company_identity",
            f"{_SETUP}:company_identity",
            "/settings/companies",
        ),
        OnboardingStepSpec("core.people", "onboarding.core.people", f"{_SETUP}:people_and_roles", "/settings/members"),
    ),
    provides={
        "tenant_router": "hesabketab.core.infra.tenancy_routing:SignedTenantRouter",
        "entitlement_gate": _ENTITLEMENTS,
        "feature_source": _ENTITLEMENTS,
    },
)
