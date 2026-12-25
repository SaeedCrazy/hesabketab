"""هویت در بستهٔ `.hkx`: عضویت‌ها، شخص و شناسه‌های ورود، و اعتبارنامه‌ها (۰۲ §۵.۱۵؛ ADR 0018).

هویت سراسری است و مال مستأجر نیست. پس نام و شمارهٔ عضو حذف‌شده یا دعوت‌شده با بسته نمی‌رود؛ RLS هم آن را نشان نمی‌دهد. در
مقصد، شخصی که از پیش هست همان که هست می‌ماند و هیچ ستونی از بسته روی او نوشته نمی‌شود. تنها استثنا ردیف بی‌نامی است که فقط
شناسه‌اش مانده (پس از پاک‌سازی مستأجر، یا عضو پیشین یک بستهٔ دیگر): آن‌جا دیگر کسی نیست و همان شخص به جای خودش برمی‌گردد.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from hesabketab.core.api.export_hooks import (
    ExportContext,
    HookInput,
    HookOutput,
    ImportConflict,
    ImportContext,
    ImportReport,
)
from hesabketab.core.api.identity_auth_steps import totp_place
from hesabketab.core.domain.hkx import HkxError
from hesabketab.core.infra.export import stream_lines
from hesabketab.core.infra.export_import import ImportWriter
from hesabketab.core.infra.notifications_runtime import service_runtime
from hesabketab.kernel.context import Principal, RequestContext, TxMode
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.security.keys import KeyPurpose, SealedBlob

__all__ = ["IdentityRows"]

_REMOVED_NAME: Final = "عضو پیشین"


class IdentityRows:
    """`core.identity`: هر خط `{membership, user, logins}` است. شخص فقط برای عضو فعال یا معلق و حساب سرویس می‌آید."""

    name: Final = "core.identity"
    tables: Final = ("core.tenant_membership",)

    async def export(self, conn: AsyncConnection, ctx: ExportContext) -> HookOutput:
        lines = stream_lines(conn, _MEMBERS, {"tenant": ctx.tenant_id})
        if ctx.recipient_fingerprint is None:
            return HookOutput(lines=lines)
        people = list((await conn.execute(_HUMANS, {"tenant": ctx.tenant_id})).scalars())
        return HookOutput(lines=lines, secrets=lambda: _credentials(ctx, people))

    async def import_(self, conn: AsyncConnection, ctx: ImportContext, data: HookInput) -> ImportReport:
        writer = ImportWriter(conn, ctx.tenant_id)
        people = await _place(conn, ctx.tenant_id, data.lines())
        for line in _returning(data.lines(), people):
            await conn.execute(_RETURN, {"line": line})
        for table, lines in (("app_user", _new_people), ("user_login_identifier", _new_logins)):
            target = await writer.global_table("core", table)
            await writer.insert(target, lines(data.lines(), people), columns=[c.name for c in target.stored])
        memberships = (await writer.catalog())["core.tenant_membership"]
        count = await writer.insert(memberships, _memberships(data.lines(), people))
        if not await conn.scalar(_HAS_OWNER, {"tenant": ctx.tenant_id}):
            raise HkxError("no owner would be left: the login id of every owner belongs to another person here")
        if data.secrets is not None:
            await _restore(writer, data.secrets, people)
        conflicts = tuple(ImportConflict("identity_conflict", user) for user in sorted(people.conflicts))
        return ImportReport({memberships.name: count}, conflicts=conflicts)


_MEMBERS = """
  SELECT jsonb_build_object(
           'membership', to_jsonb(m),
           'user', CASE WHEN u.id IS NOT NULL THEN to_jsonb(u) - 'display_name_search' END,
           'logins', coalesce((SELECT jsonb_agg(to_jsonb(l) ORDER BY l.id) FROM core.user_login_identifier l
                                WHERE l.user_id = u.id AND l.verified_at IS NOT NULL), '[]'::jsonb))::text
    FROM core.tenant_membership m
    LEFT JOIN core.app_user u
      ON u.id = m.user_id AND (m.status IN ('active','suspended') OR u.home_tenant_id = m.tenant_id)
   WHERE m.tenant_id = :tenant ORDER BY m.id"""
_HAS_OWNER = text(
    "SELECT EXISTS (SELECT 1 FROM core.tenant_membership WHERE tenant_id = :tenant AND is_owner AND status = 'active')"
)
# `empty`: ردیف بی‌نامی که فقط شناسه‌اش مانده؛ نه راه ورودی دارد، نه رمزی و نه عضویتی در کسب‌وکار دیگر
_KNOWN = text("""
  SELECT u.kind = 'human' AND u.status = 'anonymized'
         AND NOT EXISTS (SELECT 1 FROM core.user_login_identifier l WHERE l.user_id = u.id)
         AND NOT EXISTS (SELECT 1 FROM core.user_credential c WHERE c.user_id = u.id)
         AND NOT EXISTS (SELECT 1 FROM core.tenant_membership m
                          WHERE m.user_id = u.id AND m.status <> 'removed') AS empty
    FROM core.app_user u WHERE u.id = :user""")
# نشست و کلید پیشین همان شناسه، اگر جایی مانده باشد، با دورهٔ امنیتی تازه بی‌اثر است
_RETURN = text("""
  UPDATE core.app_user u SET
         display_name = r.display_name, status = r.status, locale = r.locale, mfa_required = r.mfa_required,
         security_epoch = greatest(u.security_epoch, r.security_epoch) + 1,
         created_via = 'import', updated_at = now(), row_version = u.row_version + 1
    FROM jsonb_populate_record(CAST(NULL AS core.app_user), CAST(:line AS jsonb)) r WHERE u.id = r.id""")
_LOGINS = text("SELECT kind, value FROM core.user_login_identifier WHERE user_id = :user AND verified_at IS NOT NULL")
_LOGIN_OWNER = text(
    "SELECT user_id FROM core.user_login_identifier WHERE kind = :kind AND value = :value AND verified_at IS NOT NULL"
)


@dataclass(frozen=True, slots=True)
class _People:
    """جای هر شخص در مقصد. `conflicts` می‌تواند در هر دو گروه دیگر هم باشد."""

    fresh: frozenset[UUID]  # با همین بسته ساخته می‌شود
    returning: frozenset[UUID]  # ردیف بی‌نامش این‌جاست و با همین بسته پر می‌شود
    conflicts: frozenset[UUID]  # شناسهٔ ورودش مال شخص دیگری است، یا شخص موجود هیچ شناسهٔ مشترکی با بسته ندارد

    def is_from_here(self, user_id: UUID) -> bool:
        """شناسهٔ ورود و رمز این شخص از بسته می‌آید."""
        return user_id in self.fresh | self.returning and user_id not in self.conflicts


async def _place(conn: AsyncConnection, tenant_id: UUID, lines: Iterator[str]) -> _People:
    fresh: set[UUID] = set()
    returning: set[UUID] = set()
    conflicts: set[UUID] = set()
    for line in lines:
        entry = json.loads(line)
        user_id, user = UUID(entry["membership"]["user_id"]), entry["user"]
        _check(entry, str(user_id), str(tenant_id))
        logins = {(login["kind"], login["value"]) for login in entry["logins"]}
        known = (await conn.execute(_KNOWN, {"user": user_id})).one_or_none()
        if known is None:
            fresh.add(user_id)
        elif known.empty and user is not None and user["kind"] == "human":
            returning.add(user_id)
        else:
            # شناسهٔ شخص راز نیست؛ عضویت فعال کسی که فقط شناسه‌اش در بسته آمده نام و شمارهٔ او را به این کسب‌وکار نشان می‌داد
            here = {(row.kind, row.value) for row in await conn.execute(_LOGINS, {"user": user_id})}
            if _belongs(entry["membership"]) and not logins & here:
                conflicts.add(user_id)
            continue
        for kind, value in sorted(logins):
            if await conn.scalar(_LOGIN_OWNER, {"kind": kind, "value": value}) is not None:
                conflicts.add(user_id)
    return _People(frozenset(fresh), frozenset(returning), frozenset(conflicts))


def _belongs(membership: Mapping[str, Any]) -> bool:
    return membership["status"] in {"active", "suspended"}


def _check(entry: Mapping[str, Any], user_id: str, tenant_id: str) -> None:
    user, logins = entry["user"], entry["logins"]
    if user is None and (_belongs(entry["membership"]) or logins):
        raise HkxError("core.identity: a member or a login id has no person")
    if user is not None and user["id"] != user_id:
        raise HkxError("core.identity: a person does not match the membership")
    if user is not None and user["home_tenant_id"] not in {None, tenant_id}:
        raise HkxError("core.identity: a service account belongs to another tenant")
    if any(login["user_id"] != user_id for login in logins):
        raise HkxError("core.identity: a login id does not match the person")


def _returning(lines: Iterator[str], people: _People) -> Iterator[str]:
    for line in lines:
        user = json.loads(line)["user"]
        if user is not None and UUID(user["id"]) in people.returning:
            yield json.dumps(user, ensure_ascii=False)


def _new_people(lines: Iterator[str], people: _People) -> Iterator[str]:
    for line in lines:
        entry = json.loads(line)
        membership, user = entry["membership"], entry["user"]
        if UUID(membership["user_id"]) not in people.fresh:
            continue
        yield json.dumps((user or _nameless(membership)) | {"created_via": "import"}, ensure_ascii=False)


def _nameless(membership: Mapping[str, Any]) -> dict[str, Any]:
    """کاربری که هویتش با بسته نیامده ولی سند و سابقه به او ارجاع می‌دهد."""
    since = membership["created_at"]
    return {
        "id": membership["user_id"],
        "kind": "human",
        "home_tenant_id": None,
        "display_name": _REMOVED_NAME,
        "status": "anonymized",
        "locale": "fa-IR",
        "security_epoch": 1,
        "mfa_required": False,
        "created_at": since,
        "updated_at": since,
        "row_version": 1,
    }


def _new_logins(lines: Iterator[str], people: _People) -> Iterator[str]:
    for line in lines:
        entry = json.loads(line)
        if people.is_from_here(UUID(entry["membership"]["user_id"])):
            yield from (json.dumps(login, ensure_ascii=False) for login in entry["logins"])


def _memberships(lines: Iterator[str], people: _People) -> Iterator[str]:
    """کسی که شناسهٔ ورودش مال دیگری است فعال نمی‌شود تا مدیر او را دوباره دعوت کند: هیچ پیوند خودکاری نیست، تا داده به
    شخص اشتباه نرسد. دعوت باز هم با بسته نمی‌آید، پس دعوت‌شدهٔ مبدأ در مقصد حذف‌شده است."""
    for line in lines:
        membership = json.loads(line)["membership"]
        if _belongs(membership) and UUID(membership["user_id"]) in people.conflicts:
            membership |= {"status": "invited", "is_owner": False}
        elif membership["status"] == "invited":
            membership |= {"status": "removed", "is_owner": False}
        yield json.dumps(membership, ensure_ascii=False)


# ---------------------------------------------------------------- اعتبارنامهٔ اعضا

_HUMANS = text("""
  SELECT u.id FROM core.app_user u JOIN core.tenant_membership m ON m.user_id = u.id
   WHERE m.tenant_id = :tenant AND m.status IN ('active','suspended') AND u.kind = 'human' ORDER BY u.id""")
_CREDENTIAL = text("""
  SELECT c.password_hash, c.password_changed_at::text AS password_changed_at, c.must_change_password,
         c.totp_secret_enc, c.totp_enabled_at::text AS totp_enabled_at,
         (SELECT coalesce(jsonb_agg(to_jsonb(r) ORDER BY r.id), '[]'::jsonb)
            FROM core.user_recovery_code r WHERE r.user_id = c.user_id)::text AS recovery_codes,
         EXISTS (SELECT 1 FROM core.tenant_membership m
                  WHERE m.user_id = c.user_id AND m.tenant_id <> :tenant AND m.status <> 'removed') AS elsewhere
    FROM core.user_credential c WHERE c.user_id = :user""")
_NEW_CREDENTIAL = text("""
  INSERT INTO core.user_credential (user_id, password_hash, password_changed_at, must_change_password,
                                    totp_secret_enc, totp_key_ref, totp_enabled_at)
  VALUES (:user, :password_hash, CAST(CAST(:password_changed_at AS text) AS timestamptz), :must_change_password,
          :totp, :totp_key_ref, CAST(CAST(:totp_enabled_at AS text) AS timestamptz))""")


async def _credentials(ctx: ExportContext, people: Sequence[UUID]) -> AsyncIterator[Mapping[str, Any]]:
    """`people` عضوهای همان snapshot‌اند. هر شخص در تراکنش خودش و با هویت خودش خوانده می‌شود؛ RLS اعتبارنامه را به هیچ
    مستأجری نشان نمی‌دهد.

    رمز کسی که در کسب‌وکار دیگری هم عضو است نمی‌رود: گیرندهٔ این بسته نباید بتواند رمز او را روی رایانهٔ خودش حدس بزند.
    """
    request = f"export-{ctx.export_id}"
    for user_id in people:
        person = RequestContext(request_id=request, tenant=None, principal=Principal("user", user_id))
        async with unit_of_work(person, TxMode.READ) as uow:
            row = (await uow.session.execute(_CREDENTIAL, {"user": user_id, "tenant": ctx.tenant_id})).one_or_none()
        if row is None or row.elsewhere:
            continue
        totp = None
        if row.totp_secret_enc is not None:
            sealed = SealedBlob.load(row.totp_secret_enc)
            totp = (await service_runtime().keys().unseal(None, KeyPurpose.GENERIC, sealed, totp_place(user_id))).hex()
        yield {
            "user_id": user_id,
            "password_hash": row.password_hash,
            "password_changed_at": row.password_changed_at,
            "must_change_password": row.must_change_password,
            "totp": totp,
            "totp_enabled_at": row.totp_enabled_at,
            "recovery_codes": json.loads(row.recovery_codes),
        }


async def _restore(writer: ImportWriter, secrets: Sequence[Mapping[str, Any]], people: _People) -> None:
    codes = await writer.global_table("core", "user_recovery_code")
    for secret in secrets:
        user_id = UUID(secret["user_id"])
        if not people.is_from_here(user_id):
            continue  # رمز شخصی که از پیش این‌جاست هرگز عوض نمی‌شود
        if any(code["user_id"] != str(user_id) for code in secret["recovery_codes"]):
            raise HkxError("core.identity: a recovery code does not match the person")
        sealed = None
        if secret["totp"] is not None:
            opened = bytes.fromhex(secret["totp"])
            sealed = await service_runtime().keys().seal(None, KeyPurpose.GENERIC, opened, totp_place(user_id))
        values = {name: secret[name] for name in ("password_hash", "password_changed_at", "must_change_password")}
        await writer.conn.execute(
            _NEW_CREDENTIAL,
            values
            | {
                "user": user_id,
                "totp": sealed.dump() if sealed else None,
                "totp_key_ref": sealed.key_id if sealed else None,
                "totp_enabled_at": secret["totp_enabled_at"],
            },
        )
        lines = [json.dumps(code, ensure_ascii=False) for code in secret["recovery_codes"]]
        await writer.insert(codes, lines, columns=[c.name for c in codes.stored])
