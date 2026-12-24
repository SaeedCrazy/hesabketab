"""زنجیرهٔ کلید امضا: دو ریشه از سه، بی برگشت، هر کلید فقط برای کار و زمان خودش (INV-OPS-07)."""

from __future__ import annotations

import contextlib
import json
import multiprocessing
import threading
from base64 import b64decode, b64encode
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from tests.support.clock import FrozenClock
from tests.support.signing import NOW, Authority, KeyPair, Online
from tests.support.vectors import vectors

from hesabketab.kernel.security.roots import PRODUCTION_ROOTS, read_roots, trusted_roots
from hesabketab.kernel.security.signing import (
    FileKeyringStore,
    Keyring,
    Refusal,
    RootKey,
    SigningPurpose,
    UntrustedDocumentError,
    strict_json,
    verify_detached,
    verify_with_key,
)
from hesabketab.kernel.settings import Deployment

pytestmark = pytest.mark.inv("INV-OPS-07")
DOCUMENT = b'{"rules": 7}'


@pytest.fixture
def authority() -> Authority:
    return Authority()


def refusal(call: Callable[[], object]) -> Refusal:
    with pytest.raises(UntrustedDocumentError) as error:
        call()
    return error.value.reason


def test_ed25519_agrees_with_rfc_8032() -> None:
    """شاهد مستقل: بردار دوم بخش ۷.۱ همان RFC."""
    public = bytes.fromhex("3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c")
    signature = bytes.fromhex(
        "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
        "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"
    )
    verify_with_key(b"\x72", signature, public)
    assert refusal(lambda: verify_with_key(b"\x73", signature, public)) is Refusal.BAD_SIGNATURE


# ---------------------------------------------------------------- keyring


def test_keyring_requires_two_roots(authority: Authority) -> None:
    document = authority.document()

    def verify(signatures: bytes) -> Keyring:
        return Keyring.verify(document, signatures, roots=authority.roots)

    assert verify(authority.signatures(document)).version == 1
    assert verify(authority.signatures(document, ["root-3", "root-1"])).version == 1
    for signers in ([], ["root-1"], ["root-1", "root-1"]):  # یک ریشه دو بار شمرده نمی‌شود
        assert refusal(lambda signers=signers: verify(authority.signatures(document, signers))) is Refusal.TOO_FEW_ROOTS  # type: ignore[misc]
    stranger = Authority()
    mixed = json.loads(authority.signatures(document, ["root-1"]))
    mixed["signatures"] += json.loads(stranger.signatures(document, ["root-2"]))["signatures"]  # همان نام، کلید دیگر
    mixed["signatures"].append({"root": "root-3", "sig": "***"})
    mixed["signatures"].append({"root": "unknown", "sig": ""})
    assert refusal(lambda: verify(json.dumps(mixed).encode())) is Refusal.TOO_FEW_ROOTS
    changed = document.replace(b'"version":1', b'"version":9')
    signatures = authority.signatures(document)
    assert refusal(lambda: Keyring.verify(changed, signatures, roots=authority.roots)) is Refusal.TOO_FEW_ROOTS


def test_a_build_with_too_few_roots_trusts_nothing(authority: Authority) -> None:
    document = authority.document()
    signatures = authority.signatures(document)
    for roots in ((), authority.roots[:1]):
        call = lambda roots=roots: Keyring.verify(document, signatures, roots=roots)  # noqa: E731
        assert refusal(call) is Refusal.TOO_FEW_ROOTS
    twin = replace(authority.roots[0], name="root-9")
    with pytest.raises(ValueError, match="distinct"):
        Keyring.verify(document, signatures, roots=(*authority.roots, twin))


def test_keyring_rollback_rejected(authority: Authority, tmp_path: Path) -> None:
    second = authority.keyring(2)
    third = authority.document(3, revoked=["rules-2026-a"])
    newer = second.successor(third, authority.signatures(third))
    assert (newer.version, set(newer.revoked)) == (3, {"rules-2026-a"})
    assert second.successor(second.document, second.signatures) is second
    for older in (authority.document(1), authority.document(2, revoked=["license-2026-a"])):
        assert refusal(lambda older=older: second.successor(older, authority.signatures(older))) is Refusal.ROLLBACK  # type: ignore[misc]
    store = FileKeyringStore(tmp_path / "state" / "keyring", roots=authority.roots)
    assert store.load() is None
    for version in (1, 3, 3):
        document = authority.document(version)
        assert store.accept(document, authority.signatures(document)).version == version
    old = authority.document(2)
    again = FileKeyringStore(tmp_path / "state" / "keyring", roots=authority.roots)  # پس از راه‌اندازی دوباره
    assert refusal(lambda: again.accept(old, authority.signatures(old))) is Refusal.ROLLBACK
    loaded = again.load()
    assert loaded is not None
    assert loaded.version == 3


