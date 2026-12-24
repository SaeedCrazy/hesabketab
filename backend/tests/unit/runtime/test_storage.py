"""ذخیره‌ساز شیء محلی: نوشتن اتمی، بی بازنویسی، بی راه بیرون از ریشه."""

from __future__ import annotations

import asyncio
import hashlib
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from hesabketab.kernel.settings import ObjectStoreSettings, Settings
from hesabketab.kernel.storage import (
    LocalFsObjectStore,
    ObjectExistsError,
    ObjectMissingError,
    ObjectStoreError,
    ObjectTooLargeError,
    StoredObject,
    check_key,
    object_store_for,
    tenant_key,
)

KEY = "t/a/attachment.bin"


@pytest.fixture
def store(tmp_path: Path) -> LocalFsObjectStore:
    return LocalFsObjectStore(tmp_path / "objects")


async def read(store: LocalFsObjectStore, key: str) -> bytes:
    return b"".join([chunk async for chunk in store.get(key)])


async def chunks(*parts: bytes) -> AsyncIterator[bytes]:
    for part in parts:
        yield part


def leftovers(tmp_path: Path) -> list[Path]:
    return list((tmp_path / "objects" / ".uploads").iterdir())


async def test_put_get_stat_delete(store: LocalFsObjectStore, tmp_path: Path) -> None:
    body = os.urandom(3 << 20)
    stored = await store.put(KEY, chunks(body[:100], b"", body[100:]))
    assert stored == StoredObject(KEY, len(body), hashlib.sha256(body).hexdigest())
    assert await read(store, KEY) == body
    found = await store.stat(KEY)
    assert found is not None
    assert (found.size, found.modified_at.tzinfo is not None) == (len(body), True)
    path = tmp_path / "objects" / KEY
    assert (path.stat().st_mode & 0o777, path.parent.stat().st_mode & 0o777) == (0o600, 0o700)
    await store.delete(KEY)
    await store.delete(KEY)  # دوباره بی‌اثر
    assert await store.stat(KEY) is None
    with pytest.raises(ObjectMissingError):
        await read(store, KEY)
    assert leftovers(tmp_path) == []


async def test_an_object_is_never_replaced_silently(store: LocalFsObjectStore) -> None:
    await store.put(KEY, b"first")
    with pytest.raises(ObjectExistsError):
        await store.put(KEY, b"second")
    assert await read(store, KEY) == b"first"
    await store.put(KEY, b"second", overwrite=True)
    assert await read(store, KEY) == b"second"


async def test_only_one_of_two_writers_wins(store: LocalFsObjectStore) -> None:
    results = await asyncio.gather(*(store.put(KEY, str(i).encode() * 9) for i in range(8)), return_exceptions=True)
    won = [i for i, r in enumerate(results) if isinstance(r, StoredObject)]
    assert len(won) == 1
    assert all(isinstance(r, ObjectExistsError) for i, r in enumerate(results) if i not in won)
    assert await read(store, KEY) == str(won[0]).encode() * 9


async def test_a_broken_upload_leaves_nothing(store: LocalFsObjectStore, tmp_path: Path) -> None:
    async def interrupted() -> AsyncIterator[bytes]:
        yield b"half"
        raise ConnectionResetError("client left")

    with pytest.raises(ObjectStoreError):
        await store.put(KEY, interrupted())
    with pytest.raises(ObjectTooLargeError):
        await store.put(KEY, chunks(b"x" * 60, b"x" * 60), max_bytes=100)
    assert (await store.stat(KEY), leftovers(tmp_path)) == (None, [])
    assert (await store.put(KEY, b"x" * 100, max_bytes=100)).size == 100


async def test_uploads_of_a_dead_process_are_swept(tmp_path: Path) -> None:
    uploads = tmp_path / "objects" / ".uploads"
    uploads.mkdir(parents=True)
    for name, age in (("old", 2 * 86400), ("running", 60)):
        (uploads / name).write_bytes(b"half")
        moment = (uploads / name).stat().st_mtime - age
        os.utime(uploads / name, (moment, moment))
    await LocalFsObjectStore(tmp_path / "objects").put(KEY, b"x")
    assert [p.name for p in leftovers(tmp_path)] == ["running"]


@pytest.mark.parametrize(
    "key",
    [
        "",
        "/etc/passwd",
        "../x",
        "a/../../x",
        "a//b",
        "a/./b",
        ".uploads/x",
        "a\\b",
        "a\x00b",
        "نام.pdf",
        "a/" * 300 + "a",
    ],
)
async def test_unsafe_keys_are_refused(store: LocalFsObjectStore, key: str) -> None:
    with pytest.raises(ValueError, match="invalid object key"):
        check_key(key)
    with pytest.raises(ValueError, match="invalid object key"):
        await store.put(key, b"x")
    with pytest.raises(ValueError, match="invalid object key"):
        await read(store, key)


def test_tenant_keys_stay_in_their_tenant() -> None:
    tenant = uuid4()
    assert tenant_key(tenant, "attachment", "x.bin") == f"t/{tenant}/attachment/x.bin"
    for parts in ((), ("..", "other"), ("",)):
        with pytest.raises(ValueError, match="object key"):
            tenant_key(tenant, *parts)


async def test_storage_trouble_is_one_error(tmp_path: Path) -> None:
    (tmp_path / "objects").write_bytes(b"a file where a directory is needed")
    store = LocalFsObjectStore(tmp_path / "objects")
    for call in (store.put(KEY, b"x"), store.stat(KEY), store.delete(KEY), read(store, KEY)):
        with pytest.raises(ObjectStoreError):
            await call


def test_the_store_follows_the_settings(tmp_path: Path) -> None:
    def settings(**values: Any) -> Settings:
        return Settings.model_construct(object_store=ObjectStoreSettings.model_construct(**values))

    assert isinstance(object_store_for(settings(kind="fs", fs_root=tmp_path)), LocalFsObjectStore)
    with pytest.raises(ObjectStoreError, match="s3"):
        object_store_for(settings(kind="s3"))


async def test_a_listing_stays_under_its_prefix(store: LocalFsObjectStore, tmp_path: Path) -> None:
    keys = ["t/a/2026/03/x", "t/a/2026/03/y", "t/a/2026/04/z", "t/ab/2026/03/w"]
    for key in keys:
        await store.put(key, b"abc")

    async def listed(prefix: str) -> list[tuple[str, int]]:
        return sorted([(found.key, found.size) async for found in store.listing(prefix)])

    assert await listed("t/a/2026/03") == [("t/a/2026/03/x", 3), ("t/a/2026/03/y", 3)]
    assert [key for key, _ in await listed("t/a")] == keys[:3]
    assert await listed("t/nothing") == []
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "secret").write_bytes(b"x")
    (tmp_path / "objects/t/a/2026/03/link").symlink_to(tmp_path / "outside" / "secret")
    (tmp_path / "objects/t/a/2026/dir").symlink_to(tmp_path / "outside")
    assert [key for key, _ in await listed("t/a")] == keys[:3]
    for wrong in ("../outside", "/etc", "t//a", ""):
        with pytest.raises(ValueError, match="invalid object key"):
            await listed(wrong)
