"""`LocalKeyManager`: نگهدارندهٔ کلید نصب بی OpenBao (On-prem، لبه، توسعه؛ ۰۱ §۵-۲۱).

یک کلید اصلی ۳۲ بایتی در پرونده‌ای با دسترسی `0600` است. KEK هر مستأجر با HKDF-SHA256 از کلید اصلی، شناسهٔ مستأجر و
نسخه مشتق می‌شود و هیچ‌جا ذخیره نمی‌شود؛ پس کیت بازیابی با همان کلید اصلی همهٔ رازها را باز می‌کند. پروندهٔ وضعیت کنار
آن فقط شمارهٔ نسخهٔ جاری و نشان نابودی هر مستأجر را دارد، نه هیچ کلیدی.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import stat
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, override
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from hesabketab.kernel.security._files import exclusive, replace_file
from hesabketab.kernel.security.keys import (
    NONCE_BYTES,
    KeyDestroyedError,
    KeyManager,
    KeyManagerError,
    KeyPurpose,
    SealAad,
    SealedBlob,
    UnsealError,
)

if TYPE_CHECKING:  # `hk` باید با کد خطای کهنه هم بالا بیاید تا `hk codegen` آن را بسازد؛ settings به ErrorCode می‌رسد
    from hesabketab.kernel.settings import Settings

__all__ = [
    "DEFAULT_MASTER_KEY_FILE",
    "KekState",
    "LocalKeyManager",
    "create_master_key",
    "key_manager_for",
    "read_master_key",
]

DEFAULT_MASTER_KEY_FILE = Path("/etc/hesabketab/secrets/master.key")
MASTER_KEY_BYTES = 32
INSTALL_KEY_ID = "hk-install"
_TENANT_KEY_PREFIX = "hk-tenant-"
_KEK_INFO = b"hesabketab/local-kms/kek/v1"
_MAX_PLAINTEXT = 1 << 20  # راز کلید یا توکن است، نه پرونده


def create_master_key(path: Path) -> None:
    """کلید اصلی تازه. پروندهٔ موجود هرگز بازنویسی نمی‌شود: همهٔ رازهای نصب با آن گم می‌شوند."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise KeyManagerError(f"{path} already exists; a master key is never replaced") from None
    with os.fdopen(fd, "wb") as out:
        out.write(secrets.token_hex(MASTER_KEY_BYTES).encode() + b"\n")
        out.flush()
        os.fsync(out.fileno())


def read_master_key(path: Path) -> bytes:
    """کلید اصلی، ۶۴ رقم مبنای شانزده. پرونده‌ای که گروه یا دیگران بتوانند بخوانند پذیرفته نیست."""
    try:
        with path.open("rb") as source:
            mode = os.fstat(source.fileno()).st_mode
            raw = source.read(4 * MASTER_KEY_BYTES)
    except OSError as exc:
        raise KeyManagerError(f"cannot read the master key file {path}: {exc.strerror}") from None
    if sys.platform != "win32" and stat.S_IMODE(mode) & 0o077:
        raise KeyManagerError(f"{path} must not be readable by group or others (chmod 600)")
    try:
        key = bytes.fromhex(raw.decode("ascii").strip())
    except ValueError:
        key = b""
    if len(key) != MASTER_KEY_BYTES:
        raise KeyManagerError(f"{path} does not hold a {MASTER_KEY_BYTES}-byte key in hexadecimal")
    return key


