"""ناحیهٔ `core.webhooks`: webhook."""

from hesabketab.kernel.modules import FieldGuardSpec, PermissionSpec, SpecFragment, SubscriptionSpec

_READ, _MANAGE = "core.webhook.read", "core.webhook.manage"

FRAGMENT = SpecFragment(
    permissions=(
        PermissionSpec(_READ, f"perm.{_READ}"),
        PermissionSpec(_MANAGE, f"perm.{_MANAGE}", risk="critical", allow_service_account=False),
    ),
    role_template_grants={"admin": (_READ, _MANAGE), "auditor": (_READ,)},
    publishes=frozenset({"core.webhook_endpoint.disabled", "core.webhook_endpoint.tested"}),
    event_subscriptions=(
        # تریگر پایگاه داده فقط وقتی تحویل می‌سازد که مقصد فعالِ منطبقی باشد (`requires_webhook_endpoint`)
        SubscriptionSpec(
            "core.webhooks", frozenset({"*"}), ordered=False, handler="hesabketab.core.jobs.webhooks:fan_out"
        ),
    ),
    job_kinds={"core.webhook.deliver": "hesabketab.core.jobs.webhooks:WEBHOOK_DELIVER"},
    field_guards=(FieldGuardSpec("core.webhook_endpoint", "secret", _MANAGE, _MANAGE, "omit", is_secret=True),),
    routers=("hesabketab.core.http.webhooks:router",),
)
