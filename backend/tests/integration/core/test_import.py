"""درون‌ریزی `.hkx` (INV-EXP-02، 03): بستهٔ نادرست رد می‌شود و هیچ ردیفی به جا نمی‌ماند؛ شخص موجود دست نمی‌خورد."""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from tests.support import tenants
from tests.support.database import Database
from tests.support.exporting import PIN_HASH, TOTP_SECRET, Business, Draft, Installation, everything, resign
from tests.support.runtime import rows
from tests.support.signing import Authority, rezip
from tests.support.tenancy import wired
from tests.support.tenants import SeedTenant, fake_mobile

from hesabketab.core.domain.hkx import HkxError
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.security.keys import KeyPurpose, SealAad, SealedBlob
from hesabketab.kernel.security.local_keys import key_manager_for
from hesabketab.kernel.security.signing import Refusal, SigningPurpose, UntrustedDocumentError

pytestmark = [pytest.mark.db, pytest.mark.inv("INV-EXP-02"), pytest.mark.inv("INV-EXP-03")]
BRANCH, COMPANY = "data/core.branch.jsonl.gz", "data/core.company.jsonl.gz"
IDENTITY = "hooks/core.identity.jsonl.gz"


@pytest.fixture(autouse=True)
def _process(db_router: DbRouter) -> Iterator[None]:
    with wired():
        yield


@pytest.fixture
async def package(shop: Business, home: Installation, tmp_path: Path) -> Path:
    path = tmp_path / "a.hkx"
    await home.export(shop.tenant, path)
    return path


def nothing_of(away: Installation, tenant: SeedTenant) -> None:
    """نه ردیفی، نه شخصی، نه پرونده‌ای."""
    assert everything(away.db, tenant.id) == {}
    assert rows(away.db, "SELECT 1 FROM core.tenant WHERE id = %s", tenant.id) == []
    assert rows(away.db, "SELECT 1 FROM core.tenant_import") == []
    assert rows(away.db, "SELECT 1 FROM core.app_user WHERE id = %s", tenant.owner.user_id) == []
    assert away.objects(tenant.id) == []


# ---------------------------------------------------------------- اجرای آزمایشی و راز


async def test_a_check_proves_everything_and_leaves_nothing(
    package: Path, shop: Business, home: Installation, away: Installation
) -> None:
    result = await away.import_(package, home.authority, check=True)
    assert (result.committed, result.report.files) == (False, len(shop.files))
    assert result.report.rows["core.company"] == 1
    nothing_of(away, shop.tenant)
    assert (await away.import_(package, home.authority)).committed


async def test_without_secrets_nobody_enters_with_an_old_key(
    package: Path, shop: Business, home: Installation, away: Installation
) -> None:
    """راز نیامده هرگز «خالی» خوانده نمی‌شود: رمز، PIN، کلید API و webhook هیچ‌کدام در مقصد کار نمی‌کند."""
    result = await away.import_(package, home.authority)
    assert not result.secrets_restored
    tenant, db = shop.tenant, away.db
    assert rows(db, "SELECT 1 FROM core.user_credential") == []  # ورود با کد پیامکی و ساختن رمز تازه
    assert rows(db, "SELECT 1 FROM core.user_recovery_code") == []
    [key] = rows(db, "SELECT * FROM core.api_key WHERE tenant_id = %s", tenant.id)
    [source] = rows(home.db, "SELECT * FROM core.api_key WHERE tenant_id = %s", tenant.id)
    assert key["revoked_at"] is not None
    assert key["secret_hash"] != source["secret_hash"]
    [pin] = rows(db, "SELECT * FROM core.member_pin WHERE tenant_id = %s", tenant.id)
    assert pin["pin_hash"] != PIN_HASH
    [hook] = rows(db, "SELECT * FROM core.webhook_endpoint WHERE tenant_id = %s", tenant.id)
    assert hook["status"] == "disabled"