class KekState:
    """نسخهٔ جاری KEK و نشان نابودی هر مستأجر. نبود پرونده یعنی همه در نسخهٔ یک و هیچ‌کدام نابود نشده."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def current(self, tenant_id: UUID) -> int:
        """نسخه‌ای که راز تازه با آن مهر می‌شود. مستأجر نابودشده خطاست."""
        entry = self._read().get(str(tenant_id), {})
        if entry.get("destroyed"):
            raise KeyDestroyedError(f"the key of tenant {tenant_id} has been destroyed")
        return int(entry.get("version", 1))

    def rotate(self, tenant_id: UUID) -> int:
        def bump(entry: dict[str, Any]) -> dict[str, Any]:
            return {"version": int(entry.get("version", 1)) + 1}

        return int(self._update(tenant_id, bump)["version"])

    def destroy(self, tenant_id: UUID) -> None:
        """نابودی دوباره بی‌اثر است: job پاک‌سازی مستأجر دست‌کم یک بار اجرا می‌شود، نه دقیقاً یک بار."""

        def destroyed(entry: dict[str, Any]) -> dict[str, Any]:
            return {"version": int(entry.get("version", 1)), "destroyed": True}

        self._update(tenant_id, destroyed, even_destroyed=True)

    def _read(self) -> dict[str, dict[str, Any]]:
        try:
            doc = json.loads(self._path.read_bytes())
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            # خواندن نادرست نباید مستأجر نابودشده را زنده کند
            raise KeyManagerError(f"cannot read the key state file {self._path}") from exc
        tenants = doc.get("tenants") if isinstance(doc, dict) else None
        if not isinstance(tenants, dict):
            raise KeyManagerError(f"the key state file {self._path} is malformed")
        return tenants

    def _update(
        self, tenant_id: UUID, change: Callable[[dict[str, Any]], dict[str, Any]], *, even_destroyed: bool = False
    ) -> dict[str, Any]:
        try:
            with exclusive(self._path):
                tenants = self._read()
                entry = tenants.get(str(tenant_id), {})
                if entry.get("destroyed") and not even_destroyed:
                    raise KeyDestroyedError(f"the key of tenant {tenant_id} has been destroyed")
                tenants[str(tenant_id)] = changed = change(entry)
                replace_file(self._path, json.dumps({"format": 1, "tenants": tenants}, sort_keys=True).encode())
        except OSError as exc:
            raise KeyManagerError(f"cannot write the key state file {self._path}: {exc.strerror}") from exc
        return changed


class LocalKeyManager(KeyManager):
    def __init__(self, master_key: bytes, state: KekState) -> None:
        if len(master_key) != MASTER_KEY_BYTES:
            raise KeyManagerError(f"the master key must be {MASTER_KEY_BYTES} bytes")
        self._master = master_key
        self._state = state

    @classmethod
    def from_file(cls, path: Path = DEFAULT_MASTER_KEY_FILE) -> LocalKeyManager:
        return cls(read_master_key(path), KekState(path.with_name("tenant-keks.json")))

    @override
    async def seal(self, tenant_id: UUID | None, purpose: KeyPurpose, plaintext: bytes, aad: SealAad) -> SealedBlob:
        _same_tenant(tenant_id, aad)
        if len(plaintext) > _MAX_PLAINTEXT:
            raise ValueError("a sealed secret is at most 1 MiB")
        version = await self._version(tenant_id)
        key_id = _key_id(tenant_id)
        bound = aad.bind(purpose, kms="local", key_id=key_id, key_version=version)
        dek = AESGCM.generate_key(bit_length=256)
        nonce, wrap_nonce = secrets.token_bytes(NONCE_BYTES), secrets.token_bytes(NONCE_BYTES)
        return SealedBlob(
            kms="local",
            key_id=key_id,
            key_version=version,
            alg="AES-256-GCM",
            nonce=nonce,
            wrapped_dek=wrap_nonce + AESGCM(self._kek(key_id, version)).encrypt(wrap_nonce, dek, bound),
            ciphertext=AESGCM(dek).encrypt(nonce, plaintext, bound),
        )

    @override
    async def unseal(self, tenant_id: UUID | None, purpose: KeyPurpose, blob: SealedBlob, aad: SealAad) -> bytes:
        _same_tenant(tenant_id, aad)
        await self._version(tenant_id)  # کلید نابودشده
        key_id = _key_id(tenant_id)
        if blob.kms != "local" or blob.key_id != key_id:
            raise UnsealError("the secret was not sealed here for this owner")
        bound = aad.bind(purpose, kms="local", key_id=key_id, key_version=blob.key_version)
        wrap_nonce, wrapped = blob.wrapped_dek[:NONCE_BYTES], blob.wrapped_dek[NONCE_BYTES:]
        try:
            dek = AESGCM(self._kek(key_id, blob.key_version)).decrypt(wrap_nonce, wrapped, bound)
            return AESGCM(dek).decrypt(blob.nonce, blob.ciphertext, bound)
        except (InvalidTag, ValueError):
            raise UnsealError("the secret cannot be opened with this key and place") from None

    @override
    async def rotate_tenant_kek(self, tenant_id: UUID) -> int:
        return await asyncio.to_thread(self._state.rotate, tenant_id)

    @override
    async def destroy_tenant_kek(self, tenant_id: UUID) -> None:
        await asyncio.to_thread(self._state.destroy, tenant_id)

    async def _version(self, tenant_id: UUID | None) -> int:
        return 1 if tenant_id is None else await asyncio.to_thread(self._state.current, tenant_id)

    def _kek(self, key_id: str, version: int) -> bytes:
        info = b"\x00".join((_KEK_INFO, key_id.encode(), str(version).encode()))
        return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(self._master)


def _key_id(tenant_id: UUID | None) -> str:
    return INSTALL_KEY_ID if tenant_id is None else f"{_TENANT_KEY_PREFIX}{tenant_id}"


def _same_tenant(tenant_id: UUID | None, aad: SealAad) -> None:
    if aad.tenant_id != tenant_id:
        raise ValueError("SealAad belongs to another tenant")


def key_manager_for(settings: Settings) -> KeyManager:
    """نگهدارندهٔ کلید طبق `settings.kms`. آداپتر OpenBao با نخستین سرور آزمایشی می‌آید و تا آن زمان SaaS بالا
    نمی‌آید.
    """
    if settings.kms.kind != "local":
        raise KeyManagerError(f"no key manager for kms.kind={settings.kms.kind} in this build")
    return LocalKeyManager.from_file(settings.kms.master_key_file)
