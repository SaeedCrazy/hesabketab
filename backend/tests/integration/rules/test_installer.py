"""نصب بستهٔ قواعد روی پایگاه دادهٔ واقعی با نقش `hk_migrator` (INV-RUL-02، ۰۳، ۰۶، ۰۷، ۰۸، ۱۰)."""

from __future__ import annotations

import asyncio
import json
import zipfile
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine
from tests.support.concurrency import failures, race
from tests.support.database import Database
from tests.support.rules import PAYLOAD, READY, ROOTS_FILE, Publisher, content, irr, lookup, ready, ring_of, rule
from tests.support.runtime import rows
from tests.support.signing import rezip

from hesabketab.app import modules_for
from hesabketab.kernel.modules import Plane, Role
from hesabketab.kernel.security.signing import Refusal, SigningPurpose, UntrustedDocumentError
from hesabketab.registry import wire
from hesabketab.rules.api.installer import PackageRefusal, PackageRefusedError, RulePackageInstaller
from hesabketab.rules.domain.golden import UnknownCalculatorError
from hesabketab.rules.domain.values import CONFIDENCE

pytestmark = [pytest.mark.db, pytest.mark.fresh_db]
WAGE = "payroll.wage.min_daily"


def wages(amount: str = "1000000", **changes: Any) -> dict[str, Any]:
    return content(**({"values": [rule(WAGE, irr(amount))]} | changes))


def packages(db: Database) -> dict[int, str]:
    return {row["seq"]: row["status"] for row in rows(db, "SELECT seq, status FROM rules.package ORDER BY seq")}


def refusal(caught: pytest.ExceptionInfo[PackageRefusedError]) -> PackageRefusal:
    return caught.value.reason


# ---------------------------------------------------------------- امضا، پیش از هر خواندن محتوا


@pytest.mark.inv("INV-OPS-07")
def test_the_signature_is_checked_before_the_content_is_read(publisher: Publisher) -> None:
    broken = b'{"format": "hkrules/1", "broken'
    with pytest.raises(PackageRefusedError) as caught:
        publisher.installer().verify(publisher.package(broken))
    assert refusal(caught) is PackageRefusal.MALFORMED  # امضا درست است، پس متن خوانده شد
    signed = publisher.package(wages())
    with pytest.raises(UntrustedDocumentError) as tampered:  # همان متن خراب، این بار بی امضای درست
        publisher.installer().verify(rezip(signed, {PAYLOAD: broken}))
    assert tampered.value.reason is Refusal.CONTENT_MISMATCH


@pytest.mark.inv("INV-OPS-07")
def test_a_package_signed_by_one_root_only_is_refused(publisher: Publisher) -> None:
    authority = publisher.authority
    document = authority.document(1)
    alone = authority.signatures(document, ["dev-root-1"])
    blob = rezip(publisher.package(wages()), {"keyring.json": document, "keyring.sig": alone})
    with pytest.raises(UntrustedDocumentError) as caught:
        publisher.installer().verify(blob)
    assert caught.value.reason is Refusal.TOO_FEW_ROOTS
    assert publisher.store.load() is None


def test_a_stranger_cannot_bring_his_own_roots(publisher: Publisher, tmp_path: Path) -> None:
    stranger = Publisher(tmp_path / "stranger")
    with pytest.raises(UntrustedDocumentError):
        publisher.installer().verify(stranger.package(wages()))


@pytest.mark.inv("INV-OPS-07")
def test_the_newest_keyring_is_kept_and_an_older_one_is_refused(publisher: Publisher) -> None:
    old = publisher.package(wages())
    publisher.installer().verify(old)
    kid = next(k.kid for k in publisher.authority.online.values() if k.purpose == "rules")
    publisher.ring = ring_of(publisher.authority, 2, revoked=[kid])
    newer = ring_of(publisher.authority, 3)
    publisher.installer().verify(publisher.package(wages(), keyring=newer))
    assert (kept := publisher.store.load()) is not None
    assert kept.version == 3
    with pytest.raises(UntrustedDocumentError) as caught:
        publisher.installer().verify(old)
    assert caught.value.reason is Refusal.ROLLBACK
    fourth = ring_of(publisher.authority, 4, revoked=[kid])
    with pytest.raises(UntrustedDocumentError) as revoked:
        publisher.installer().verify(publisher.package(wages(), keyring=fourth))
    assert revoked.value.reason is Refusal.REVOKED


