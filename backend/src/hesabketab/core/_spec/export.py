"""ناحیهٔ `core.export`: صدور و درون‌ریزی `.hkx`."""

from hesabketab.kernel.modules import NotificationTemplateSpec, PermissionSpec, SpecFragment

_CREATE, _DOWNLOAD = "core.export.create", "core.export.download"
_PARTS = "hesabketab.core.api.export_parts"

FRAGMENT = SpecFragment(
    permissions=(
        PermissionSpec(_CREATE, f"perm.{_CREATE}", risk="critical", allow_service_account=False),
        PermissionSpec(_DOWNLOAD, f"perm.{_DOWNLOAD}", risk="critical", allow_service_account=False),
    ),
    publishes=frozenset({"core.export.completed", "core.export.failed"}),
    job_kinds={"core.export.build": "hesabketab.core.jobs.export:EXPORT_BUILD"},
    notification_templates=(
        NotificationTemplateSpec("core.export_completed", "core.system", "in_app", frozenset({"until"})),
        NotificationTemplateSpec("core.export_failed", "core.system", "in_app"),
    ),
    routers=("hesabketab.core.http.export:router",),
    # ترتیب مهم است: هویت پیش از رازها، تا اعتبارنامه فقط برای شخصی که همین بسته ساخته گذاشته شود
    export_hooks=(
        "hesabketab.core.api.export_identity:IdentityRows",
        f"{_PARTS}:AttachmentContents",
        f"{_PARTS}:TenantSecrets",
    ),
    control_totals=(f"{_PARTS}:AuditHeads", f"{_PARTS}:NumberHeads"),
    import_hook=f"{_PARTS}:CoreImportChecks",
)
