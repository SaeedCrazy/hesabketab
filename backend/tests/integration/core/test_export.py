"""ساخت بستهٔ `.hkx`: کامل بودن، دور ماندن رازها و مستأجر دیگر، حافظهٔ محدود (INV-EXP-02، INV-TEN-07)."""

from __future__ import annotations

import gzip
import os
import tracemalloc
import zipfile
from base64 import b64decode
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from tests.support.attachments import PDF, once
from tests.support.audit import act
from tests.support.database import Database
from tests.support.exporting import (
    API_KEY_HASH,
    PIN_HASH,
    TOTP_SECRET,
    Business,
    Installation,
    after_the_snapshot,
    chain_is_whole,
    everything,
    seed_business,
)
from tests.support.identity import person
from tests.support.runtime import rows
from tests.support.tenancy import wired
from tests.support.tenants import SeedTenant, ctx_for

from hesabketab.core.api.attachments import AttachmentService
from hesabketab.core.api.export_import import HkxPackage
from hesabketab.core.api.webhooks import WebhookEndpointIn, WebhookService
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.http.errors import ErrorCode, ProblemError

pytestmark = pytest.mark.db


@pytest.fixture(autouse=True)
def _process(db_router: DbRouter) -> Iterator[None]:
    with wired():
        yield