def test_a_key_of_another_purpose_cannot_sign_rules(publisher: Publisher) -> None:
    other = next(p for p in SigningPurpose if p is not SigningPurpose.RULES)
    with pytest.raises(UntrustedDocumentError) as caught:
        publisher.installer().verify(publisher.package(wages(), purpose=other))
    assert caught.value.reason is Refusal.WRONG_PURPOSE


@pytest.mark.parametrize("name", ["../rules.json", "/etc/cron.d/x", "payload/../../x", "payload\\rules.json"])
def test_a_path_outside_the_archive_is_refused(publisher: Publisher, name: str) -> None:
    blob = rezip(publisher.package(wages()), {name: b"x"})
    with pytest.raises(UntrustedDocumentError):
        publisher.installer().verify(blob)


def test_a_bomb_a_duplicate_and_a_surplus_file_are_refused(publisher: Publisher, tmp_path: Path) -> None:
    padding = json.dumps(wages()).encode() + b" " * (50 << 20)
    with pytest.raises(UntrustedDocumentError):  # نسبت فشردگی چند هزار برابر
        publisher.installer().verify(publisher.package(padding))
    twice = tmp_path / "twice.hkrules"
    twice.write_bytes(publisher.package(wages()))
    with zipfile.ZipFile(twice, "a") as archive, pytest.warns(UserWarning, match="Duplicate"):
        archive.writestr(PAYLOAD, b"{}")
    with pytest.raises(UntrustedDocumentError):
        publisher.installer().verify(twice.read_bytes())
    files = {PAYLOAD: json.dumps(wages()).encode(), "payload/run.sh": b"#!/bin/sh"}
    with pytest.raises(PackageRefusedError) as surplus:
        publisher.installer().verify(publisher.authority.package(files=files, keyring=publisher.ring))
    assert refusal(surplus) is PackageRefusal.MALFORMED
    with pytest.raises(PackageRefusedError) as huge:
        publisher.installer().verify(b"PK" + bytes(32 << 20))
    assert refusal(huge) is PackageRefusal.MALFORMED


# ---------------------------------------------------------------- نصب


@pytest.mark.inv("INV-RUL-08")
async def test_a_package_goes_through_every_step(db: Database, publisher: Publisher, migrator: AsyncEngine) -> None:
    document = wages()
    applied = await publisher.apply(migrator, document)
    assert applied.active
    [row] = rows(db, "SELECT * FROM rules.package")
    assert row["status"] == "active"
    assert row["installed_via"] == "test_fixture"
    assert row["signer_kid"] == "rules-2026-a"
    assert row["published_at"] == datetime(2026, 12, 23, 8, tzinfo=UTC)
    assert [e["to_status"] for e in rows(db, "SELECT to_status FROM rules.package_event ORDER BY id")] == [
        "installing",
        "installed",
        "active",
    ]
    [run] = rows(db, "SELECT * FROM rules.golden_run")
    assert (run["runner"], run["total"], run["passed"], run["outcome"]) == ("install", 1, 1, "passed")
    [value] = rows(db, "SELECT * FROM rules.param_value")
    assert value["value"] == irr("1000000")


@pytest.mark.inv("INV-RUL-02")
async def test_the_same_package_again_changes_nothing(
    db: Database, publisher: Publisher, migrator: AsyncEngine
) -> None:
    document = wages()
    first = await publisher.apply(migrator, document)
    again = await publisher.apply(migrator, document)
    assert (again.package_id, again.golden, again.event_id) == (first.package_id, None, first.event_id)
    assert len(rows(db, "SELECT 1 FROM rules.golden_run")) == 1
    with pytest.raises(PackageRefusedError) as other:  # همان شناسه با محتوای دیگر
        await publisher.apply(migrator, document | {"changelog_fa": "متن دیگر"})
    assert refusal(other) is PackageRefusal.CONFLICTING
    with pytest.raises(PackageRefusedError) as sibling:  # همان نسخه با شناسهٔ دیگر
        await publisher.apply(migrator, wages("2000000"))
    assert refusal(sibling) is PackageRefusal.CONFLICTING
    assert packages(db) == {1: "active"}