async def test_secrets_are_sealed_again_for_the_new_place(
    shop: Business, home: Installation, away: Installation, tmp_path: Path
) -> None:
    """کلید اصلی دو نصب یکی نیست؛ راز با کلید مقصد باز می‌شود و همان است که بود."""
    key, path = X25519PrivateKey.generate(), tmp_path / "s.hkx"
    await home.export(shop.tenant, path, recipient=key)
    stranger = X25519PrivateKey.generate()
    with pytest.raises(HkxError, match="another recipient key"):
        await away.import_(path, home.authority, unseal_with=stranger)
    nothing_of(away, shop.tenant)
    assert (await away.import_(path, home.authority, unseal_with=key)).secrets_restored
    [row] = rows(away.db, "SELECT * FROM core.user_credential WHERE user_id = %s", shop.staff.user_id)
    place = SealAad(None, "core.user_credential", shop.staff.user_id, "totp_secret_enc")
    blob = SealedBlob.load(row["totp_secret_enc"])
    assert await key_manager_for(away.settings).unseal(None, KeyPurpose.GENERIC, blob, place) == TOTP_SECRET
    [api_key] = rows(away.db, "SELECT revoked_at FROM core.api_key WHERE tenant_id = %s", shop.tenant.id)
    assert api_key["revoked_at"] is None


# ---------------------------------------------------------------- بستهٔ دست‌خورده


async def test_a_changed_byte_is_refused_before_the_content_is_read(
    package: Path, shop: Business, home: Installation, away: Installation, tmp_path: Path
) -> None:
    blob = await asyncio.to_thread(package.read_bytes)
    with zipfile.ZipFile(package) as archive:
        manifest, rows_ = archive.read("manifest.json"), archive.read(BRANCH)
    changes: dict[str, dict[str, bytes | None]] = {
        "a row": {BRANCH: rows_[:-9] + bytes([rows_[-9] ^ 1]) + rows_[-8:]},
        "the manifest": {"manifest.json": manifest.replace(b'"rows":1,', b'"rows":2,', 1)},
        "no signature": {"manifest.sig": None},
        "a missing file": {COMPANY: None},
        "an extra file": {"data/core.extra.jsonl.gz": b"x"},
        "a path outside": {"../evil": b"x"},
        "an absolute path": {"/etc/evil": b"x"},
    }
    for name, change in changes.items():
        broken = tmp_path / "broken.hkx"
        broken.write_bytes(rezip(blob, change))
        try:
            await away.import_(broken, home.authority)
        except UntrustedDocumentError:
            continue
        pytest.fail(f"{name}: accepted")
    nothing_of(away, shop.tenant)


async def test_only_a_known_export_key_is_trusted(
    package: Path, shop: Business, home: Installation, away: Installation, tmp_path: Path
) -> None:
    """کلید ناشناس، کلید هدف دیگر و کلید باطل‌شده."""
    with pytest.raises(UntrustedDocumentError):
        await away.import_(package, Authority())
    path = tmp_path / "wrong.hkx"
    resign(package, path, home.authority, lambda _: None, online=home.authority.online[SigningPurpose.RULES])
    with pytest.raises(UntrustedDocumentError) as error:
        await away.import_(path, home.authority)
    assert error.value.reason in {Refusal.WRONG_PURPOSE, Refusal.UNKNOWN_KEY}
    nothing_of(away, shop.tenant)


def _drop_a_row(draft: Draft) -> None:
    draft.replace_lines("data/core.audit_log.jsonl.gz", draft.lines("data/core.audit_log.jsonl.gz")[:-1])


def _change_an_audit_row(draft: Draft) -> None:
    found = draft.lines("data/core.audit_log.jsonl.gz")
    found[0]["action"] = "core.test.other"
    draft.replace_lines("data/core.audit_log.jsonl.gz", found)


def _wrong_count(draft: Draft) -> None:
    draft.replace_lines(BRANCH, draft.lines(BRANCH) * 2, honest=False)


def _other_tenant(draft: Draft) -> None:
    [row] = draft.lines(BRANCH)
    draft.replace_lines(BRANCH, [row, row | {"id": str(uuid4()), "code": "x2", "tenant_id": str(uuid4())}])


def _lost_parent(draft: Draft) -> None:
    [row] = draft.lines(BRANCH)
    draft.replace_lines(BRANCH, [row, row | {"id": str(uuid4()), "code": "x2", "company_id": str(uuid4())}])


def _unknown_column(draft: Draft) -> None:
    [row] = draft.lines(BRANCH)
    draft.replace_lines(BRANCH, [row | {"surprise": 1}])


def _missing_column(draft: Draft) -> None:
    [row] = draft.lines(BRANCH)
    draft.replace_lines(BRANCH, [{k: v for k, v in row.items() if k != "code"}])