def comparable(name: str, found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """پیوست در مقصد با کلید و ذخیره‌ساز همان‌جا نوشته می‌شود."""
    local = {"core.attachment": {"encryption_key_ref"}}.get(name, set())
    return [{k: v for k, v in row.items() if k not in local} for row in found]


def opened(path: Path) -> dict[str, bytes]:
    """هر پروندهٔ بسته، باز شده؛ بی هیچ کد محصول."""
    with zipfile.ZipFile(path) as archive:
        found = {name: archive.read(name) for name in archive.namelist()}
    return {name: gzip.decompress(body) if name.endswith(".gz") else body for name, body in found.items()}


@pytest.mark.inv("INV-EXP-02")
@pytest.mark.inv("INV-TEN-07")
@pytest.mark.inv("INV-OPS-04")
async def test_a_business_arrives_complete(
    shop: Business, home: Installation, away: Installation, tmp_path: Path
) -> None:
    """همهٔ ردیف‌ها، محتوای پیوست‌ها، جمع‌های کنترلی و زنجیرهٔ ممیزی در مقصد همان است که بود."""
    tenant, path, key = shop.tenant, tmp_path / "a.hkx", X25519PrivateKey.generate()
    source = everything(home.db, tenant.id)
    registered = rows(
        home.db,
        "SELECT schema_name || '.' || table_name AS t FROM core.export_table_registry"
        " WHERE module = 'core' AND mode <> 'skip'",
    )
    assert {row["t"] for row in registered} - source.keys() == set()  # `seed_business` هر جدول core را پر می‌کند
    built = await home.export(tenant, path, recipient=key)
    result = await away.import_(path, home.authority, unseal_with=key)
    assert (result.committed, result.secrets_restored, result.report.files) == (True, True, len(shop.files))
    assert result.report.conflicts == ()
    arrived = everything(away.db, tenant.id)
    assert arrived.keys() == source.keys()
    for name, there in source.items():
        assert comparable(name, arrived[name]) == comparable(name, there), name
    assert chain_is_whole(away.db, tenant.id) == len(source["core.audit_log"])
    second = await away.export(tenant, tmp_path / "b.hkx", recipient=key)
    assert second.manifest["control_totals"] == built.manifest["control_totals"]
    assert built.manifest["control_totals"]["core.audit_heads"][0]["last_seq"] == str(len(source["core.audit_log"]))
    contents = opened(tmp_path / "b.hkx")
    assert {contents[f"files/{file}"] for file in shop.files} == set(shop.files.values())
    [trace] = rows(away.db, "SELECT * FROM core.tenant_import WHERE tenant_id = %s", tenant.id)
    assert (trace["status"], trace["signing_key_id"]) == ("completed", built.kid)
    assert str(trace["source_export_id"]) == built.manifest["export_id"]


@pytest.mark.inv("INV-EXP-02")
async def test_a_package_has_no_secret_and_nothing_of_another_business(
    shop: Business, home: Installation, tenant_b: SeedTenant, tmp_path: Path
) -> None:
    """هر بایت بسته پس از باز شدن گشته می‌شود، نه فقط ستون‌هایی که می‌شناسیم."""
    neighbour = await seed_business(home, tenant_b)
    hashes = rows(
        home.db,
        "SELECT c.password_hash AS a, encode(r.code_hash, 'hex') AS b, encode(c.totp_secret_enc, 'hex') AS c"
        " FROM core.user_credential c JOIN core.user_recovery_code r USING (user_id) WHERE c.user_id = %s",
        shop.staff.user_id,
    )
    sealed = rows(
        home.db,
        "SELECT encode(secret_sealed, 'hex') AS s FROM core.webhook_endpoint WHERE tenant_id = %s",
        shop.tenant.id,
    )
    refs = rows(home.db, "SELECT encryption_key_ref AS s FROM core.attachment WHERE tenant_id = %s", shop.tenant.id)
    secrets = [
        PIN_HASH.encode(), API_KEY_HASH, API_KEY_HASH.hex().encode(), TOTP_SECRET, TOTP_SECRET.hex().encode(),
        shop.webhook_secret.encode(), b64decode(shop.webhook_secret.removeprefix("whsec_")),
        *(value.encode() for row in (*hashes, *sealed, *refs) for value in row.values()),
    ]  # fmt: skip
    others = [
        str(tenant_b.id), tenant_b.ref.slug, str(tenant_b.owner.user_id), str(tenant_b.company_id),
        str(neighbour.staff.user_id), neighbour.staff.phone, *(str(f) for f in neighbour.files),
    ]  # fmt: skip
    plain, sealed_for = tmp_path / "plain.hkx", tmp_path / "sealed.hkx"
    key = X25519PrivateKey.generate()
    await home.export(shop.tenant, plain)
    await home.export(shop.tenant, sealed_for, recipient=key)
    for path in (plain, sealed_for):
        for name, body in opened(path).items():
            for secret in secrets:
                assert secret not in body, name
            for other in others:
                assert other.encode() not in body, name
            for sign in (b"PRIVATE KEY", key.private_bytes_raw(), key.private_bytes_raw().hex().encode()):
                assert sign not in body
    assert "secrets.enc" not in opened(plain)
    with sealed_for.open("rb") as source, HkxPackage(source, home.authority.keyring()) as package:
        found = str(package.secrets(key))  # همان رازها فقط با کلید گیرنده باز می‌شود
    for secret in (PIN_HASH, API_KEY_HASH.hex(), TOTP_SECRET.hex(), hashes[0]["a"]):
        assert secret in found
    for table in ("core.member_pin", "core.api_key", "core.webhook_endpoint"):
        info = next(t for t in package.manifest.tables if t.name == table)
        assert info.withheld


async def test_people_leave_only_as_members(shop: Business, home: Installation, tmp_path: Path) -> None:
    """نام و شمارهٔ عضو حذف‌شده با بسته نمی‌رود؛ خود عضویت می‌رود، چون سندها به آن ارجاع دارند."""
    path = tmp_path / "a.hkx"
    await home.export(shop.tenant, path)
    members = opened(path)["hooks/core.identity.jsonl.gz"].decode()
    assert str(shop.gone.user_id) in members
    assert shop.gone.phone not in members
    assert "کاربر پیشین" not in members
    assert shop.staff.phone in members


async def test_the_password_of_a_person_with_two_businesses_stays(
    shop: Business, home: Installation, tenant_b: SeedTenant, tmp_path: Path
) -> None:
    """گیرندهٔ بسته نباید بتواند رمز کسی را حدس بزند که در کسب‌وکار دیگری هم وارد می‌شود."""
    both = person(home.db, shop.tenant, "مشترک")
    with home.db.admin() as conn:
        conn.execute(
            "INSERT INTO core.tenant_membership (tenant_id, user_id, status, joined_at)"
            " VALUES (%s, %s, 'active', now())",
            (tenant_b.id, both.user_id),
        )
    key, path = X25519PrivateKey.generate(), tmp_path / "a.hkx"
    await home.export(shop.tenant, path, recipient=key)
    with path.open("rb") as source, HkxPackage(source, home.authority.keyring()) as package:
        people = {str(entry["user_id"]) for entry in package.secrets(key)["core.identity"]}
    assert str(shop.staff.user_id) in people
    assert str(both.user_id) not in people


async def test_a_table_of_an_unfinished_module_stops_the_export(
    home: Installation, tenant_a: SeedTenant, tmp_path: Path
) -> None:
    """جدولی که قلاب ماژولش هنوز نیامده بی‌صدا از بسته جا نمی‌ماند. مستأجری که در آن ردیف ندارد معطل نمی‌شود."""
    path = tmp_path / "a.hkx"
    await home.export(tenant_a, path)
    with home.db.admin() as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute(
            "INSERT INTO assistant.tenant_provider (tenant_id, display_name, operator, data_location, base_url, model,"
            " auth_header, created_by) VALUES (%s, 'نمونه', 'شرکت نمونه', 'iran', 'https://assistant.example.com',"
            " 'local', 'none', %s)",
            (tenant_a.id, tenant_a.owner.user_id),
        )
    before = os.listdir(tmp_path)
    with pytest.raises(ProblemError) as error:
        await home.export(tenant_a, tmp_path / "b.hkx")
    assert error.value.code is ErrorCode.INTERNAL_EXPORT_HOOK_MISSING
    assert os.listdir(tmp_path) == before


async def test_a_lost_or_damaged_attachment_stops_the_export(
    shop: Business, home: Installation, tmp_path: Path
) -> None:
    """بستهٔ بی یک پیوست ساخته نمی‌شود: مشتری گمان می‌کرد همه‌چیز را دارد."""
    for name in ("cut", "gone"):
        victim = home.objects(shop.tenant.id)[0]
        if name == "cut":
            os.truncate(victim, os.stat(victim).st_size - 20)
        else:
            os.unlink(victim)
        with pytest.raises(ProblemError) as error:
            await home.export(shop.tenant, tmp_path / f"{name}.hkx")
        assert error.value.code is ErrorCode.INTERNAL_EXPORT_FILE_UNREADABLE
        assert not (tmp_path / f"{name}.hkx").exists()


@pytest.mark.inv("INV-EXP-02")
async def test_a_secret_that_is_made_during_the_export_does_not_spoil_the_package(
    shop: Business, home: Installation, away: Installation, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """رازها از همان snapshot ردیف‌ها هستند: کلید، PIN، webhook و عضوی که پس از آن آمده در بسته نیست، نه نیمه‌کاره."""
    tenant = shop.tenant

    async def meanwhile() -> None:
        late = person(home.db, tenant, "دیررسیده")
        async with unit_of_work(ctx_for(tenant.owner), TxMode.WRITE) as uow:
            hook = WebhookEndpointIn(url="https://late.example.com/in", event_types=["core.attachment.scanned"])
            await WebhookService().create_endpoint(uow, hook)
        prefix = "hk_test_" + late.user_id.hex[-16:].translate(str.maketrans("0123456789", "ghijklmnop"))
        with home.db.admin() as conn:
            conn.execute(
                "INSERT INTO core.api_key (tenant_id, user_id, name, prefix, secret_hash, expires_at, created_by)"
                " VALUES (%s, %s, 'دیررسیده', %s, %s, now() + interval '30 days', %s)",
                (
                    tenant.id,
                    tenant.owner.user_id,
                    prefix,
                    os.urandom(32),
                    tenant.owner.user_id,
                ),
            )
            conn.execute(
                "INSERT INTO core.member_pin (tenant_id, membership_id, pin_hash) VALUES (%s, %s, %s)",
                (tenant.id, late.membership_id, PIN_HASH),
            )

    source = everything(home.db, tenant.id)
    after_the_snapshot(monkeypatch, meanwhile)
    key, path = X25519PrivateKey.generate(), tmp_path / "a.hkx"
    await home.export(tenant, path, recipient=key)
    assert (await away.import_(path, home.authority, unseal_with=key)).secrets_restored
    arrived = everything(away.db, tenant.id)
    for table in ("core.api_key", "core.member_pin", "core.webhook_endpoint", "core.tenant_membership"):
        assert arrived[table] == source[table], table


async def test_a_file_that_is_deleted_during_the_export_is_not_called_damaged(
    shop: Business, home: Installation, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """پیوست حذف‌شده خطای همیشگی نیست؛ snapshot تازه آن را ندارد."""

    async def delete() -> None:
        async with unit_of_work(ctx_for(shop.tenant.owner), TxMode.WRITE) as uow:
            await AttachmentService().delete(uow, extra.id, extra.row_version)

    async with home.serving(), unit_of_work(ctx_for(shop.tenant.owner), TxMode.WRITE) as uow:
        extra = await AttachmentService().upload(uow, stream=once(PDF + b" extra"), file_name="extra.pdf")
    after_the_snapshot(monkeypatch, delete)
    with pytest.raises(ProblemError) as error:
        await home.export(shop.tenant, tmp_path / "a.hkx")
    assert error.value.code is ErrorCode.EXPORT_SOURCE_CHANGED
    built = await home.export(shop.tenant, tmp_path / "b.hkx")
    [info] = [h for h in built.manifest["hooks"] if h["name"] == "core.attachment"]
    assert info["files"] == len(shop.files)


@pytest.mark.serial
async def test_a_big_business_is_exported_without_holding_it_in_memory(
    home: Installation, away: Installation, tenant_a: SeedTenant, tmp_path: Path
) -> None:
    """بیش از ۱۰۰ مگابایت ردیف. حافظهٔ صادرکننده و درون‌ریز به اندازهٔ یک دسته است، نه به اندازهٔ کسب‌وکار."""
    fill_notifications(home.db, tenant_a, 60_000)
    await act(tenant_a, "core.test.one")
    path = tmp_path / "big.hkx"
    tracemalloc.start()
    built = await home.export(tenant_a, path)
    exported = tracemalloc.get_traced_memory()[1]
    tracemalloc.reset_peak()
    result = await away.import_(path, home.authority)
    imported = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    [info] = [t for t in built.manifest["tables"] if t["table"] == "notification"]
    assert (info["rows"], result.report.rows["core.notification"]) == (60_000, 60_000)
    assert info["bytes"] > 100 << 20
    assert exported < 24 << 20, f"{exported >> 20} MiB"
    assert imported < 32 << 20, f"{imported >> 20} MiB"


def fill_notifications(db: Database, tenant: SeedTenant, count: int) -> None:
    with db.admin() as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute(
            "INSERT INTO core.notification (tenant_id, recipient_user_id, category, channel, template_code, locale,"
            " params, rendered_body, status, sent_at) SELECT %s, %s, 'core.system', 'in_app', 'core.test_sms', 'fa-IR',"
            " '{}', repeat(md5(n::text), 36) || n, 'sent', now() FROM generate_series(1, %s) n",
            (tenant.id, tenant.owner.user_id, count),
        )