@pytest.mark.inv("INV-RUL-10")
async def test_a_newer_package_supersedes_and_an_older_one_is_refused(
    db: Database, publisher: Publisher, migrator: AsyncEngine
) -> None:
    await publisher.apply(migrator, wages(seq=5))
    await publisher.apply(migrator, wages("1100000", seq=6))
    assert packages(db) == {5: "superseded", 6: "active"}
    with pytest.raises(PackageRefusedError) as caught:
        await publisher.apply(migrator, wages("900000", seq=4))
    assert refusal(caught) is PackageRefusal.OUTDATED
    assert packages(db) == {5: "superseded", 6: "active"}


@pytest.mark.inv("INV-RUL-10")
async def test_two_installers_at_once_leave_one_active_package(
    db: Database, publisher: Publisher, migrator: AsyncEngine
) -> None:
    documents = [wages(str(1_000_000 + n), seq=n + 1) for n in range(4)]
    payloads = [publisher.payload(document) for document in documents]
    results = await race(4, lambda n: publisher.installer().apply(migrator, payloads[n]))
    assert all(isinstance(e, PackageRefusedError) for e in failures(results)), failures(results)
    assert {e.reason for e in failures(results) if isinstance(e, PackageRefusedError)} <= {PackageRefusal.OUTDATED}
    states = packages(db)
    assert states[4] == "active"
    assert sorted(states.values()).count("active") == 1

    same = await race(3, lambda _: publisher.installer().apply(migrator, payloads[3]))
    assert failures(same) == []


@pytest.mark.inv("INV-RUL-10")
@pytest.mark.parametrize("needed", ["2026.11.1", "2027.1.0", "9999.0.0"])
async def test_a_package_for_a_newer_engine_writes_no_row(
    db: Database, publisher: Publisher, migrator: AsyncEngine, needed: str
) -> None:
    with pytest.raises(PackageRefusedError) as caught:
        await publisher.apply(migrator, wages(min_engine_version=needed, a_field_of_the_future=True))
    assert refusal(caught) is PackageRefusal.ENGINE_TOO_OLD
    assert "upgrade the software first" in str(caught.value)
    assert packages(db) == {}


async def test_the_engine_and_the_database_must_be_one_version(
    db: Database, publisher: Publisher, migrator: AsyncEngine
) -> None:
    """برنامهٔ تازه روی پایگاهی که هنوز `hk migrate` نشده آزمون طلایی معتبری ندارد."""
    payload = publisher.payload(wages())
    with pytest.raises(PackageRefusedError) as caught:
        await publisher.installer(engine_version="2026.11.7").apply(migrator, payload)
    assert refusal(caught) is PackageRefusal.ENGINE_NOT_MIGRATED
    assert packages(db) == {}


@pytest.mark.parametrize(
    ("document", "reason"),
    [
        (wages(code="ir.tax"), PackageRefusal.KEY_NOT_OWNED),
        (content(values=[rule("payroll.no.such_key", "1")]), PackageRefusal.KEY_UNKNOWN),
        (content(values=[rule(WAGE, {"amount": 1000000, "unit": "IRR"})]), PackageRefusal.VALUE_INVALID),
        (content(values=[rule(WAGE, {"amount": "1000000"})]), PackageRefusal.VALUE_INVALID),
        (content(values=[rule(WAGE, irr("1"), qualifier="x")]), PackageRefusal.VALUE_INVALID),
        (content(values=[rule("tax.eledger.format", {"v": {}}, qualifier="p")], code="ir.formats"),
         PackageRefusal.VALUE_INVALID),
        (content(values=[rule(WAGE, irr("1")), rule(WAGE, irr("2"), effective_from="2025-01-01")]),
         PackageRefusal.VALUE_INVALID),
        (wages(reference_snapshots=[{"table": "ref.tax_category"}]), PackageRefusal.REFERENCE_ROWS),
        (wages(authored_by="یک نفر", approved_by=["یک نفر"]), PackageRefusal.MALFORMED),
        (wages(approved_by=[]), PackageRefusal.MALFORMED),
        (wages(values=[]), PackageRefusal.MALFORMED),
        (wages() | {"golden_tests": []}, PackageRefusal.MALFORMED),
        (wages(note="فیلد ناشناخته"), PackageRefusal.MALFORMED),
        (wages(format="hkrules/2"), PackageRefusal.ENGINE_TOO_OLD),
        (content(values=[rule("payroll.time.hourly_divisor", 7.33)]), PackageRefusal.MALFORMED),
    ],
)  # fmt: skip
@pytest.mark.inv("INV-RUL-03")
@pytest.mark.inv("INV-RUL-06")
async def test_bad_content_is_refused_before_any_row(
    db: Database, publisher: Publisher, migrator: AsyncEngine, document: dict[str, Any], reason: PackageRefusal
) -> None:
    with pytest.raises(PackageRefusedError) as caught:
        await publisher.apply(migrator, document)
    assert refusal(caught) is reason, caught.value
    assert packages(db) == {}