def _impossible_value(draft: Draft) -> None:
    [row] = draft.lines(BRANCH)
    draft.replace_lines(BRANCH, [row | {"is_active": None}])


def _broken_json(draft: Draft) -> None:
    body = b'{"tenant_id": \n'
    draft.raw[BRANCH] = gzip.compress(body)
    info = next(t for t in draft.manifest["tables"] if t["file"] == BRANCH)
    info |= {"rows": 1, "bytes": len(body)}


def _missing_table(draft: Draft) -> None:
    draft.manifest["tables"] = [t for t in draft.manifest["tables"] if t["file"] != BRANCH]
    del draft.raw[BRANCH]


def _missing_file(draft: Draft) -> None:
    del draft.raw[BRANCH]


def _other_name(draft: Draft) -> None:
    info = next(t for t in draft.manifest["tables"] if t["file"] == BRANCH)
    info["file"] = COMPANY


def _wrong_total(draft: Draft) -> None:
    draft.manifest["control_totals"]["core.audit_heads"][0]["last_seq"] = "999"


def _missing_total(draft: Draft) -> None:
    del draft.manifest["control_totals"]["core.audit_heads"]


def _attachment_swapped(draft: Draft) -> None:
    """محتوای پیوست و فهرستش هر دو عوض شده‌اند، ولی ردیف پیوست hash پیشین را دارد."""
    index = [json.loads(line) for line in draft.raw["files/index.jsonl"].splitlines()]
    body = b"another file"
    before = index[0]["bytes"]
    index[0] |= {"bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()}
    draft.raw[index[0]["path"]] = body
    draft.raw["files/index.jsonl"] = b"".join(json.dumps(e, separators=(",", ":")).encode() + b"\n" for e in index)
    info = next(h for h in draft.manifest["hooks"] if h["name"] == "core.attachment")
    info["file_bytes"] += len(body) - before


def _newer_structure(draft: Draft) -> None:
    draft.manifest["generator"]["schema_version"] = "alembic:9999"


def _unknown_part(draft: Draft) -> None:
    draft.manifest["new_field"] = True


def _newer_format(draft: Draft) -> None:
    draft.manifest["format"] = "hkx/2"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (_drop_a_row, "core.audit"),
        (_change_an_audit_row, "core.audit"),
        (_wrong_count, "bytes of the manifest"),
        (_other_tenant, "1 rows belong to another tenant"),
        (_lost_parent, "dangling_fk"),
        (_unknown_column, "do not have the columns"),
        (_missing_column, "do not have the columns"),
        (_impossible_value, "SQLSTATE 23502"),
        (_broken_json, "SQLSTATE 22P02"),
        (_missing_table, "core.branch"),
        (_missing_file, "missing from the package"),
        (_other_name, "names another file"),
        (_wrong_total, "core.audit_heads"),
        (_missing_total, "core.audit_heads"),
        (_attachment_swapped, "core.attachment"),
        (_newer_structure, "database structure 9999"),
        (_unknown_part, "new_field"),
        (_newer_format, "format"),
    ],
)
async def test_a_signed_package_with_wrong_content_is_refused(
    change: Callable[[Draft], None], message: str,
    package: Path, shop: Business, home: Installation, away: Installation, tmp_path: Path,
) -> None:  # fmt: skip
    """امضا فقط سازنده را ثابت می‌کند؛ درستی محتوا جدا سنجیده می‌شود و مرحلهٔ آخر هم مرحلهٔ نخست را برمی‌گرداند."""
    path = resign(package, tmp_path / "wrong.hkx", home.authority, change)
    with pytest.raises((HkxError, UntrustedDocumentError)) as error:
        await away.import_(path, home.authority)
    assert message in str(error.value)
    assert "شعبه" not in str(error.value)  # هیچ مقداری از ردیف‌ها در پیام نیست
    nothing_of(away, shop.tenant)


# ---------------------------------------------------------------- مقصد خالی نیست


async def test_a_tenant_is_never_overwritten(
    package: Path, shop: Business, home: Installation, away: Installation
) -> None:
    await away.import_(package, home.authority)
    before = everything(away.db, shop.tenant.id)
    with pytest.raises(HkxError, match="already exists"):
        await away.import_(package, home.authority)
    assert everything(away.db, shop.tenant.id) == before


