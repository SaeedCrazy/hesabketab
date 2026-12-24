"""ذخیره‌ساز شیء روی دیسک محلی (On-prem، لبه، توسعه). در SaaS آداپتر S3 همین قرارداد را پیاده می‌کند."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import secrets
import time
from collections.abc import AsyncIterable, AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, override

from hesabketab.kernel.settings import Settings
from hesabketab.kernel.storage.objects import (
    ObjectExistsError,
    ObjectMissingError,
    ObjectStat,
    ObjectStore,
    ObjectStoreError,
    ObjectTooLargeError,
    StoredObject,
    check_key,
)

__all__ = ["LocalFsObjectStore", "object_store_for"]

_CHUNK = 1 << 20
_STALE_UPLOAD_S = 24 * 3600


class LocalFsObjectStore(ObjectStore):
    """هر شیء یک پرونده زیر `root`. نوشتن در پوشهٔ `.uploads` همان دیسک و سپس جابه‌جایی اتمی است."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._uploads = root / ".uploads"
        self._swept = False

    @override
    async def put(
        self, key: str, data: bytes | AsyncIterable[bytes], *, max_bytes: int | None = None, overwrite: bool = False
    ) -> StoredObject:
        target = self._path(key)
        temporary = self._uploads / secrets.token_hex(16)
        digest, size = hashlib.sha256(), 0
        try:
            out = await asyncio.to_thread(self._open_upload, temporary)
            try:
                async for chunk in _chunks(data):
                    size += len(chunk)
                    if max_bytes is not None and size > max_bytes:
                        raise ObjectTooLargeError(f"{key}: larger than {max_bytes} bytes")
                    digest.update(chunk)
                    await asyncio.to_thread(out.write, chunk)
                await asyncio.to_thread(_sync, out)
            finally:
                await asyncio.to_thread(out.close)
            await asyncio.to_thread(_publish, temporary, target, overwrite=overwrite)
        except OSError as exc:
            raise ObjectStoreError(f"{key}: {exc.strerror}") from exc
        finally:
            with contextlib.suppress(OSError):
                temporary.unlink(missing_ok=True)
        return StoredObject(key, size, digest.hexdigest())

    @override
    async def get(self, key: str) -> AsyncIterator[bytes]:
        path = self._path(key)
        try:
            source = await asyncio.to_thread(path.open, "rb")
        except FileNotFoundError:
            raise ObjectMissingError(key) from None
        except OSError as exc:
            raise ObjectStoreError(f"{key}: {exc.strerror}") from exc
        try:
            while chunk := await asyncio.to_thread(source.read, _CHUNK):
                yield chunk
        finally:
            source.close()

    @override
    async def delete(self, key: str) -> None:
        try:
            await asyncio.to_thread(self._path(key).unlink, missing_ok=True)
        except OSError as exc:
            raise ObjectStoreError(f"{key}: {exc.strerror}") from exc

    @override
    async def stat(self, key: str) -> ObjectStat | None:
        try:
            found = await asyncio.to_thread(self._path(key).stat)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise ObjectStoreError(f"{key}: {exc.strerror}") from exc
        return ObjectStat(key, found.st_size, datetime.fromtimestamp(found.st_mtime, UTC))

    @override
    async def listing(self, prefix: str) -> AsyncIterator[ObjectStat]:
        folders = [self._path(prefix)]
        while folders:
            entries = await asyncio.to_thread(_entries, folders.pop())
            for path, found in entries:
                if found is None:
                    folders.append(path)
                    continue
                key = path.relative_to(self._root).as_posix()
                yield ObjectStat(key, found.st_size, datetime.fromtimestamp(found.st_mtime, UTC))

    def _path(self, key: str) -> Path:
        return self._root / check_key(key)

    def _open_upload(self, temporary: Path) -> IO[bytes]:
        self._uploads.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not self._swept:
            self._swept = True
            self._sweep()
        return os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb")

    def _sweep(self) -> None:
        """بارگذاری نیمه‌تمام فرایندی که کشته شده است؛ یک بار در هر فرایند."""
        oldest = time.time() - _STALE_UPLOAD_S
        for leftover in self._uploads.iterdir():
            with contextlib.suppress(FileNotFoundError):
                if leftover.stat().st_mtime < oldest:
                    leftover.unlink()


def _entries(folder: Path) -> list[tuple[Path, os.stat_result | None]]:
    """پرونده‌ها با مشخصاتشان و پوشه‌ها با None. پیوند نمادین دنبال نمی‌شود و پروندهٔ همین حالا پاک‌شده نادیده است."""
    found: list[tuple[Path, os.stat_result | None]] = []
    with contextlib.suppress(FileNotFoundError), os.scandir(folder) as entries:
        for entry in entries:
            with contextlib.suppress(FileNotFoundError):
                if entry.is_dir(follow_symlinks=False):
                    found.append((Path(entry.path), None))
                elif entry.is_file(follow_symlinks=False):
                    found.append((Path(entry.path), entry.stat(follow_symlinks=False)))
    return found


async def _chunks(data: bytes | AsyncIterable[bytes]) -> AsyncIterator[bytes]:
    if isinstance(data, bytes):
        yield data
        return
    async for chunk in data:
        yield chunk


def _sync(out: IO[bytes]) -> None:
    out.flush()
    os.fsync(out.fileno())


def _publish(temporary: Path, target: Path, *, overwrite: bool) -> None:
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if overwrite:
        os.replace(temporary, target)
    else:
        try:
            os.link(temporary, target)  # بر خلاف rename، پروندهٔ موجود را بی‌صدا جایگزین نمی‌کند
        except FileExistsError:
            raise ObjectExistsError(str(target.name)) from None
    _sync_directory(target.parent)


def _sync_directory(path: Path) -> None:
    """بی این کار، قطع برق درست پس از پاسخ «ذخیره شد» خود نام پرونده را گم می‌کند."""
    if os.name == "nt":  # ویندوز fsync پوشه ندارد
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def object_store_for(settings: Settings) -> ObjectStore:
    if settings.object_store.kind != "fs":
        raise ObjectStoreError(f"no object store for kind={settings.object_store.kind} in this build")
    return LocalFsObjectStore(settings.object_store.fs_root)