@pytest.mark.inv("INV-RUL-04")
@pytest.mark.parametrize("confidence", CONFIDENCE)
async def test_a_value_is_verified_only_with_high_confidence(
    db: Database, publisher: Publisher, migrator: AsyncEngine, confidence: str
) -> None:
    """«با متن رسمی تطبیق داده شده» با اطمینان متوسط جمع نمی‌شود؛ بسته و پایگاه داده هر دو همین را می‌گویند."""
    official = [rule(WAGE, irr("1"), confidence=confidence, verified_official=True)]
    if confidence == "high":
        assert (await publisher.apply(migrator, content(values=official))).active
        return
    with pytest.raises(PackageRefusedError) as caught:
        publisher.payload(content(values=official))
    assert refusal(caught) is PackageRefusal.MALFORMED
    applied = await publisher.apply(migrator, wages())
    sql = (
        "INSERT INTO rules.param_value (package_id, key, effective_from, value, source_ref, confidence,"
        " verified_official) VALUES (%s, %s, '2020-01-01', '{\"v\":\"7\"}', 'آزمون', %s, true)"
    )
    with db.admin() as conn:
        conn.execute("SET session_replication_role = replica")  # تریگر مهر بسته کنار، CHECK می‌ماند
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(sql, (applied.package_id, "payroll.leave.hours_per_day", confidence))