async def test_a_taken_slug_is_refused(package: Path, shop: Business, home: Installation, away: Installation) -> None:
    other = tenants.provision(away.db, "x")
    with away.db.admin() as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute("UPDATE core.tenant SET slug = %s WHERE id = %s", (shop.tenant.ref.slug, other.id))
    with pytest.raises(HkxError, match="belongs to another tenant"):
        await away.import_(package, home.authority)
    nothing_of(away, shop.tenant)


def existing_person(db: Database, user_id: Any, phone: str, name: str, *, verified: bool = True) -> None:
    with db.admin() as conn:
        conn.execute("INSERT INTO core.app_user (id, display_name) VALUES (%s, %s)", (user_id, name))
        conn.execute(
            "INSERT INTO core.user_credential (user_id, password_hash, password_changed_at) VALUES (%s, %s, now())",
            (user_id, PIN_HASH),
        )
        conn.execute(
            "INSERT INTO core.user_login_identifier (user_id, kind, value, verified_at)"
            " VALUES (%s, 'phone', %s, CASE WHEN %s THEN now() END)",
            (user_id, phone, verified),
        )


async def test_a_person_who_is_here_already_is_not_changed(
    package: Path, shop: Business, home: Installation, away: Installation
) -> None:
    """همان شخص با همان شمارهٔ تأییدشده: عضویت به او می‌رسد ولی نام و رمزش همان می‌ماند."""
    existing_person(away.db, shop.staff.user_id, shop.staff.phone, "نام این‌جا")
    result = await away.import_(package, home.authority)
    assert result.report.conflicts == ()
    [user] = rows(away.db, "SELECT * FROM core.app_user WHERE id = %s", shop.staff.user_id)
    [credential] = rows(away.db, "SELECT * FROM core.user_credential WHERE user_id = %s", shop.staff.user_id)
    assert (user["display_name"], credential["password_hash"]) == ("نام این‌جا", PIN_HASH)
    [member] = rows(
        away.db, "SELECT status FROM core.tenant_membership WHERE tenant_id = %s AND user_id = %s",
        shop.tenant.id, shop.staff.user_id,
    )  # fmt: skip
    assert member["status"] == "active"


@pytest.mark.parametrize("known", ["same id, another number", "same number, another id", "same id, unproven number"])
async def test_a_person_who_may_be_someone_else_waits_for_an_invitation(
    known: str, package: Path, shop: Business, home: Installation, away: Installation
) -> None:
    """شناسه یا شمارهٔ یکسان به تنهایی ثابت نمی‌کند همان آدم است؛ بسته نمی‌تواند کسی را به حساب دیگری وصل کند."""
    if known == "same number, another id":
        existing_person(away.db, uuid4(), shop.staff.phone, "دیگری")
    elif known == "same id, another number":
        existing_person(away.db, shop.staff.user_id, fake_mobile(), "دیگری")
    else:
        existing_person(away.db, shop.staff.user_id, shop.staff.phone, "دیگری", verified=False)
    result = await away.import_(package, home.authority)
    assert [c.subject for c in result.report.conflicts] == [shop.staff.user_id]
    members = rows(away.db, "SELECT * FROM core.tenant_membership WHERE tenant_id = %s", shop.tenant.id)
    entering = {m["user_id"] for m in members if m["status"] == "active"}
    assert shop.tenant.owner.user_id in entering
    assert shop.staff.user_id not in entering
    assert len(rows(away.db, "SELECT 1 FROM core.app_user WHERE display_name = 'دیگری'")) == 1


def _member(draft: Draft, shop: Business) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    lines = draft.lines(IDENTITY)
    return lines, next(line for line in lines if line["membership"]["user_id"] == str(shop.staff.user_id))


@pytest.mark.parametrize("status", ["active", "suspended"])
async def test_a_member_without_a_person_is_refused(
    status: str, package: Path, shop: Business, home: Installation, away: Installation, tmp_path: Path
) -> None:
    """بستهٔ دست‌ساز نمی‌تواند با شناسهٔ یک نفر دیگر و بی نام و شماره، او را عضو این کسب‌وکار کند."""
    neighbour = tenants.provision(away.db, "n").owner.user_id

    def change(draft: Draft) -> None:
        lines, member = _member(draft, shop)
        other = member["membership"] | {"id": str(uuid4()), "user_id": str(neighbour), "status": status}
        draft.replace_lines(IDENTITY, [*lines, {"membership": other, "user": None, "logins": []}])

    path = resign(package, tmp_path / "wrong.hkx", home.authority, change)
    with pytest.raises(HkxError, match="has no person"):
        await away.import_(path, home.authority)
    nothing_of(away, shop.tenant)


