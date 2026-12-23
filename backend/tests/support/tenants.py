"""مستأجرهای آزمون: با همان تابع `core.provision_tenant` که محصول به کار می‌برد، و زمینهٔ درخواست کاربرانشان."""

from __future__ import annotations

import itertools
import secrets
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID

from tests.support.database import Database

from hesabketab.kernel.context import Impersonation, Principal, RequestContext, TenantRef, TenantStatus
from hesabketab.kernel.db.engine import LOCAL_CELL
from hesabketab.kernel.ids import uuid7

_serial = itertools.count(secrets.randbelow(10**9))


@dataclass(frozen=True, slots=True)
class Member:
    tenant: TenantRef
    user_id: UUID


@dataclass(frozen=True, slots=True)
class SeedTenant:
    ref: TenantRef
    company_id: UUID
    branch_id: UUID
    owner: Member

    @property
    def id(self) -> UUID:
        return self.ref.tenant_id


def fake_mobile() -> str:
    """شمارهٔ ساختگی تازه؛ شمارنده تا دو مستأجر یک پایگاه هرگز ناخواسته یک مالک نگیرند."""
    return f"09{next(_serial) % 10**9:09d}"


def provision(db: Database, label: str) -> SeedTenant:
    tenant_id = uuid7()
    slug = f"t-{label}-{tenant_id.hex[-10:]}"
    with db.connect("hk_app") as conn:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_id),))
        row = conn.execute(
            "SELECT owner_user_id, company_id FROM core.provision_tenant(%s, %s, %s, %s, %s, %s, %s)",
            (uuid7(), slug, f"مستأجر {label}", fake_mobile(), f"مالک {label}", "main", f"شرکت {label}"),
        ).fetchone()
        assert row is not None
        owner_id, company_id = row
        branch = conn.execute("SELECT id FROM core.branch WHERE company_id = %s", (company_id,)).fetchone()
        assert branch is not None
    with db.admin() as conn:  # گذار provisioning ← active کار حالت مطلوب امضاشده است که این‌جا موضوع آزمون نیست
        conn.execute("UPDATE core.tenant SET status = 'active' WHERE id = %s", (tenant_id,))
    ref = TenantRef(tenant_id=tenant_id, slug=slug, cell_id=LOCAL_CELL, status=TenantStatus.ACTIVE)
    assert isinstance(owner_id, UUID)
    assert isinstance(company_id, UUID)
    assert isinstance(branch[0], UUID)
    return SeedTenant(ref=ref, company_id=company_id, branch_id=branch[0], owner=Member(ref, owner_id))


def add_member(db: Database, tenant: SeedTenant, label: str) -> Member:
    """یک کاربر فعال دیگر همان مستأجر، بی نقش."""
    user_id = uuid7()
    with db.admin() as conn:
        conn.execute(
            "INSERT INTO core.app_user (id, kind, display_name, created_via) VALUES (%s, 'human', %s, 'provisioning')",
            (user_id, f"کاربر {label}"),
        )
        conn.execute(
            "INSERT INTO core.tenant_membership (tenant_id, user_id, status, joined_at)"
            " VALUES (%s, %s, 'active', now())",
            (tenant.id, user_id),
        )
    return Member(tenant.ref, user_id)


def set_status(db: Database, tenant: SeedTenant, status: TenantStatus) -> TenantRef:
    """وضعیت مستأجر در پایگاه داده؛ `TenantRef` تازه برمی‌گردد (نمونهٔ کهنه برای آزمون حصار نوشتن می‌ماند)."""
    with db.admin() as conn:
        conn.execute("UPDATE core.tenant SET status = %s WHERE id = %s", (status.value, tenant.id))
    return replace(tenant.ref, status=status)


def ctx_for(member: Member, **overrides: Any) -> RequestContext:
    base = RequestContext(
        request_id=str(uuid7()), tenant=member.tenant, principal=Principal(kind="user", user_id=member.user_id)
    )
    return replace(base, **overrides)


def open_support_session(db: Database, tenant: SeedTenant, mode: str) -> Impersonation:
    """رضایت مالک و جلسهٔ پشتیبانی فعال؛ `mode` یکی از `read_only` و `read_write` است."""
    staff, approver = uuid7(), uuid7()
    with db.admin() as conn:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant.id),))  # ممیزی آغاز جلسه
        grant = conn.execute(
            "INSERT INTO core.support_access_grant (tenant_id, granted_by, access_mode, expires_at)"
            " VALUES (%s, %s, %s, now() + interval '1 hour') RETURNING id",
            (tenant.id, tenant.owner.user_id, mode),
        ).fetchone()
        assert grant is not None
        session = conn.execute(
            "INSERT INTO core.impersonation_session (tenant_id, grant_id, staff_id, staff_display_name, assertion_jti,"
            " token_hash, reason, ticket_ref, mode, expires_at, write_approver_staff_id, target_user_id)"
            " VALUES (%s, %s, %s, 'پشتیبان', %s, sha256(%s), 'بررسی خطای گزارش تراز', 'T-1', %s,"
            "         now() + interval '30 minutes', %s, %s) RETURNING id",
            (tenant.id, grant[0], staff, str(staff), staff.bytes, mode,
             approver if mode == "read_write" else None, tenant.owner.user_id if mode == "read_write" else None),
        ).fetchone()  # fmt: skip
    assert session is not None
    assert isinstance(session[0], UUID)
    kind = "platform_support"
    return Impersonation(session_id=session[0], staff_id=staff, grantee_kind=kind, mode=mode)  # type: ignore[arg-type]
