"""نوشتن ردیف ممیزی (۰۲ §۵.۶). زنجیرهٔ hash را تریگر `core.audit_seal` می‌سازد؛ این‌جا فقط محتوا ساخته و یک‌جا درج می‌شود."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from hesabketab.contracts.storable import replace_unstorable
from hesabketab.kernel.canonical import canonical_json, json_ready
from hesabketab.kernel.context import RequestContext

__all__ = ["MAX_DETAILS_BYTES", "MAX_REASON_CHARS", "AuditEntry", "insert_audit"]

MAX_DETAILS_BYTES = 64 * 1024
MAX_REASON_CHARS = 2000
_ACTION_RE = re.compile(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*){1,4}")
_MAX_USER_AGENT = 512


@dataclass(frozen=True, slots=True)
class AuditEntry:
    """یک ردیف ممیزی. در `details` راز `"***"` است و دادهٔ شخصی با شناسه می‌آید، نه نام و شماره.

    `reason` متن کاربر است و نباید ردیف را بیندازد: بلندتر از `MAX_REASON_CHARS` بریده می‌شود و نویسه‌ای که PostgreSQL
    نمی‌پذیرد (در `details` هم) U+FFFD می‌شود.
    """

    action: str  # "ledger.journal.post"
    outcome: Literal["success", "denied", "failed"] = "success"
    resource_type: str | None = None
    resource_id: UUID | None = None
    company_id: UUID | None = None
    branch_id: UUID | None = None
    reason: str | None = None
    details: Mapping[str, Any] = field(default_factory=dict, hash=False)  # {"changes": {"field": [old, new]}, ...}
    occurred_at: datetime | None = None  # پیش‌فرض: زمان تراکنش

    def __post_init__(self) -> None:
        if not _ACTION_RE.fullmatch(self.action):
            raise ValueError(f"invalid audit action {self.action!r}")
        if self.reason is not None:
            object.__setattr__(self, "reason", replace_unstorable(self.reason[:MAX_REASON_CHARS]))
        # متن همین حالا ساخته و سنجیده می‌شود تا خطای محتوا در سطر سازنده دیده شود، نه هنگام COMMIT
        object.__setattr__(self, "details", replace_unstorable(json_ready(dict(self.details))))
        if len(canonical_json(self.details).encode()) > MAX_DETAILS_BYTES:
            raise ValueError(f"{self.action}: details exceed {MAX_DETAILS_BYTES} bytes; store only changed fields")


_INSERT = text("""
  INSERT INTO core.audit_log
         (tenant_id, occurred_at, actor_kind, actor_user_id, act_staff_id, impersonation_session_id, session_id,
          api_key_id, device_id, request_id, ip, user_agent, action, resource_type, resource_id, company_id, branch_id,
          outcome, reason, details)
  SELECT core.current_tenant_id(), COALESCE(r.occurred_at, now()), :actor_kind, CAST(:actor_user_id AS uuid),
         CAST(:act_staff_id AS uuid), CAST(:impersonation_session_id AS uuid), CAST(:session_id AS uuid),
         CAST(:api_key_id AS uuid), CAST(:device_id AS uuid), :request_id, CAST(:ip AS inet), :user_agent,
         r.action, r.resource_type, r.resource_id, r.company_id, r.branch_id, r.outcome, r.reason, r.details
    FROM jsonb_to_recordset(CAST(:rows AS jsonb))
         AS r(ord integer, occurred_at timestamptz, action text, resource_type text, resource_id uuid,
              company_id uuid, branch_id uuid, outcome text, reason text, details text)
   ORDER BY r.ord""")


def _actor_kind(ctx: RequestContext) -> str:
    if ctx.impersonation is not None:
        return "platform_staff"
    return "assistant" if ctx.actor_via != "direct" else ctx.principal.kind


async def insert_audit(session: AsyncSession, ctx: RequestContext, entries: Sequence[AuditEntry]) -> None:
    """همهٔ ردیف‌ها با یک دستور؛ قفل سر زنجیره آخرین قفل تراکنش است و کوتاه می‌ماند."""
    rows = [
        {
            "ord": index,
            "occurred_at": entry.occurred_at,
            "action": entry.action,
            "resource_type": entry.resource_type,
            "resource_id": entry.resource_id,
            "company_id": entry.company_id,
            "branch_id": entry.branch_id,
            "outcome": entry.outcome,
            "reason": entry.reason,
            "details": canonical_json(entry.details),
        }
        for index, entry in enumerate(entries)
    ]
    imp = ctx.impersonation
    await session.execute(
        _INSERT,
        {
            "actor_kind": _actor_kind(ctx),
            "actor_user_id": ctx.principal.user_id,
            "act_staff_id": imp.staff_id if imp else None,
            "impersonation_session_id": imp.session_id if imp else None,
            "session_id": ctx.session_id,
            "api_key_id": ctx.principal.api_key_id,
            "device_id": ctx.principal.device_id,
            "request_id": ctx.request_id,
            "ip": ctx.ip,
            "user_agent": replace_unstorable(ctx.user_agent[:_MAX_USER_AGENT]) if ctx.user_agent else None,
            "rows": canonical_json([json_ready(row) for row in rows]),
        },
    )
