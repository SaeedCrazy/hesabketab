"""ناحیهٔ `core.notifications`: اعلان، ترجیح، قالب و پیامک."""

from typing import Literal

from hesabketab.kernel.modules import (
    NotificationCategorySpec,
    NotificationTemplateSpec,
    PermissionSpec,
    SettingSpec,
    SpecFragment,
    SubscriptionSpec,
)
from hesabketab.kernel.sse.model import SseTopic, register_topic

NOTIFICATION_TOPIC = register_topic(SseTopic("notification", "core.notification.self"))
type _Channels = frozenset[Literal["in_app", "sms", "email"]]
_IN_APP: _Channels = frozenset({"in_app"})
_WITH_SMS: _Channels = frozenset({"in_app", "sms"})
_SELF = ("core.notification.self",)
_STAFF = ("member", "accountant", "cashier", "sales_clerk", "purchaser", "warehouse_keeper", "payroll_officer")


def _category(
    name: str, *, mandatory: bool = False, security: bool = False, sms: bool = False
) -> NotificationCategorySpec:
    return NotificationCategorySpec(
        f"core.{name}", _WITH_SMS if sms else _IN_APP, f"ntf.core.{name}", mandatory, security
    )


def _in_app(code: str, category: str, *variables: str) -> NotificationTemplateSpec:
    return NotificationTemplateSpec(f"core.{code}", f"core.{category}", "in_app", frozenset(variables))


FRAGMENT = SpecFragment(
    permissions=(
        PermissionSpec(
            "core.notification.self",
            "perm.core.notification.self",
            allow_service_account=False,
            allow_impersonation_write=True,
        ),
        PermissionSpec(
            "core.notification.template.manage",
            "perm.core.notification.template.manage",
            risk="sensitive",
            allow_service_account=False,
        ),
    ),
    role_template_grants={
        "admin": ("core.notification.self", "core.notification.template.manage"),
        **dict.fromkeys(_STAFF, _SELF),
    },
    settings=(
        SettingSpec(
            "core.notification.sms_enabled", "bool", frozenset({"tenant", "company", "branch"}), "core.setting.manage"
        ),
        SettingSpec("core.notification.sms_credit_warn_percent", "int", frozenset({"tenant"}), "core.setting.manage"),
    ),
    publishes=frozenset({"core.sms.sent"}),
    event_subscriptions=(
        SubscriptionSpec(
            "core.notification.impersonation_notice",
            frozenset({"core.impersonation.started"}),
            ordered=False,
            handler="hesabketab.core.jobs.notifications:tell_owners_of_support",
        ),
    ),
    job_kinds={
        "core.notification.send": "hesabketab.core.jobs.notifications:NOTIFICATION_SEND",
        "core.notification.cleanup": "hesabketab.core.jobs.notifications:NOTIFICATION_CLEANUP",
    },
    notification_categories=(
        _category("security", mandatory=True, security=True, sms=True),
        _category("approval"),
        _category("support", mandatory=True, sms=True),
        _category("system"),
        _category("billing", mandatory=True),
    ),
    notification_templates=(
        NotificationTemplateSpec("core.otp", "core.security", "sms", frozenset({"code", "otp_challenge_id"})),
        _in_app("new_login", "security", "client", "time"),
        _in_app("impersonation_start", "support", "staff", "reason", "until"),
        NotificationTemplateSpec("core.impersonation_start", "core.support", "sms", frozenset({"staff", "until"})),
        _in_app("approval_needed", "approval", "subject"),
        _in_app("job_dead", "system", "kind", "attempts"),
        _in_app("webhook_disabled", "system", "host", "failures"),
        _in_app("attachment_infected", "security", "file"),
        _in_app("sms_credit_low", "billing", "percent", "remaining"),
        _in_app("sms_credit_exhausted", "billing", "held"),
    ),
    routers=("hesabketab.core.http.notifications:router",),
)