def _accept(path: Path, roots: tuple[RootKey, ...], document: bytes, signatures: bytes, barrier: Any) -> None:
    store = FileKeyringStore(path, roots=roots)
    barrier.wait()
    with contextlib.suppress(UntrustedDocumentError):
        store.accept(document, signatures)


@pytest.mark.parametrize("workers", ["threads", "processes"])
def test_two_accepts_at_once_never_bring_an_older_keyring_back(
    authority: Authority, tmp_path: Path, workers: str
) -> None:
    """نسخهٔ ۳ کلیدی را باطل کرده است؛ پذیرش هم‌زمان نسخهٔ ۲ نباید آن را از پرونده پاک کند."""
    second, third = authority.document(2), authority.document(3, revoked=["rules-2026-a"])
    context = multiprocessing.get_context("spawn")
    for turn in range(40 if workers == "threads" else 3):
        path = tmp_path / f"state-{turn}" / "keyring"
        barrier = threading.Barrier(2) if workers == "threads" else context.Barrier(2)
        run: Any = threading.Thread if workers == "threads" else context.Process
        both = [
            run(target=_accept, args=(path, authority.roots, d, authority.signatures(d), barrier))
            for d in (second, third)
        ]
        for one in both:
            one.start()
        for one in both:
            one.join(30)
        stored = FileKeyringStore(path, roots=authority.roots).load()
        assert stored is not None
        assert (stored.version, set(stored.revoked)) == (3, {"rules-2026-a"})