@pytest.mark.inv("INV-RUL-06")
async def test_the_database_refuses_a_foreign_key_by_itself(
    db: Database, publisher: Publisher, migrator: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """بررسی پایتونی فقط پیام روشن است؛ مرز واقعی تریگر است."""
    monkeypatch.setattr("hesabketab.rules.api.installer.check_content", lambda *_: None)
    with pytest.raises(DBAPIError, match="HK_RULES_KEY_NOT_OWNED"):
        await publisher.apply(migrator, wages(code="ir.tax"))
    assert packages(db) == {}


# ---------------------------------------------------------------- آزمون طلایی و فعال‌سازی


@pytest.mark.inv("INV-RUL-07")
async def test_a_failed_golden_test_keeps_the_previous_package(
    db: Database, publisher: Publisher, migrator: AsyncEngine
) -> None:
    await publisher.apply(migrator, wages())
    wrong = lookup(WAGE, "2026-05-01", {"value": irr("1")}, code="wrong")
    rejected = await publisher.apply(migrator, wages("1200000", seq=2, tests=[wrong]))
    assert not rejected.active
    assert rejected.golden is not None
    assert [f["code"] for f in rejected.golden.failures] == ["wrong"]
    assert packages(db) == {1: "active", 2: "rejected"}
    [failed] = rows(db, "SELECT * FROM rules.golden_run WHERE outcome = 'failed'")
    assert failed["failures"][0]["actual"] == {"value": irr("1200000")}
    with pytest.raises(PackageRefusedError) as caught:
        await publisher.apply(
            migrator, wages("1200000", seq=2, tests=[wrong]) | {"package_id": str(rejected.package_id)}
        )
    assert refusal(caught) in {PackageRefusal.ENDED, PackageRefusal.CONFLICTING}
    fixed = await publisher.apply(migrator, wages("1200000", seq=3))  # نسخهٔ اصلاح‌شده با seq تازه می‌آید
    assert fixed.active


@pytest.mark.inv("INV-RUL-07")
async def test_activation_without_a_golden_run_is_refused_by_the_database(
    db: Database, publisher: Publisher, migrator: AsyncEngine
) -> None:
    installer = publisher.installer()
    payload = publisher.payload(wages())
    async with migrator.begin() as conn:
        package_id = await installer.install(conn, payload)
    with pytest.raises(DBAPIError, match="HK_RULES_GOLDEN_NOT_PASSED"):
        async with migrator.begin() as conn:
            await installer.activate(conn, package_id)
    async with migrator.begin() as conn:  # آزمون روی نسخهٔ دیگری از موتور هم کافی نیست
        await publisher.installer(engine_version="2026.11.9").run_golden(conn, package_id, "ci")
    with pytest.raises(DBAPIError, match="HK_RULES_GOLDEN_NOT_PASSED"):
        async with migrator.begin() as conn:
            await installer.activate(conn, package_id)
    applied = await installer.apply(migrator, payload)  # نصب نیمه‌کاره از همان‌جا ادامه می‌یابد
    assert applied.active
    assert packages(db) == {1: "active"}


async def test_a_package_with_an_unknown_calculator_needs_an_upgrade(
    db: Database, publisher: Publisher, migrator: AsyncEngine
) -> None:
    case = lookup(WAGE, "2026-05-01", {}) | {"calculator": "payroll.run"}

    def none(code: str) -> Any:
        raise UnknownCalculatorError(f"this engine has no calculator {code}")

    with pytest.raises(PackageRefusedError) as caught:
        await publisher.apply(migrator, wages(tests=[case]), calculators=none)
    assert refusal(caught) is PackageRefusal.ENGINE_TOO_OLD
    assert packages(db) == {}


@pytest.mark.inv("INV-RUL-02")
@pytest.mark.inv("INV-RUL-09")
async def test_a_withdrawn_package_leaves_nothing_behind(
    db: Database, publisher: Publisher, migrator: AsyncEngine
) -> None:
    await publisher.apply(migrator, wages(seq=1))
    last = await publisher.apply(migrator, wages("1200000", seq=2))
    installer = publisher.installer()
    with pytest.raises(PackageRefusedError) as short:
        await installer.withdraw_code(migrator, "ir.payroll", "  کوتاه  ")
    assert refusal(short) is PackageRefusal.REASON_REQUIRED
    assert await installer.withdraw_code(migrator, "ir.payroll", "رقم مصوبه نادرست بود") == "1405.2"
    assert packages(db) == {1: "superseded", 2: "withdrawn"}  # نسخهٔ پیشین دوباره فعال نشد
    with pytest.raises(PackageRefusedError) as gone:
        await installer.withdraw_code(migrator, "ir.payroll", "رقم مصوبه نادرست بود")
    assert refusal(gone) is PackageRefusal.NOT_INSTALLED
    async with migrator.connect() as conn:
        with pytest.raises(DBAPIError, match="HK_RULES_NO_ACTIVE_PACKAGE"):
            await conn.execute(text("SELECT rules.value_at(:key, :day)"), {"key": WAGE, "day": date(2026, 5, 1)})
    with pytest.raises(PackageRefusedError) as again:
        await publisher.apply(migrator, wages("1200000", seq=2) | {"package_id": str(last.package_id)})
    assert refusal(again) in {PackageRefusal.ENDED, PackageRefusal.CONFLICTING}


@pytest.mark.inv("INV-RUL-10")
async def test_a_withdrawal_that_waited_does_not_touch_the_newer_package(
    db: Database, publisher: Publisher, migrator: AsyncEngine
) -> None:
    """اپراتور نسخهٔ یک را نادرست دیده است؛ تا فرمانش قفل بگیرد نسخهٔ دو، یعنی همان اصلاح، فعال شده است."""
    await publisher.apply(migrator, wages(seq=1))
    installer = publisher.installer()
    fixed = publisher.payload(wages("1200000", seq=2))

    async def withdraw() -> str:
        return await installer.withdraw_code(migrator, "ir.payroll", "رقم مصوبه نادرست بود")

    async with migrator.begin() as conn:
        package_id = await installer.install(conn, fixed)
        assert (await installer.run_golden(conn, package_id, "install")).ok
        await installer.activate(conn, package_id)  # قفل کد دست این تراکنش است
        waiting = asyncio.create_task(withdraw())
        await waits_for_lock(db)
    with pytest.raises(PackageRefusedError, match=r"1405\.2 became active") as caught:
        await waiting
    assert refusal(caught) is PackageRefusal.CONFLICTING
    assert packages(db) == {1: "superseded", 2: "active"}
    assert await withdraw() == "1405.2"  # این بار اپراتور همین نسخه را دیده است
    assert packages(db) == {1: "superseded", 2: "withdrawn"}


@pytest.mark.inv("INV-RUL-02")
async def test_two_withdrawals_of_one_package(db: Database, publisher: Publisher, migrator: AsyncEngine) -> None:
    applied = await publisher.apply(migrator, wages())
    installer = publisher.installer()

    async def withdraw(n: int) -> None:
        async with migrator.begin() as conn:
            await installer.withdraw(conn, applied.package_id, f"دلیل نوشته‌شدهٔ شمارهٔ {n}")

    [late] = failures(await race(2, withdraw))
    assert isinstance(late, PackageRefusedError)
    assert late.reason is PackageRefusal.ENDED
    assert packages(db) == {1: "withdrawn"}


async def waits_for_lock(db: Database) -> None:
    """تا وقتی کسی در صف قفل مشورتی ایستاده باشد."""
    waiting = (
        "SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND NOT granted"
        " AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
    )
    for _ in range(500):
        if rows(db, waiting):
            return
        await asyncio.sleep(0.02)
    pytest.fail("nobody waits for the lock")


# ---------------------------------------------------------------- بستهٔ آزمایشی و نصب واقعی


@pytest.mark.parametrize("code", READY)
async def test_the_ready_test_packages_install(
    db: Database, migrator: AsyncEngine, tmp_path: Path, code: str, app_settings: Any
) -> None:
    signing = app_settings.signing.model_copy(
        update={"keyring_file": tmp_path / "keyring.json", "development_roots_file": ROOTS_FILE}
    )
    installer = RulePackageInstaller.from_settings(app_settings.model_copy(update={"signing": signing}))
    payload = installer.verify(ready(code).read_bytes())
    source = json.loads(ready(code).with_suffix(".json").read_text("utf-8"))
    assert payload.content.model_dump(mode="json")["values"][0]["value"] == source["values"][0]["value"]
    wire(modules_for(Plane.DATA, Role.MIGRATE))  # ماشین‌حساب‌ها این بار از درگاه واقعی می‌آیند، همان‌طور که در `hk`
    applied = await installer.apply(migrator, payload)
    assert applied.active, applied.golden
    [row] = rows(db, "SELECT installed_via, status FROM rules.package WHERE code = %s", code)
    assert row == {"installed_via": "test_fixture", "status": "active"}


async def test_a_real_installation_refuses_development_roots(app_settings: Any, tmp_path: Path) -> None:
    signing = app_settings.signing.model_copy(
        update={"keyring_file": tmp_path / "keyring.json", "development_roots_file": ROOTS_FILE}
    )
    real = app_settings.model_copy(update={"signing": signing, "deployment": "onprem"})
    with pytest.raises(UntrustedDocumentError) as caught:
        RulePackageInstaller.from_settings(real)
    assert caught.value.reason is Refusal.DEVELOPMENT_KEY
    signing = signing.model_copy(update={"development_roots_file": None})
    built_in = RulePackageInstaller.from_settings(real.model_copy(update={"signing": signing}))
    with pytest.raises(UntrustedDocumentError):
        built_in.verify(ready("ir.formats").read_bytes())


async def test_a_product_package_is_marked_offline(db: Database, tmp_path: Path, migrator: AsyncEngine) -> None:
    product = Publisher(tmp_path, prefix="root")
    await product.apply(migrator, wages())
    [row] = rows(db, "SELECT installed_via FROM rules.package")
    assert row["installed_via"] == "offline_file"
    test_payload = Publisher(tmp_path / "dev").payload(wages("2", seq=2))
    with pytest.raises(PackageRefusedError) as caught:
        await product.installer().apply(migrator, test_payload)
    assert refusal(caught) is PackageRefusal.TEST_PACKAGE
