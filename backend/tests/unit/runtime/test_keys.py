"""رمزنگاری پاکتی: گره خوردن راز به جایش، چرخش و نابودی کلید مستأجر (INV-SEC-03)."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from hesabketab.kernel.security.keys import (
    KeyDestroyedError,
    KeyManagerError,
    KeyPurpose,
    SealAad,
    SealedBlob,
    UnsealError,
)
from hesabketab.kernel.security.local_keys import (
    KekState,
    LocalKeyManager,
    create_master_key,
    key_manager_for,
    read_master_key,
)
from hesabketab.kernel.settings import KmsSettings, Settings

pytestmark = pytest.mark.inv("INV-SEC-03")
TENANT, OTHER, ROW = uuid4(), uuid4(), uuid4()
PURPOSE = KeyPurpose.MOADIAN_PRIVATE_KEY
SECRET = "رمز سامانهٔ مؤدیان".encode()


def place(**changes: Any) -> SealAad:
    base = SealAad(TENANT, "moadian.taxpayer_credential", ROW, "private_key_sealed")
    return replace(base, **changes)


@pytest.fixture
def master(tmp_path: Path) -> Path:
    path = tmp_path / "secrets" / "master.key"
    create_master_key(path)
    return path


@pytest.fixture
def keys(master: Path) -> LocalKeyManager:
    return LocalKeyManager.from_file(master)


async def test_seal_and_unseal(keys: LocalKeyManager, master: Path) -> None:
    blob = await keys.seal(TENANT, PURPOSE, SECRET, place())
    stored = blob.dump()
    assert SECRET not in stored
    assert set(json.loads(stored)) == {
        "v", "kms", "key_id", "key_version", "alg", "nonce", "wrapped_dek", "ciphertext",
    }  # fmt: skip
    again = LocalKeyManager.from_file(master)  # فرایند دیگر، یا کیت بازیابی با همان کلید اصلی
    assert await again.unseal(TENANT, PURPOSE, SealedBlob.load(stored), place()) == SECRET
    second = await keys.seal(TENANT, PURPOSE, SECRET, place())
    assert (second.nonce, second.wrapped_dek, second.ciphertext) != (blob.nonce, blob.wrapped_dek, blob.ciphertext)


@pytest.mark.parametrize(
    "elsewhere",
    [{"row_id": uuid4()}, {"column": "certificate_sealed"}, {"table": "moadian.other"}],
    ids=["row", "column", "table"],
)
async def test_aad_mismatch_fails(keys: LocalKeyManager, elsewhere: dict[str, object]) -> None:
    blob = await keys.seal(TENANT, PURPOSE, SECRET, place())
    with pytest.raises(UnsealError):
        await keys.unseal(TENANT, PURPOSE, blob, place(**elsewhere))
    with pytest.raises(UnsealError):
        await keys.unseal(TENANT, KeyPurpose.GENERIC, blob, place())


async def test_cross_tenant_unseal_fails(keys: LocalKeyManager) -> None:
    blob = await keys.seal(TENANT, PURPOSE, SECRET, place())
    theirs = place(tenant_id=OTHER)
    with pytest.raises(UnsealError):  # رمزنوشته به ردیف مستأجر دیگر کپی شده است
        await keys.unseal(OTHER, PURPOSE, blob, theirs)
    forged = replace(blob, key_id=f"hk-tenant-{OTHER}")
    with pytest.raises(UnsealError):
        await keys.unseal(OTHER, PURPOSE, forged, theirs)
    for tenant, aad in ((OTHER, place()), (None, place()), (TENANT, theirs)):
        with pytest.raises(ValueError, match="another tenant"):
            await keys.unseal(tenant, PURPOSE, blob, aad)
    with pytest.raises(ValueError, match="another tenant"):
        await keys.seal(OTHER, PURPOSE, SECRET, place())


async def test_any_changed_byte_fails(keys: LocalKeyManager) -> None:
    blob = await keys.seal(TENANT, PURPOSE, SECRET, place())

    def flip(raw: bytes) -> bytes:
        return bytes([raw[0] ^ 1]) + raw[1:]

    for damaged in (
        replace(blob, ciphertext=flip(blob.ciphertext)),
        replace(blob, wrapped_dek=flip(blob.wrapped_dek)),
        replace(blob, wrapped_dek=b""),
        replace(blob, nonce=flip(blob.nonce)),
        replace(blob, key_version=2),
        replace(blob, kms="openbao"),
    ):
        with pytest.raises(UnsealError):
            await keys.unseal(TENANT, PURPOSE, damaged, place())


async def test_the_secrets_of_the_installation_itself(keys: LocalKeyManager) -> None:
    aad = place(tenant_id=None)
    blob = await keys.seal(None, KeyPurpose.SMS_CREDENTIAL, SECRET, aad)
    assert (blob.key_id, await keys.unseal(None, KeyPurpose.SMS_CREDENTIAL, blob, aad)) == ("hk-install", SECRET)


async def test_rotation_keeps_old_secrets_readable(keys: LocalKeyManager, master: Path) -> None:
    old = await keys.seal(TENANT, PURPOSE, SECRET, place())
    assert await keys.rotate_tenant_kek(TENANT) == 2
    new = await keys.seal(TENANT, PURPOSE, SECRET, place())
    assert (old.key_version, new.key_version) == (1, 2)
    other = LocalKeyManager.from_file(master)  # فرایند دیگر همان نسخهٔ تازه را می‌بیند
    assert (await other.seal(TENANT, PURPOSE, SECRET, place())).key_version == 2
    assert [await other.unseal(TENANT, PURPOSE, b, place()) for b in (old, new)] == [SECRET, SECRET]
    assert (await keys.seal(OTHER, PURPOSE, SECRET, place(tenant_id=OTHER))).key_version == 1


async def test_a_destroyed_tenant_key_opens_nothing(keys: LocalKeyManager, master: Path) -> None:
    blob = await keys.seal(TENANT, PURPOSE, SECRET, place())
    theirs = await keys.seal(OTHER, PURPOSE, SECRET, place(tenant_id=OTHER))
    for _ in range(2):  # job پاک‌سازی دست‌کم یک بار اجرا می‌شود
        await keys.destroy_tenant_kek(TENANT)
    for manager in (keys, LocalKeyManager.from_file(master)):
        with pytest.raises(KeyDestroyedError):
            await manager.unseal(TENANT, PURPOSE, blob, place())
        with pytest.raises(KeyDestroyedError):
            await manager.seal(TENANT, PURPOSE, SECRET, place())
        with pytest.raises(KeyDestroyedError):
            await manager.rotate_tenant_kek(TENANT)
    assert await keys.unseal(OTHER, PURPOSE, theirs, place(tenant_id=OTHER)) == SECRET


def test_concurrent_rotations_lose_no_version(tmp_path: Path) -> None:
    state = KekState(tmp_path / "tenant-keks.json")
    with ThreadPoolExecutor(8) as pool:
        versions = list(pool.map(lambda _: state.rotate(TENANT), range(40)))
    assert sorted(versions) == list(range(2, 42))
    assert state.current(TENANT) == 41


@pytest.mark.parametrize("content", [b"{", b"[]", b'{"tenants": []}'])
async def test_a_damaged_state_file_is_never_read_as_empty(keys: LocalKeyManager, master: Path, content: bytes) -> None:
    """وگرنه مستأجری که کلیدش نابود شده زنده می‌شد."""
    master.with_name("tenant-keks.json").write_bytes(content)
    with pytest.raises(KeyManagerError):
        await keys.seal(TENANT, PURPOSE, SECRET, place())


async def test_an_unwritable_state_file_is_an_error(tmp_path: Path) -> None:
    keys = LocalKeyManager(os.urandom(32), KekState(tmp_path / "missing" / "tenant-keks.json"))
    with pytest.raises(KeyManagerError, match="cannot write"):
        await keys.rotate_tenant_kek(TENANT)


def test_the_master_key_file(tmp_path: Path) -> None:
    path = tmp_path / "secrets" / "master.key"
    create_master_key(path)
    assert (path.stat().st_mode & 0o777, len(read_master_key(path))) == (0o600, 32)
    before = path.read_bytes()
    with pytest.raises(KeyManagerError, match="never replaced"):
        create_master_key(path)
    assert path.read_bytes() == before
    path.chmod(0o640)
    with pytest.raises(KeyManagerError, match="chmod 600"):
        read_master_key(path)
    path.chmod(0o600)
    path.write_bytes(b"abc")
    with pytest.raises(KeyManagerError, match="hexadecimal"):
        read_master_key(path)
    with pytest.raises(KeyManagerError, match="cannot read"):
        read_master_key(tmp_path / "missing.key")
    with pytest.raises(KeyManagerError, match="32 bytes"):
        LocalKeyManager(b"short", KekState(tmp_path / "s"))


def _settings(kind: Any, master: Path) -> Settings:
    kms = KmsSettings.model_construct(kind=kind, master_key_file=master)
    return Settings.model_construct(kms=kms, deployment="onprem")


def test_the_key_manager_follows_the_settings(master: Path) -> None:
    assert isinstance(key_manager_for(_settings("local", master)), LocalKeyManager)
    with pytest.raises(KeyManagerError, match="openbao"):
        key_manager_for(_settings("openbao", master))


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d | {"v": 2},
        lambda d: d | {"alg": "AES-128-GCM"},
        lambda d: d | {"kms": "other"},
        lambda d: d | {"key_version": 0},
        lambda d: d | {"key_id": "../x"},
        lambda d: d | {"nonce": "AAAA"},
        lambda d: d | {"ciphertext": "not base64!"},
        lambda d: {k: v for k, v in d.items() if k != "wrapped_dek"},
        lambda d: [d],
    ],
)
async def test_a_malformed_blob_is_refused(
    keys: LocalKeyManager, change: Callable[[dict[str, object]], object]
) -> None:
    document = json.loads((await keys.seal(TENANT, PURPOSE, SECRET, place())).dump())
    with pytest.raises(UnsealError):
        SealedBlob.load(json.dumps(change(document)).encode())


@pytest.mark.parametrize(("table", "column"), [("", "c"), ("t", ""), ("Bad Table", "c"), ("a.b.c", "c")])
def test_a_place_needs_real_names(table: str, column: str) -> None:
    with pytest.raises(ValueError, match="table and a column"):
        SealAad(TENANT, table, ROW, column)


async def test_a_secret_is_small(keys: LocalKeyManager) -> None:
    with pytest.raises(ValueError, match="1 MiB"):
        await keys.seal(TENANT, PURPOSE, b"x" * ((1 << 20) + 1), place())