def test_the_comparison_happens_inside_the_lock(
    authority: Authority, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """بی تکیه بر بخت: پذیرندهٔ نسخهٔ ۲ درست پیش از نوشتن می‌ایستد و پذیرندهٔ نسخهٔ ۳ در همان لحظه می‌رسد."""
    path = tmp_path / "keyring"
    slow, fast = (FileKeyringStore(path, roots=authority.roots) for _ in range(2))
    second, third = authority.document(2), authority.document(3)
    write, others = slow._save, []

    def save(keyring: Keyring) -> None:
        other = threading.Thread(target=fast.accept, args=(third, authority.signatures(third)))
        other.start()
        others.append(other)
        other.join(0.5)  # با قفل هنوز منتظر است؛ بی قفل نسخهٔ ۳ را نوشته است
        write(keyring)

    monkeypatch.setattr(slow, "_save", save)
    assert slow.accept(second, authority.signatures(second)).version == 2
    others[0].join(30)
    stored = fast.load()
    assert stored is not None
    assert stored.version == 3


@pytest.mark.parametrize("content", [b"[]", b"{}", b'{"keyring": "AA", "signatures": 5}', b"garbage"])
def test_a_changed_store_file_is_refused(authority: Authority, tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "keyring"
    path.write_bytes(content)
    assert refusal(FileKeyringStore(path, roots=authority.roots).load) is Refusal.MALFORMED


def test_a_stored_keyring_is_verified_again(authority: Authority, tmp_path: Path) -> None:
    path = tmp_path / "keyring"
    store = FileKeyringStore(path, roots=authority.roots)
    document = authority.document()
    store.accept(document, authority.signatures(document))
    saved = json.loads(path.read_text())
    saved["keyring"] = b64encode(document.replace(b'"version":1', b'"version":8')).decode()
    path.write_text(json.dumps(saved))
    assert refusal(store.load) is Refusal.TOO_FEW_ROOTS


def _key(**changes: Any) -> dict[str, Any]:
    return Online("rules-x", SigningPurpose.RULES, KeyPair()).entry() | changes


@pytest.mark.parametrize(
    "changes",
    [
        {"version": 0},
        {"version": True},
        {"version": "2"},
        {"keys": {}},
        {"keys": [_key(kid="BAD KID")]},
        {"keys": [_key(kid="twice"), _key(kid="twice")]},
        {"keys": [_key(alg="RSA")]},
        {"keys": [_key(pub="AAAA")]},
        {"keys": [_key(pub="?")]},
        {"keys": [_key(pub=5)]},
        {"keys": [_key(purpose="everything")]},
        {"keys": [_key(not_after="2020-01-01")]},
        {"keys": [_key(not_before=5)]},
        {"keys": [_key(not_before="soon")]},
        {"keys": [_key(not_after="9999-12-31")]},  # یک روز پس از آن، تاریخ نیست
        {"keys": [_key(not_before="0001-01-01T00:00:00+05:00")]},
        {"issued_at": "9999-12-31T23:59:59-05:00"},
        {"keys": ["text"]},
        {"revoked": "rules-x"},
        {"issued_at": "yesterday"},
    ],
)
def test_a_malformed_keyring_is_refused_whoever_signed_it(authority: Authority, changes: dict[str, Any]) -> None:
    document = authority.document(**({"version": 1} | changes))
    signatures = authority.signatures(document)
    assert refusal(lambda: Keyring.verify(document, signatures, roots=authority.roots)) is Refusal.MALFORMED


@pytest.mark.parametrize(
    "signatures",
    [
        b"[]", b"{}", b'{"signatures": 5}', b'{"signatures": [5]}', b"\xff", b"{",
        json.dumps({"signatures": [{"root": "root-1", "sig": ""}] * 33}).encode(),
    ],
)  # fmt: skip
def test_a_malformed_signature_list_is_refused(authority: Authority, signatures: bytes) -> None:
    document = authority.document()
    assert refusal(lambda: Keyring.verify(document, signatures, roots=authority.roots)) is Refusal.MALFORMED


def test_a_huge_keyring_is_refused_unread(authority: Authority) -> None:
    assert refusal(lambda: Keyring.verify(b" " * 300_000, b"", roots=authority.roots)) is Refusal.MALFORMED


# ---------------------------------------------------------------- امضای جدا


def test_rejects_unsigned_or_tampered(authority: Authority) -> None:
    keyring, clock = authority.keyring(), FrozenClock(NOW)
    key = authority.online[SigningPurpose.RULES]
    signature = key.pair.sign(DOCUMENT)

    def verify(document: bytes = DOCUMENT, sig: bytes = signature, kid: str = key.kid, **options: Any) -> None:
        purpose = options.get("purpose", SigningPurpose.RULES)
        verify_detached(document, sig, kid, keyring, purpose=purpose, clock=clock)

    verify()
    assert refusal(lambda: verify(DOCUMENT + b" ")) is Refusal.BAD_SIGNATURE
    assert refusal(lambda: verify(sig=b"")) is Refusal.BAD_SIGNATURE
    assert refusal(lambda: verify(sig=signature[:-1] + bytes([signature[-1] ^ 1]))) is Refusal.BAD_SIGNATURE
    assert refusal(lambda: verify(sig=KeyPair().sign(DOCUMENT))) is Refusal.BAD_SIGNATURE
    assert refusal(lambda: verify(kid="rules-2020-z")) is Refusal.UNKNOWN_KEY
    assert refusal(lambda: verify(purpose=SigningPurpose.RELEASE)) is Refusal.WRONG_PURPOSE
    release = authority.online[SigningPurpose.RELEASE]
    assert refusal(lambda: verify(sig=release.pair.sign(DOCUMENT), kid=release.kid)) is Refusal.WRONG_PURPOSE


@pytest.mark.parametrize(
    ("at", "reason"),
    [
        (datetime(2025, 12, 31, 23, 59, 59, tzinfo=UTC), Refusal.NOT_YET_VALID),
        (datetime(2026, 1, 1, tzinfo=UTC), None),
        (datetime(2027, 12, 31, 23, 59, 59, tzinfo=UTC), None),  # روز پایان هم معتبر است
        (datetime(2028, 1, 1, tzinfo=UTC), Refusal.EXPIRED),
    ],
)
def test_a_key_is_valid_only_in_its_time(authority: Authority, at: datetime, reason: Refusal | None) -> None:
    keyring, key = authority.keyring(), authority.online[SigningPurpose.LICENSE]

    def verify() -> None:
        verify_detached(DOCUMENT, key.pair.sign(DOCUMENT), key.kid, keyring, purpose=key.purpose, at=at)

    if reason is None:
        verify()
    else:
        assert refusal(verify) is reason


def test_a_revoked_key_signs_nothing(authority: Authority) -> None:
    key = authority.online[SigningPurpose.EXPORT]
    keyring = authority.keyring(5, revoked=[key.kid])
    call = lambda: keyring.key(key.kid, SigningPurpose.EXPORT, at=NOW - timedelta(days=300))  # noqa: E731
    assert refusal(call) is Refusal.REVOKED  # حتی برای سندی که پیش از ابطال امضا شده است


@pytest.mark.parametrize("raw", [b'{"a": 1, "a": 2}', b'{"a": NaN}', b"\xff\xfe", b"[" * 100_000, b""])
def test_ambiguous_json_is_refused(raw: bytes) -> None:
    assert refusal(lambda: strict_json(raw)) is Refusal.MALFORMED


VECTORS = vectors("signing/ed25519.json")


@pytest.mark.parametrize("case", VECTORS["cases"], ids=lambda c: c["name"])
def test_shared_vectors(case: dict[str, Any]) -> None:
    def call() -> None:
        document, signature, public = b64decode(case["document"]), case["signature"], case["public"]
        verify_with_key(document, bytes.fromhex(signature), bytes.fromhex(public))

    if case["valid"]:
        call()
    else:
        assert refusal(call) is Refusal.BAD_SIGNATURE


# ---------------------------------------------------------------- ریشه‌ها


def test_development_keys_need_an_explicit_flag(tmp_path: Path) -> None:
    developer = Authority(prefix="dev-root")
    document = developer.document()
    signatures = developer.signatures(document)
    assert refusal(lambda: Keyring.verify(document, signatures, roots=developer.roots)) is Refusal.DEVELOPMENT_KEY
    assert Keyring.verify(document, signatures, roots=developer.roots, allow_development=True).allow_development
    real = Authority()
    online = Online("dev-rules", SigningPurpose.RULES, KeyPair())
    document = real.document(keys=[online.entry()])
    call = lambda: Keyring.verify(document, real.signatures(document), roots=real.roots)  # noqa: E731
    assert refusal(call) is Refusal.DEVELOPMENT_KEY


def test_only_dev_and_test_read_a_root_file(tmp_path: Path) -> None:
    developer = Authority(prefix="dev-root")
    path = tmp_path / "roots.json"
    path.write_text(json.dumps({"roots": [{"name": r.name, "pub": r.public.hex()} for r in developer.roots]}))
    assert trusted_roots("test", path) == trusted_roots("dev", path) == read_roots(path) == developer.roots
    real: tuple[Deployment, ...] = ("saas", "onprem", "edge")
    for deployment in real:
        assert trusted_roots(deployment) == PRODUCTION_ROOTS
        assert refusal(partial(trusted_roots, deployment, path)) is Refusal.DEVELOPMENT_KEY
    for content in ("{}", "[]", '{"roots": [{"name": "dev-root-1", "pub": "zz"}]}', '{"roots": 5}'):
        path.write_text(content)
        assert refusal(lambda: read_roots(path)) is Refusal.MALFORMED


def test_no_production_root_is_built_in_before_the_key_ceremony(authority: Authority) -> None:
    """فهرست خالی یعنی نصب واقعی هیچ بسته‌ای را نمی‌پذیرد؛ نه اینکه همه را بپذیرد."""
    assert not any(root.is_development for root in PRODUCTION_ROOTS)
    document = authority.document()
    if len(PRODUCTION_ROOTS) < 2:
        call = lambda: Keyring.verify(document, authority.signatures(document), roots=PRODUCTION_ROOTS)  # noqa: E731
        assert refusal(call) is Refusal.TOO_FEW_ROOTS


@pytest.mark.parametrize(("name", "size"), [("root 1", 32), ("root-1", 31), ("", 32)])
def test_a_root_key_is_a_name_and_32_bytes(name: str, size: int) -> None:
    with pytest.raises(ValueError, match="32-byte"):
        RootKey(name, b"\x01" * size)
