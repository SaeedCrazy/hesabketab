"""ناحیهٔ `core.attachments`: پیوست."""

from hesabketab.kernel.modules import PermissionSpec, SettingSpec, SpecFragment
from hesabketab.kernel.sse.model import SseTopic, register_topic

ATTACHMENT_TOPIC = register_topic(SseTopic("attachment", "core.attachment.read"))
_COMPANY = frozenset({"company"})
_READ, _UPLOAD, _DELETE = "core.attachment.read", "core.attachment.upload", "core.attachment.delete"
_READERS = (
    "auditor",
    "support_readonly",
    "member",
    "accountant",
    "cashier",
    "sales_clerk",
    "purchaser",
    "warehouse_keeper",
    "payroll_officer",
)

FRAGMENT = SpecFragment(
    permissions=(
        PermissionSpec(_READ, f"perm.{_READ}", scope_dimensions=_COMPANY),
        PermissionSpec(_UPLOAD, f"perm.{_UPLOAD}", scope_dimensions=_COMPANY, allow_impersonation_write=True),
        PermissionSpec(
            _DELETE, f"perm.{_DELETE}", risk="sensitive", scope_dimensions=_COMPANY, allow_service_account=False
        ),
        # تنظیم «دانلود پیش از اسکن» این مجوز را می‌خواهد؛ مالک کسب‌وکار آن را دارد و هیچ نقش آماده‌ای نه
        PermissionSpec(
            "core.security.manage", "perm.core.security.manage", risk="critical", allow_service_account=False
        ),
    ),
    role_template_grants={"admin": (_READ, _UPLOAD, _DELETE), **dict.fromkeys(_READERS, (_READ,))},
    settings=(
        SettingSpec("core.attachment.max_size_bytes", "int", frozenset({"tenant"}), "core.setting.manage"),
        SettingSpec("core.attachment.allow_unscanned", "bool", frozenset({"tenant"}), "core.security.manage"),
    ),
    publishes=frozenset({"core.attachment.scanned"}),
    job_kinds={
        "core.attachment.scan": "hesabketab.core.jobs.attachments:ATTACHMENT_SCAN",
        "core.attachment.cleanup": "hesabketab.core.jobs.attachments:ATTACHMENT_CLEANUP",
    },
    routers=("hesabketab.core.http.attachments:router",),
)
