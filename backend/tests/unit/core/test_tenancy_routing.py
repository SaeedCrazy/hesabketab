"""مسیریابی از نمای امضاشده (INV-ARCH-14): بی درخواست به صفحهٔ کنترل، با آخرین نمای سالم."""

from __future__ import annotations

import os
import socket
from datetime import timedelta
from pathlib import Path
from typing import Any, override
from uuid import UUID

import pytest
from structlog.testing import capture_logs
from tests.support.clock import FrozenClock
from tests.support.signing import Authority, KeyPair, Online
from tests.support.tenancy import ControlDesk, MemoryKeyrings

from hesabketab.core.infra.tenancy_documents import ControlDocuments
from hesabketab.core.infra.tenancy_routing import MAX_AGE, RoutingStore, SharedSnapshot, SignedTenantRouter
from hesabketab.kernel.context import TenantStatus
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.security.signing import Refusal, SigningPurpose, UntrustedDocumentError
from hesabketab.kernel.time.clock import SystemClock

pytestmark = pytest.mark.inv("INV-ARCH-14")
DOMAIN = "app.example.test"


class Shared(SharedSnapshot):
    def __init__(self) -> None:
        self.raw: bytes | None = None

    @override
    async def get(self) -> bytes | None:
        return self.raw


class Bench:
    def __init__(self, path: Path) -> None:
        self.desk = ControlDesk()
        self.path = path
        self.clock = FrozenClock(SystemClock().now())
        self.keyrings = MemoryKeyrings(self.desk.authority.keyring())
        self.store = RoutingStore(path, ControlDocuments(self.keyrings, self.clock), cell_id="local")
        self.shared = Shared()
        self.router = SignedTenantRouter()

    def raw(self, entries: dict[str, UUID], version: int = 1, **changes: Any) -> bytes:
        return self.desk.sign(self.desk.routing(entries, version, **changes)).model_dump_json().encode()

    def configure(self, **options: Any) -> None:
        self.router.configure(self.store, app_domain=DOMAIN, shared=self.shared, **options)

    async def slug(self, name: str) -> UUID | None:
        ref = await self.router.by_host(f"{name}.{DOMAIN}")
        return ref.tenant_id if ref is not None else None


@pytest.fixture
def bench(tmp_path: Path) -> Bench:
    return Bench(tmp_path / "routing" / "snapshot.json")


