"""ماشین حالت عضویت: سرویس، تریگر پایگاه داده و جدول گذار همیشه یک حرف می‌زنند (INV-IAM-08)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from itertools import product
from uuid import UUID

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from psycopg import errors
from sqlalchemy import update
from tests.support.database import Database
from tests.support.identity import IdentityApp, owner_membership, person, signing_in, unlimited, value
from tests.support.sms import FakeSms
from tests.support.tenants import SeedTenant

from hesabketab.core.api import identity_members
from hesabketab.core.api.identity_members import InviteMember, MemberService, MembershipStatus
from hesabketab.core.domain.identity_policy import MEMBERSHIP_TRANSITIONS
from hesabketab.core.infra.tables_identity import MEMBERSHIP
from hesabketab.kernel.context import Principal, RequestContext, TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.ratelimit import RatePolicy
from hesabketab.kernel.settings import Settings

pytestmark = [pytest.mark.db, pytest.mark.inv("INV-IAM-08")]
STATUSES = tuple(MembershipStatus)


def test_inv_iam_08_the_table_and_the_trigger_agree_on_every_pair(db: Database, tenant_a: SeedTenant) -> None:
    who = person(db, tenant_a)
    for before, after in product(STATUSES, STATUSES):
        with db.admin() as conn, conn.transaction(force_rollback=True):
            conn.execute("SET LOCAL session_replication_role = replica")
            conn.execute(
                "UPDATE core.tenant_membership SET status = %s WHERE id = %s", (before.value, who.membership_id)
            )
            conn.execute("SET LOCAL session_replication_role = origin")
            change = "UPDATE core.tenant_membership SET status = %s WHERE id = %s"
            if before is after or (before, after) in MEMBERSHIP_TRANSITIONS:
                conn.execute(change, (after.value, who.membership_id))
            else:
                with pytest.raises(errors.RaiseException, match="HK_CORE_INVALID_TRANSITION"):
                    conn.execute(change, (after.value, who.membership_id))


STORED = "SELECT status FROM core.tenant_membership WHERE id = %s"
IN, ACT, SUS, REM = STATUSES
ILLEGAL = ErrorCode.STATE_INVALID_TRANSITION
# الگوی مرجع، جدا از کد: (کار) ← پاسخ در وضعیت‌های دعوت‌شده، فعال، معلق، حذف‌شده
EXPECTED: dict[str, tuple[MembershipStatus | ErrorCode, ...]] = {
    "invite": (IN, ErrorCode.MEMBER_ALREADY_MEMBER, ErrorCode.MEMBER_ALREADY_MEMBER, IN),
    "accept": (ACT, *[ErrorCode.MEMBER_INVITATION_INVALID] * 3),
    "accept_by_other": (ErrorCode.MEMBER_NOT_INVITEE, *[ErrorCode.MEMBER_INVITATION_INVALID] * 3),
    "suspend": (ILLEGAL, SUS, ILLEGAL, ILLEGAL),
    "reactivate": (ILLEGAL, ILLEGAL, ACT, ILLEGAL),
    "remove": (REM, REM, REM, ILLEGAL),
    "force_active": (ErrorCode.MEMBER_NOT_INVITEE, ACT, ACT, ILLEGAL),
}


@pytest.fixture
async def app(
    app_settings: Settings,
    db_router: DbRouter,
    fake_sms: FakeSms,
    allow_permissions: Callable[..., object],
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[IdentityApp]:
    allow_permissions({"core.member.invite", "core.member.manage", "core.member.read"})
    # همهٔ نمونه‌ها یک کسب‌وکار دارند؛ سقف ساعتی دعوت آزمون خودش را در test_identity_invitations دارد
    monkeypatch.setattr(identity_members, "INVITATIONS_PER_WORKSPACE", RatePolicy(100_000, 3600))
    async with signing_in(unlimited(app_settings), fake_sms) as running:
        yield running


def strong(tenant: SeedTenant, user_id: UUID) -> RequestContext:
    """کنشگری که همین حالا عامل دوم داده است."""
    now = datetime.now(UTC)  # noqa: TID251 — نگهبان عامل دوم ساعت سیستم را می‌خواند
    return RequestContext(request_id="t", tenant=tenant.ref, principal=Principal("user", user_id), mfa_at=now)


@given(actions=st.lists(st.sampled_from(sorted(EXPECTED)), min_size=1, max_size=12))
@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
async def test_inv_iam_08_any_sequence_follows_the_machine(
    app: IdentityApp,
    db: Database,
    tenant_a: SeedTenant,
    actions: list[str],
) -> None:
    owner, guest = tenant_a.owner.user_id, person(db, tenant_a)
    with db.admin() as conn:  # مهمان هنوز عضو نیست
        conn.execute("SET session_replication_role = replica")
        conn.execute("DELETE FROM core.tenant_membership WHERE id = %s", (guest.membership_id,))
    service = MemberService()
    boss = strong(tenant_a, owner)
    himself = strong(tenant_a, guest.user_id)
    status: MembershipStatus | None = None
    membership: UUID = guest.membership_id
    token, invitation = "", guest.membership_id
    for action in actions:
        if status is None and action != "invite":
            continue
        expected = EXPECTED[action][STATUSES.index(status or REM)]
        version = value(db, "SELECT row_version FROM core.tenant_membership WHERE id = %s", membership)
        actor = himself if action == "accept" else boss
        try:
            async with unit_of_work(actor, TxMode.WRITE) as uow:
                match action:
                    case "invite":
                        invitation = await service.invite(uow, InviteMember(phone=guest.phone, display_name="مهمان"))
                        membership = (await service.invitation(uow, invitation)).membership_id
                    case "accept" | "accept_by_other":
                        await service.accept(uow, invitation, token)
                    case "suspend":
                        await service.suspend(uow, membership, expected_version=version)
                    case "reactivate":
                        await service.reactivate(uow, membership, expected_version=version)
                    case "remove":
                        await service.remove(uow, membership, expected_version=version)
                    case _:  # دور زدن سرویس با SQL مستقیم نقش برنامه
                        await uow.session.execute(
                            update(MEMBERSHIP).where(MEMBERSHIP.c.id == membership).values(status="active")
                        )
        except ProblemError as exc:
            outcome: MembershipStatus | ErrorCode = exc.code
        else:
            outcome = status = MembershipStatus(value(db, STORED, membership))
            if action == "invite":
                await app.runtime.sms.drain()
                token = app.sms.last(guest.phone).params["link"].rpartition("#")[2]
        assert outcome is expected, (action, status)
        assert value(db, STORED, membership) == status  # کار ردشده چیزی را عوض نکرده است
    assert value(db, "SELECT is_owner FROM core.tenant_membership WHERE id = %s", owner_membership(db, tenant_a))
