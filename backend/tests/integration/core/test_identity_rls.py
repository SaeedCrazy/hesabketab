"""مرزهای پایگاه داده برای جدول‌های هویت با نقش `hk_app` و UoW واقعی (INV-IAM-01، ۰۲، ۱۳)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy import Select, TableClause, func, insert, select, update
from tests.support.database import Database
from tests.support.identity import Person, enter, execute, person, value
from tests.support.tenants import SeedTenant, fake_mobile

from hesabketab.core.infra.identity_members import invite_member, member_listing
from hesabketab.core.infra.tables_identity import (
    API_KEY,
    APP_USER,
    AUTH_EVENT,
    HOST_TENANT,
    LOGIN_IDENTIFIER,
    MEMBERSHIP,
    OTP_CHALLENGE,
    USER_CREDENTIAL,
    USER_SESSION,
)
from hesabketab.kernel.context import Principal, RequestContext, TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.http.errors import ProblemError

pytestmark = pytest.mark.db

ANONYMOUS = RequestContext(request_id="t", tenant=None, principal=Principal("anonymous", None))


def as_self(who: Person) -> RequestContext:
    return RequestContext(request_id="t", tenant=None, principal=Principal("user", who.user_id))


def as_member(tenant: SeedTenant, who: Person) -> RequestContext:
    return RequestContext(request_id="t", tenant=tenant.ref, principal=Principal("user", who.user_id))


async def seen(ctx: RequestContext, stmt: Select[Any]) -> list[Any]:
    async with unit_of_work(ctx, TxMode.READ) as uow:
        return list((await uow.session.execute(stmt)).scalars())


async def refused(ctx: RequestContext, stmt: Any) -> bool:
    """نوشتن یا خطا می‌گیرد یا به هیچ ردیفی نمی‌رسد؛ هر دو یعنی چیزی عوض نشده است."""
    try:
        async with unit_of_work(ctx, TxMode.WRITE) as uow:
            result = await uow.session.execute(stmt)
            return result.rowcount == 0  # type: ignore[no-any-return, attr-defined]
    except ProblemError:
        return True


def sign_up_everywhere(db: Database, who: Person) -> None:
    """یک ردیف در هر جدول خصوصی."""
    execute(
        db,
        "INSERT INTO core.user_session (user_id, token_hash, client_kind, amr, idle_timeout_seconds,"
        " absolute_expires_at, security_epoch)"
        " SELECT id, sha256(id::text::bytea), 'web', '{pwd}', 1800, now() + interval '1 hour', security_epoch"
        " FROM core.app_user WHERE id = %s",
        who.user_id,
    )
    execute(
        db,
        "INSERT INTO core.otp_challenge (user_id, purpose, channel, destination, code_hash, expires_at, max_attempts)"
        " VALUES (%s, 'login', 'sms', %s, sha256('x'), now() + interval '2 minutes', 5)",
        who.user_id,
        who.phone,
    )
    execute(db, "INSERT INTO core.auth_event (user_id, event) VALUES (%s, 'login_succeeded')", who.user_id)


PRIVATE: dict[str, TableClause] = {
    "user_credential": USER_CREDENTIAL,
    "user_session": USER_SESSION,
    "otp_challenge": OTP_CHALLENGE,
    "auth_event": AUTH_EVENT,
}


@pytest.mark.parametrize("name", sorted(PRIVATE))
@pytest.mark.inv("INV-IAM-01")
async def test_inv_iam_01_private_rows_are_only_for_their_user(
    db_router: DbRouter, db: Database, tenant_a: SeedTenant, name: str
) -> None:
    table = PRIVATE[name]
    who, colleague = person(db, tenant_a), person(db, tenant_a)
    for each in (who, colleague):
        sign_up_everywhere(db, each)
    owners = select(table.c.user_id).where(table.c.user_id.in_([who.user_id, colleague.user_id]))
    assert set(await seen(as_self(who), owners)) == {who.user_id}
    assert set(await seen(as_member(tenant_a, who), owners)) == {who.user_id}
    assert await seen(ANONYMOUS, owners) == []


@pytest.mark.inv("INV-IAM-02")
async def test_inv_iam_02_people_are_visible_only_to_their_workspace(
    db_router: DbRouter, db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    here, colleague, stranger = person(db, tenant_a), person(db, tenant_a), person(db, tenant_b)
    everyone = select(APP_USER.c.id).where(APP_USER.c.id.in_([here.user_id, colleague.user_id, stranger.user_id]))
    assert set(await seen(as_member(tenant_a, here), everyone)) == {here.user_id, colleague.user_id}
    assert set(await seen(as_self(here), everyone)) == {here.user_id}  # بی مستأجر فقط خودش
    assert await seen(ANONYMOUS, everyone) == []
    phones = select(LOGIN_IDENTIFIER.c.value).where(
        LOGIN_IDENTIFIER.c.value.in_([here.phone, colleague.phone, stranger.phone])
    )
    assert set(await seen(as_member(tenant_a, here), phones)) == {here.phone, colleague.phone}
    assert set(await seen(as_self(here), phones)) == {here.phone}


@pytest.mark.inv("INV-IAM-02")
async def test_inv_iam_02_i_see_my_own_memberships_without_a_workspace(
    db_router: DbRouter, db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    who, colleague = person(db, tenant_a), person(db, tenant_a)
    enter(db, tenant_b, who.user_id)
    enter(db, tenant_b, colleague.user_id)
    users = select(MEMBERSHIP.c.user_id)
    assert await seen(as_self(who), users) == [who.user_id] * 2
    assert set(await seen(as_self(who), select(HOST_TENANT.c.id))) == {tenant_a.id, tenant_b.id}
    inside = select(MEMBERSHIP.c.tenant_id).where(MEMBERSHIP.c.user_id == who.user_id)
    assert await seen(as_member(tenant_a, who), inside) == [tenant_a.id]


@pytest.mark.inv("INV-TEN-09")
async def test_inv_ten_09_the_member_list_is_of_one_workspace(
    db_router: DbRouter, db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    who = person(db, tenant_a)
    enter(db, tenant_b, who.user_id)
    ids = select(MEMBERSHIP.c.tenant_id).distinct()
    assert await seen(as_member(tenant_a, who), ids) == [tenant_a.id]
    assert (
        await seen(as_member(tenant_a, who), member_listing(tenant_b.id)) == []
    )  # حتی اگر سرویس مستأجر را اشتباه بدهد


@pytest.mark.inv("INV-IAM-13")
async def test_inv_iam_13_i_write_only_my_own_login_data(
    db_router: DbRouter, db: Database, tenant_a: SeedTenant
) -> None:
    who, colleague = person(db, tenant_a), person(db, tenant_a)
    sign_up_everywhere(db, colleague)
    sign_up_everywhere(db, who)
    lifetime = func.now() + func.make_interval(0, 0, 0, 0, 1)
    writes: dict[str, Callable[[Person], Any]] = {
        "identifier": lambda user: insert(LOGIN_IDENTIFIER).values(
            user_id=user.user_id, kind="phone", value=fake_mobile()
        ),
        "session": lambda user: insert(USER_SESSION).values(
            user_id=user.user_id,
            token_hash=user.user_id.bytes * 2,
            client_kind="web",
            amr=["pwd"],
            idle_timeout_seconds=1800,
            absolute_expires_at=lifetime,
        ),
        "otp": lambda user: insert(OTP_CHALLENGE).values(
            user_id=user.user_id,
            purpose="login",
            channel="sms",
            destination=user.phone,
            code_hash=bytes(32),
            expires_at=func.now() + func.make_interval(0, 0, 0, 0, 0, 2),
            max_attempts=5,
        ),
        "credential": lambda user: (
            update(USER_CREDENTIAL).where(USER_CREDENTIAL.c.user_id == user.user_id).values(failed_count=0)
        ),
        "open session": lambda user: (
            update(USER_SESSION)
            .where(USER_SESSION.c.user_id == user.user_id)
            .values(revoked_at=func.now(), revoke_reason="test")
        ),
        "profile": lambda user: update(APP_USER).where(APP_USER.c.id == user.user_id).values(display_name="دیگری"),
    }
    for ctx in (as_self(who), as_member(tenant_a, who)):
        for name, write in writes.items():
            assert await refused(ctx, write(colleague)), name
    for name, write in writes.items():  # همان نوشتن برای خود کاربر پذیرفته است، پس رد بالا از مرز کاربر بود
        assert not await refused(as_self(who), write(who)), name
    untouched = "SELECT display_name FROM core.app_user WHERE id = %s"
    assert value(db, untouched, colleague.user_id) == "کاربر نمونه"


@pytest.mark.inv("INV-IAM-13")
async def test_inv_iam_13_people_enter_a_workspace_only_through_an_invitation(
    db_router: DbRouter, db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    who, stranger = person(db, tenant_a), person(db, tenant_b)
    boss = as_member(tenant_a, who)
    human = insert(APP_USER).values(kind="human", display_name="تازه")
    assert await refused(boss, human)
    foreign = insert(APP_USER).values(kind="service", display_name="ربات", home_tenant_id=tenant_b.id)
    assert await refused(boss, foreign)  # حساب سرویس فقط در همین کسب‌وکار
    for status in ("active", "suspended", "removed"):
        direct = insert(MEMBERSHIP).values(tenant_id=tenant_a.id, user_id=stranger.user_id, status=status)
        assert await refused(boss, direct), status
    async with unit_of_work(boss, TxMode.WRITE) as uow:
        membership = await invite_member(uow, "phone", stranger.phone, "نامی که مدیر نوشت")
    row = "SELECT status || ' ' || user_id::text FROM core.tenant_membership WHERE id = %s"
    assert value(db, row, membership) == f"invited {stranger.user_id}"
    accepted = update(MEMBERSHIP).where(MEMBERSHIP.c.id == membership).values(status="active")
    assert await refused(boss, accepted)  # به‌جای او کسی نمی‌پذیرد
    assert value(db, "SELECT display_name FROM core.app_user WHERE id = %s", stranger.user_id) == "کاربر نمونه"
    async with unit_of_work(boss, TxMode.WRITE) as uow:
        fresh = await invite_member(uow, "phone", fake_mobile(), "تازه‌وارد")
    created = "SELECT u.kind FROM core.app_user u JOIN core.tenant_membership m ON m.user_id = u.id WHERE m.id = %s"
    assert value(db, created, fresh) == "human"


@pytest.mark.inv("INV-IAM-10")
async def test_inv_iam_10_a_stored_key_cannot_be_rewritten(
    db_router: DbRouter, db: Database, tenant_a: SeedTenant
) -> None:
    who = person(db, tenant_a)
    ctx = as_member(tenant_a, who)
    values = {
        "tenant_id": tenant_a.id,
        "user_id": who.user_id,
        "name": "x",
        "prefix": "hk_test_aaaaaaaaaaaaaaaa",
        "secret_hash": bytes(32),
        "permissions": ["core.member.read"],
        "expires_at": func.now() + func.make_interval(0, 0, 0, 399),
        "created_by": who.user_id,
    }
    async with unit_of_work(ctx, TxMode.WRITE) as uow:
        key = await uow.session.scalar(insert(API_KEY).values(values).returning(API_KEY.c.id))
    this = update(API_KEY).where(API_KEY.c.id == key)
    assert await refused(ctx, this.values(secret_hash=bytes([1]) * 32))
    assert await refused(ctx, this.values(prefix="hk_test_bbbbbbbbbbbbbbbb"))
    assert await refused(ctx, this.values(expires_at=func.now() + func.make_interval(0, 0, 0, 800)))
    async with unit_of_work(ctx, TxMode.WRITE) as uow:
        await uow.session.execute(this.values(revoked_at=func.now(), revoked_by=who.user_id))
    assert await refused(ctx, this.values(revoked_at=None, revoked_by=None))
    long = {**values, "prefix": "hk_test_cccccccccccccccc", "expires_at": func.now() + func.make_interval(0, 0, 0, 401)}
    assert await refused(ctx, insert(API_KEY).values(long))
