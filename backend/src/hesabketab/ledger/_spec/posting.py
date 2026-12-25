"""ناحیهٔ `ledger.posting`: ثبت سند، سند دستی و تأییدش، ابطال، برگشت و ورود گروهی پیش‌نویس."""

from hesabketab.kernel.modules import ExportTableSpec, PermissionSpec, Risk, SpecFragment

_SCOPE = frozenset({"company", "branch"})


def _permission(code: str, *, risk: Risk = "sensitive", service_account: bool = False) -> PermissionSpec:
    return PermissionSpec(
        code, f"perm.{code}", risk=risk, scope_dimensions=_SCOPE, allow_service_account=service_account
    )


_PERMISSIONS = (
    _permission("ledger.journal.read", risk="normal", service_account=True),
    _permission("ledger.journal.create", risk="normal", service_account=True),
    _permission("ledger.journal.post", service_account=True),
    _permission("ledger.journal.review"),
    _permission("ledger.journal.void"),
    _permission("ledger.journal.reverse"),
)

FRAGMENT = SpecFragment(
    permissions=_PERMISSIONS,
    role_template_grants={
        "admin": tuple(p.code for p in _PERMISSIONS),
        # فاکتور پیوست سند و فایل ورود را خود حسابدار می‌فرستد و نتیجهٔ کار ورود را می‌بیند
        "accountant": (*(p.code for p in _PERMISSIONS), "core.attachment.upload", "core.job.read"),
        "auditor": ("ledger.journal.read",),
        "support_readonly": ("ledger.journal.read",),
        "integration": ("ledger.journal.read", "ledger.journal.create", "ledger.journal.post"),
    },
    publishes=frozenset({"ledger.journal.posted", "ledger.journal.voided", "ledger.journal.reversed"}),
    routers=("hesabketab.ledger.http.journals:router",),
    job_kinds={"ledger.journal.import_drafts": "hesabketab.ledger.jobs.journal_import:IMPORT_DRAFTS"},
    export_tables=(
        ExportTableSpec("ledger.journal_draft", "rows", 322),
        ExportTableSpec("ledger.journal_draft_line", "rows", 324),
        ExportTableSpec("ledger.journal", "rows", 340),
        ExportTableSpec("ledger.journal_line", "rows", 342),
    ),
    approval_subject_types=("ledger.journal",),
    provides={"approval_handler": ("hesabketab.ledger.api.journal_approval:JournalApproval",)},
)