async def test_unknown_slug_answered_from_snapshot_without_control_plane_call(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant = uuid7()
    bench.store.accept(bench.raw({"alborz": tenant}))
    bench.configure()
    await bench.router.refresh()

    def no_network(*_: object, **__: object) -> None:
        pytest.fail("the router opened a connection for a host name")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(bench.store, "read", no_network)
    assert await bench.slug("alborz") == tenant
    for host in (f"unknown.{DOMAIN}", f"a.alborz.{DOMAIN}", DOMAIN, "alborz.example.org", "", f"admin.{DOMAIN}"):
        assert await bench.router.by_host(host) is None


async def test_an_entry_carries_its_status_and_other_cells_stay_out(bench: Bench) -> None:
    mine = bench.desk.routing({"alborz": uuid7()}, status="suspended").entries
    other = bench.desk.routing({"damavand": uuid7()}, cell_id="cell-2").entries
    raw = bench.desk.sign(bench.desk.routing({}, entries={**mine, **other})).model_dump_json().encode()
    bench.store.accept(raw)
    bench.configure()
    await bench.router.refresh()
    ref = await bench.router.by_host(f"alborz.{DOMAIN}")
    assert ref is not None
    assert (ref.status, ref.cell_id) == (TenantStatus.SUSPENDED, "local")
    assert await bench.slug("damavand") is None


async def test_a_bad_snapshot_never_replaces_the_last_good_one(bench: Bench) -> None:
    good, tenant = bench.raw({"alborz": uuid7()}, 3), uuid7()
    bench.store.accept(good)
    bench.configure()
    await bench.router.refresh()
    known = await bench.slug("alborz")
    stranger = ControlDesk(Authority()).sign(bench.desk.routing({"alborz": tenant}, 9)).model_dump_json().encode()
    wrong_key = bench.desk.sign(bench.desk.routing({"alborz": tenant}, 9), purpose=SigningPurpose.EXPORT)
    for bad in (
        b"",
        b"not json",
        stranger,
        wrong_key.model_dump_json().encode(),
        bench.raw({"alborz": tenant}, 2),  # کهنه‌تر
        bench.raw({"alborz": tenant}, 3),  # همان نسخه با محتوای دیگر
        bench.desk.sign(bench.desk.state(tenant, "alborz", 9)).model_dump_json().encode(),
    ):
        bench.shared.raw = bad
        await bench.router.refresh()
        assert await bench.slug("alborz") == known, bad[:80]
        assert bench.router.routing_health().version == 3
    assert bench.path.read_bytes() == good
    bench.path.write_bytes(good[:-20])
    await bench.router.refresh()
    assert await bench.slug("alborz") == known


async def test_the_newest_source_wins_and_is_kept_on_disk(bench: Bench) -> None:
    first, second = uuid7(), uuid7()
    bench.store.accept(bench.raw({"alborz": first}, 1))
    bench.shared.raw = bench.raw({"alborz": first, "damavand": second}, 2)
    bench.configure()
    await bench.router.refresh()
    assert await bench.slug("damavand") == second
    assert bench.path.read_bytes() == bench.shared.raw
    again = SignedTenantRouter()  # فرایند تازه، بی Valkey و بی صفحهٔ کنترل
    again.configure(bench.store, app_domain=DOMAIN)
    await again.refresh()
    assert again.routing_health().version == 2


async def test_an_old_snapshot_warns_and_keeps_serving(bench: Bench) -> None:
    tenant = uuid7()
    clock = FrozenClock(SystemClock().now())
    bench.store.accept(bench.raw({"alborz": tenant}))
    bench.configure(clock=clock)
    await bench.router.refresh()
    assert bench.router.routing_health().state == "ok"
    clock.advance(MAX_AGE + timedelta(minutes=1))
    with capture_logs() as logs:
        await bench.router.refresh()
    assert [e["event"] for e in logs] == ["routing_snapshot_stale"]
    assert bench.router.routing_health().state == "stale"
    assert await bench.slug("alborz") == tenant
    # زمان‌بند همان نسخه را دوباره تأیید کرد: نما کهنه نیست
    os.utime(bench.path, (clock.now().timestamp(), clock.now().timestamp()))
    await bench.router.refresh()
    assert bench.router.routing_health().state == "ok"


async def test_an_installation_without_a_control_plane_is_never_stale(bench: Bench) -> None:
    clock = FrozenClock(SystemClock().now())
    bench.store.accept(bench.raw({"alborz": uuid7()}))
    bench.configure(clock=clock, watched=False)
    await bench.router.refresh()
    clock.advance(timedelta(days=400))
    assert bench.router.routing_health().state == "ok"


async def test_a_process_without_any_snapshot_knows_no_host(bench: Bench) -> None:
    bench.configure()
    with capture_logs() as logs:
        await bench.router.refresh()
    assert [e["event"] for e in logs] == ["routing_snapshot_missing"]
    assert bench.router.routing_health().state == "missing"
    assert await bench.slug("alborz") is None


def test_the_store_accepts_only_what_goes_forward(bench: Bench) -> None:
    first = bench.raw({"alborz": uuid7()}, 5)
    assert bench.store.accept(first)[1] is True
    os.utime(bench.path, (0, 0))
    table, changed = bench.store.accept(first)
    assert (table.version, changed) == (5, False)
    confirmed = bench.store.read()
    assert confirmed is not None
    assert confirmed[1].year > 2000  # همان نسخه دوباره تأیید شد
    assert bench.store.accept(bench.raw({}, 4))[0].version == 5
    with pytest.raises(UntrustedDocumentError) as refused:
        bench.store.accept(bench.raw({}, 5))
    assert refused.value.reason is Refusal.ROLLBACK
    assert bench.path.read_bytes() == first
    bench.path.write_bytes(b"damaged")  # پروندهٔ خراب جلوی نمای درست را نمی‌گیرد
    assert bench.store.accept(first)[1] is True


# ---------------------------------------------------------------- کلید باطل‌شده، keyring دیررس، کف نسخه

FORGED = 2**53 - 1


async def leaked(bench: Bench, tenant: UUID, stranger: UUID) -> bytes:
    """نمای درست با کلید تازه، و نمایی با نسخهٔ بسیار بالا که با کلید لورفته ساخته شده و سرویس را گرفته است."""
    authority = bench.desk.authority
    old = authority.online[SigningPurpose.CONTROL]
    genuine = bench.raw({"alborz": tenant}, 3)
    bench.store.accept(genuine)
    bench.configure(clock=bench.clock)
    await bench.router.refresh()
    fresh = Online("control-2026-b", SigningPurpose.CONTROL, KeyPair())
    bench.shared.raw = bench.raw({"alborz": stranger}, FORGED)
    await bench.router.refresh()
    assert await bench.slug("alborz") == stranger  # کلید هنوز باطل نشده است
    authority.online[SigningPurpose.CONTROL] = fresh
    bench.keyrings.current = authority.keyring(2, revoked=[old.kid])
    return bench.raw({"alborz": tenant}, 4)


async def test_a_revoked_key_loses_the_table_it_signed_in_a_running_process(bench: Bench) -> None:
    tenant, stranger = uuid7(), uuid7()
    genuine = await leaked(bench, tenant, stranger)
    with capture_logs() as logs:
        await bench.router.refresh()
    [dropped] = [e for e in logs if e["event"] == "routing_snapshot_dropped"]
    assert (dropped["reason"], dropped["version"], dropped["log_level"]) == ("revoked", FORGED, "error")
    assert await bench.slug("alborz") is None  # هیچ منبعی نمای درستی ندارد؛ نمای ساختگی بدتر از نبود نماست
    assert bench.router.routing_health().state == "missing"
    table, changed = bench.store.accept(genuine)  # نسخهٔ ساختگی کف نسخه نشده است
    assert (table.version, changed) == (4, True)
    await bench.router.refresh()
    assert await bench.slug("alborz") == tenant
    assert (bench.router.routing_health().state, bench.router.routing_health().version) == ("ok", 4)


async def test_a_genuine_source_takes_over_in_the_same_refresh(bench: Bench) -> None:
    tenant = uuid7()
    bench.shared.raw = await leaked(bench, tenant, uuid7())
    await bench.router.refresh()
    assert await bench.slug("alborz") == tenant


async def test_a_lost_or_damaged_keyring_does_not_drop_the_last_good_table(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """نبود keyring خبری علیه نما نیست؛ هیچ مشتری نباید با گم شدن یک پرونده از دسترس برود."""
    tenant = uuid7()
    bench.store.accept(bench.raw({"alborz": tenant}))
    bench.configure()
    await bench.router.refresh()
    bench.keyrings.current = None
    await bench.router.refresh()
    assert await bench.slug("alborz") == tenant

    def damaged() -> None:
        raise UntrustedDocumentError(Refusal.MALFORMED, "the stored keyring is malformed")

    monkeypatch.setattr(bench.keyrings, "load", damaged)
    await bench.router.refresh()
    assert await bench.slug("alborz") == tenant


@pytest.mark.parametrize("late", ["keyring", "clock"])
async def test_a_snapshot_refused_too_early_is_judged_again(bench: Bench, late: str) -> None:
    """همان بایت‌ها، ولی keyring دیرتر رسید یا ساعت ماشین درست شد."""
    tenant = uuid7()
    raw = bench.raw({"alborz": tenant})
    bench.path.parent.mkdir(parents=True)
    bench.path.write_bytes(raw)
    keyring = bench.keyrings.current
    if late == "keyring":
        bench.keyrings.current = None
    else:
        bench.clock.advance(timedelta(minutes=-15))
    bench.configure()
    await bench.router.refresh()
    assert await bench.slug("alborz") is None
    bench.keyrings.current = keyring
    bench.clock.advance(timedelta(minutes=0 if late == "keyring" else 15))
    await bench.router.refresh()
    assert await bench.slug("alborz") == tenant


async def test_a_damaged_file_does_not_open_the_way_to_an_older_snapshot(bench: Bench) -> None:
    old, new = bench.raw({"alborz": uuid7()}, 4), bench.raw({"alborz": uuid7()}, 5)
    bench.store.accept(old)
    bench.store.accept(new)
    bench.path.write_bytes(b"damaged")
    with pytest.raises(UntrustedDocumentError, match="older than the accepted version 5") as refused:
        bench.store.accept(old)
    assert refused.value.reason is Refusal.ROLLBACK
    with pytest.raises(UntrustedDocumentError, match="known with other content"):
        bench.store.accept(bench.raw({}, 5))
    bench.shared.raw = old
    bench.configure()
    await bench.router.refresh()  # Valkey هم راه برگشت نیست
    assert bench.router.routing_health().state == "missing"
    assert bench.store.accept(new)[1] is True

    bench.store.forget()  # فقط اپراتور
    assert bench.store.accept(old)[1] is True


def test_a_damaged_floor_is_written_again(bench: Bench) -> None:
    bench.store.accept(bench.raw({}, 5))
    floor = bench.path.with_name("snapshot.json.floor")
    for broken in (b"{", b"[]", b'{"a":1}', b'{"a":["x",""]}'):
        floor.write_bytes(broken)
        with capture_logs() as logs:
            bench.store.accept(bench.path.read_bytes())
        assert "routing_floor_unreadable" in [e["event"] for e in logs]
        assert b'"control-2026-a": [5,' in floor.read_bytes()


def test_an_implausible_version_is_an_alarm(bench: Bench) -> None:
    bench.store.accept(bench.raw({}, 5))
    with capture_logs() as logs:
        bench.store.accept(bench.raw({}, FORGED))
    [alarm] = [e for e in logs if e["event"] == "routing_version_jump"]
    assert (alarm["previous"], alarm["version"], alarm["kid"]) == (5, FORGED, "control-2026-a")