async def test_a_former_member_who_lives_here_stays_a_former_member(
    package: Path, shop: Business, home: Installation, away: Installation
) -> None:
    existing_person(away.db, shop.gone.user_id, fake_mobile(), "این‌جا")
    assert (await away.import_(package, home.authority)).report.conflicts == ()
    membership = "SELECT status FROM core.tenant_membership WHERE tenant_id = %s AND user_id = %s"
    assert rows(away.db, membership, shop.tenant.id, shop.gone.user_id) == [{"status": "removed"}]
    assert rows(away.db, "SELECT display_name FROM core.app_user WHERE id = %s", shop.gone.user_id) == [
        {"display_name": "این‌جا"}
    ]


def purge(db: Database, tenant: SeedTenant) -> None:
    """پایان نگهداری: همان تابع ابزار نگهداری، با نقش خودش."""
    with db.connect("hk_migrator") as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute("SELECT core.purge_tenant(%s, %s)", (tenant.id, tenant.ref.slug))


@pytest.mark.parametrize("sealed", [False, True])
async def test_a_business_that_was_purged_comes_back_with_its_people(
    sealed: bool, shop: Business, home: Installation, away: Installation, tmp_path: Path
) -> None:
    """پاک‌سازی از هر شخص فقط یک ردیف بی‌نام می‌گذارد. مشتری‌ای که با بستهٔ خودش برمی‌گردد باید دوباره وارد شود."""
    key, path, tenant = X25519PrivateKey.generate() if sealed else None, tmp_path / "a.hkx", shop.tenant
    await home.export(tenant, path, recipient=key)
    await away.import_(path, home.authority, unseal_with=key)
    people = "SELECT id, display_name, locale FROM core.app_user WHERE status = 'active' ORDER BY id"
    logins = "SELECT user_id, kind, value FROM core.user_login_identifier ORDER BY 1, 2, 3"
    secrets = "SELECT user_id, password_hash FROM core.user_credential ORDER BY 1"
    before = [rows(away.db, sql) for sql in (people, logins, secrets)]
    epoch = "SELECT security_epoch AS n FROM core.app_user WHERE id = %s"
    [old] = rows(away.db, epoch, tenant.owner.user_id)
    purge(away.db, tenant)
    assert rows(away.db, logins) == []
    result = await away.import_(path, home.authority, unseal_with=key)
    assert (result.committed, result.report.conflicts) == (True, ())
    assert [rows(away.db, sql) for sql in (people, logins, secrets)] == before
    assert bool(before[2]) is sealed
    [new] = rows(away.db, epoch, tenant.owner.user_id)
    assert new["n"] > old["n"]  # نشست و کلید پیشین همان شخص زنده نمی‌شود


@pytest.mark.parametrize("trace", ["a login id", "a password", "a membership", "a service account"])
async def test_an_anonymous_row_that_is_still_somebody_is_not_filled(
    trace: str, package: Path, shop: Business, home: Installation, away: Installation
) -> None:
    neighbour, user_id = tenants.provision(away.db, "n"), shop.staff.user_id
    with away.db.admin() as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute(
            "INSERT INTO core.app_user (id, display_name, status, kind, home_tenant_id)"
            " VALUES (%s, 'بی‌نام', 'anonymized', %s, %s)",
            (user_id, "service" if trace == "a service account" else "human",
             neighbour.id if trace == "a service account" else None),
        )  # fmt: skip
        if trace == "a login id":
            conn.execute(
                "INSERT INTO core.user_login_identifier (user_id, kind, value) VALUES (%s, 'phone', %s)",
                (user_id, fake_mobile()),
            )
        elif trace == "a password":
            conn.execute("INSERT INTO core.user_credential (user_id) VALUES (%s)", (user_id,))
        elif trace == "a membership":
            conn.execute(
                "INSERT INTO core.tenant_membership (tenant_id, user_id, status) VALUES (%s, %s, 'invited')",
                (neighbour.id, user_id),
            )
    result = await away.import_(package, home.authority)
    assert [c.subject for c in result.report.conflicts] == [user_id]
    assert rows(away.db, "SELECT display_name FROM core.app_user WHERE id = %s", user_id) == [{"display_name": "بی‌نام"}]
