"""بستهٔ امضاشدهٔ HK: هر تغییر، هر کلید نادرست و هر zip خطرناک یعنی رد کل بسته (INV-OPS-07)."""

from __future__ import annotations

import io
import json
import os
import stat
import struct
import zipfile
from base64 import b64decode
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from tests.support.clock import FrozenClock
from tests.support.signing import FILES, NOW, Authority, KeyPair, rezip
from tests.support.vectors import vectors

from hesabketab.kernel.canonical import jcs
from hesabketab.kernel.security import hksb
from hesabketab.kernel.security.hksb import (
    HksbArchive,
    HksbKind,
    HksbLimits,
    HksbSigner,
    TrustAnchor,
    open_hksb,
    write_hksb,
)
from hesabketab.kernel.security.signing import Keyring, Refusal, RootKey, SigningPurpose, UntrustedDocumentError

pytestmark = pytest.mark.inv("INV-OPS-07")
CLOCK = FrozenClock(NOW)


@pytest.fixture(scope="module")
def authority() -> Authority:
    return Authority()


def refusal(call: Callable[[], object]) -> Refusal:
    with pytest.raises(UntrustedDocumentError) as error:
        call()
    return error.value.reason


def refused(authority: Authority, blob: bytes, *, kind: str = "rules", **options: Any) -> Refusal:
    return refusal(lambda: open_hksb(blob, authority.keyring(), kind=kind, clock=CLOCK, **options))


def test_a_good_package_opens(authority: Authority) -> None:
    content = open_hksb(authority.package(attributes={"version": "1405.1"}), authority.keyring(), kind="rules")
    assert (content.kind, content.trusted, content.signer) == (
        HksbKind.RULES,
        True,
        HksbSigner("online", "rules-2026-a"),
    )
    assert dict(content.files) == FILES
    assert content.manifest["version"] == "1405.1"
    with pytest.raises(TypeError):
        content.manifest["version"] = "x"  # type: ignore[index]


def test_the_same_input_gives_the_same_bytes(authority: Authority) -> None:
    assert authority.package() == authority.package()


@pytest.mark.parametrize("kind", [k for k in HksbKind if k is not HksbKind.HIF])
def test_every_kind_needs_the_key_of_its_own_purpose(authority: Authority, kind: HksbKind) -> None:
    right = hksb._PURPOSE[kind]
    for purpose in SigningPurpose:
        blob = authority.package(kind, purpose=purpose)
        if purpose is right:
            assert open_hksb(blob, authority.keyring(), kind=kind.value).kind is kind
        else:
            assert refused(authority, blob, kind=kind.value) is Refusal.WRONG_PURPOSE


def test_a_package_of_another_kind_is_refused(authority: Authority) -> None:
    """بستهٔ درست با کلید درست، ولی برای کاری دیگر: `install` به جای `update`."""
    blob = authority.package(HksbKind.INSTALL, purpose=SigningPurpose.RELEASE)
    assert refused(authority, blob, kind="update") is Refusal.WRONG_KIND


# ---------------------------------------------------------------- دستکاری


def test_rejects_unsigned_or_tampered(authority: Authority) -> None:
    good = authority.package()
    manifest = zipfile.ZipFile(io.BytesIO(good)).read("manifest.json")
    relisted = json.loads(manifest)
    relisted["files"][0]["bytes"] += 1
    cases: list[tuple[dict[str, bytes | None], Refusal]] = [
        ({"manifest.sig": None}, Refusal.BAD_SIGNATURE),
        ({"manifest.sig": b"\x00" * 64}, Refusal.BAD_SIGNATURE),
        ({"manifest.sig": b"short"}, Refusal.BAD_SIGNATURE),
        ({"manifest.json": None}, Refusal.BAD_SIGNATURE),
        ({"manifest.json": manifest + b"\n"}, Refusal.BAD_SIGNATURE),
        ({"manifest.json": jcs(relisted)}, Refusal.BAD_SIGNATURE),
        ({"manifest.json": b"[]"}, Refusal.MALFORMED),
        ({"manifest.json": b"{}"}, Refusal.BAD_SIGNATURE),
        ({"payload/rules.json": b'{"a":2}'}, Refusal.CONTENT_MISMATCH),  # همان اندازه، محتوای دیگر
        ({"payload/rules.json": b'{"a":22}'}, Refusal.CONTENT_MISMATCH),
        ({"payload/rules.json": None}, Refusal.CONTENT_MISMATCH),
        ({"payload/extra.sql": b"DROP"}, Refusal.CONTENT_MISMATCH),
        ({"readme.txt": b"x"}, Refusal.CONTENT_MISMATCH),
        ({"keyring.json": b"{}"}, Refusal.TOO_FEW_ROOTS),
    ]
    for changes, reason in cases:
        assert refused(authority, rezip(good, changes)) is reason, changes.keys()
    assert refused(authority, b"not a zip") is Refusal.UNSAFE_ARCHIVE
    assert refused(authority, good[: len(good) // 2]) is Refusal.UNSAFE_ARCHIVE


def test_every_single_byte_matters(authority: Authority) -> None:
    """یک بایت عوض‌شده در هر جای بسته: یا رد می‌شود، یا محتوا همان محتوای امضاشده است (بایت بی‌اثر zip)."""
    good, keyring = authority.package(files={"payload/a.txt": b"abc"}), authority.keyring()
    for position in range(len(good)):
        damaged = good[:position] + bytes([good[position] ^ 0x55]) + good[position + 1 :]
        try:
            content = open_hksb(damaged, keyring, kind="rules", clock=CLOCK)
        except UntrustedDocumentError:
            continue
        assert dict(content.files) == {"payload/a.txt": b"abc"}


def test_an_attacker_with_his_own_authority_gets_nowhere(authority: Authority) -> None:
    attacker = Authority()
    assert refused(authority, attacker.package()) is Refusal.BAD_SIGNATURE  # همان kid، کلید دیگر
    with_keyring = attacker.package(keyring=attacker.keyring(99))
    assert refused(authority, with_keyring) is Refusal.TOO_FEW_ROOTS


# ---------------------------------------------------------------- keyring درون بسته


def test_a_newer_keyring_travels_in_the_package(authority: Authority) -> None:
    known, newer = authority.keyring(1), authority.keyring(2, revoked=["license-2026-a"])
    content = open_hksb(authority.package(keyring=newer), known, kind="rules", clock=CLOCK)
    assert (content.keyring.version, set(content.keyring.revoked)) == (2, {"license-2026-a"})
    assert open_hksb(authority.package(), known, kind="rules").keyring is known


def test_keyring_rollback_rejected(authority: Authority) -> None:
    blob = authority.package(keyring=authority.keyring(1))
    call = lambda: open_hksb(blob, authority.keyring(2), kind="rules", clock=CLOCK)  # noqa: E731
    assert refusal(call) is Refusal.ROLLBACK


def test_a_key_revoked_by_the_embedded_keyring_is_refused(authority: Authority) -> None:
    revoking = authority.keyring(2, revoked=["rules-2026-a"])
    assert refused(authority, authority.package(keyring=revoking)) is Refusal.REVOKED


def test_the_time_of_signing_decides_the_validity_of_the_key(authority: Authority) -> None:
    years_later = FrozenClock(NOW + timedelta(days=5 * 365))
    assert open_hksb(authority.package(), authority.keyring(), kind="rules", clock=years_later).trusted
    late = authority.package(signed_at=NOW + timedelta(days=5 * 365))
    assert refused(authority, late) is Refusal.EXPIRED


# ---------------------------------------------------------------- لنگرهای دیگر


def test_a_package_of_an_installation(authority: Authority) -> None:
    pair = KeyPair()
    anchor = TrustAnchor("installation", "inst-1", pair.public, not_after=NOW + timedelta(days=1))
    blob = authority.package(HksbKind.STATE, signer=HksbSigner("installation", "inst-1"), sign=pair.sign)
    content = open_hksb(blob, authority.keyring(), kind="state", anchor=anchor, clock=CLOCK)
    assert (content.trusted, content.signer.kind) == (False, "installation")
    assert refused(authority, blob, kind="state") is Refusal.UNKNOWN_KEY
    for wrong in (
        TrustAnchor("installation", "inst-2", pair.public),
        TrustAnchor("session", "inst-1", pair.public),
    ):
        assert refused(authority, blob, kind="state", anchor=wrong) is Refusal.UNKNOWN_KEY
    thief = TrustAnchor("installation", "inst-1", KeyPair().public)
    assert refused(authority, blob, kind="state", anchor=thief) is Refusal.BAD_SIGNATURE
    expired = TrustAnchor("installation", "inst-1", pair.public, not_after=NOW)
    assert refused(authority, blob, kind="state", anchor=expired) is Refusal.EXPIRED


def test_an_installation_never_signs_rules_or_releases(authority: Authority) -> None:
    pair = KeyPair()
    anchor = TrustAnchor("installation", "inst-1", pair.public)
    for kind in (HksbKind.RULES, HksbKind.UPDATE, HksbKind.INSTALL, HksbKind.LICENSE):
        blob = authority.package(kind, signer=HksbSigner("installation", "inst-1"), sign=pair.sign)
        assert refused(authority, blob, kind=kind.value, anchor=anchor) is Refusal.WRONG_PURPOSE


def test_formats_that_name_their_kind_themselves(authority: Authority) -> None:
    """`hif/1` و `hkx/1` فیلد `kind` ندارند و `hif` hash رمزنوشته را می‌آورد."""
    pair, body = KeyPair(), b"cipher"
    digest = json.loads(
        zipfile.ZipFile(io.BytesIO(authority.package(files={"payload/x": body}))).read("manifest.json")
    )["files"][0]["sha256"]
    manifest = jcs(
        {
            "format": "hif/1",
            "signature": {"alg": "Ed25519", "key_id": "s-1"},
            "files": [{"path": "payload/x", "bytes": len(body), "sha256_plain": "0" * 64, "sha256_cipher": digest}],
        }
    )
    blob = rezip(
        authority.package(files={"payload/x": body}),
        {"manifest.json": manifest, "manifest.sig": pair.sign(manifest)},
    )
    anchor = TrustAnchor("session", "s-1", pair.public)
    content = open_hksb(blob, authority.keyring(), kind="hif", anchor=anchor, clock=CLOCK)
    assert (content.kind, content.trusted, content.files["payload/x"]) == (HksbKind.HIF, False, body)


# ---------------------------------------------------------------- manifest


def signed(authority: Authority, **changes: Any) -> bytes:
    """manifest دلخواه با امضای درست: مدارک نادرست صاحب کلید هم پذیرفته نیست."""
    good = authority.package()
    manifest = json.loads(zipfile.ZipFile(io.BytesIO(good)).read("manifest.json")) | changes
    raw = jcs(manifest)
    return rezip(good, {"manifest.json": raw, "manifest.sig": authority.online[SigningPurpose.RULES].pair.sign(raw)})


ENTRY = {"path": "payload/a", "bytes": 1, "sha256": "0" * 64}


@pytest.mark.parametrize(
    "changes",
    [
        {"files": "all"},
        {"files": ["payload/a"]},
        {"files": [ENTRY | {"path": 5}]},
        {"files": [ENTRY | {"bytes": True}]},
        {"files": [ENTRY | {"bytes": -1}]},
        {"files": [ENTRY | {"sha256": "ABC"}]},
        {"files": [ENTRY | {"path": "etc/passwd"}]},
        {"files": [ENTRY, ENTRY]},
        {"signed_at": "today"},
        {"signed_at": "0001-01-01T00:00:00+05:00"},  # به UTC سال صفر است
        {"signed_at": "9999-12-31T23:59:59-05:00"},
        {"format": "hksb/2"},
        {"format": None},
        {"format": ["hksb/1"]},
    ],
)
def test_a_wrong_listing_is_refused(authority: Authority, changes: dict[str, Any]) -> None:
    assert refused(authority, signed(authority, **changes)) is Refusal.MALFORMED


@pytest.mark.parametrize("kind", [[], {}, 5, None])
def test_a_signer_of_no_kind_is_refused(authority: Authority, kind: Any) -> None:
    """پیش از امضا سنجیده می‌شود؛ پس هر پروندهٔ بی‌امضایی به این‌جا می‌رسد."""
    blob = signed(authority, signer={"kind": kind, "kid": "rules-2026-a"})
    assert refused(authority, blob) is Refusal.WRONG_PURPOSE


def test_the_format_and_the_kind_must_agree(authority: Authority) -> None:
    for form, kind, reason in (
        ("hksb/1.3", "rules", None),
        ("hif/1", "rules", Refusal.WRONG_KIND),
        ("hksb/1", "update", Refusal.WRONG_KIND),
        ("hksb/1", None, Refusal.WRONG_KIND),
    ):
        blob = signed(authority, format=form, kind=kind)
        if reason is None:
            assert open_hksb(blob, authority.keyring(), kind="rules", clock=CLOCK).kind is HksbKind.RULES
        else:
            assert refused(authority, blob) is reason


def test_an_unsigned_manifest_is_not_parsed_when_it_is_large(
    authority: Authority, monkeypatch: pytest.MonkeyPatch
) -> None:
    """یک مبی‌بایت فشرده می‌توانست چهارصد مگابایت شیء بسازد، پیش از آنکه امضایی دیده شود."""
    parsed: list[int] = []

    def parse(raw: bytes) -> Any:
        parsed.append(len(raw))
        return json.loads(raw)

    pair = authority.online[SigningPurpose.RULES].pair
    files = {f"payload/{n:04}": b"" for n in range(600)}
    good = authority.package(files=files)
    manifest = zipfile.ZipFile(io.BytesIO(good)).read("manifest.json")
    assert len(manifest) > 64 << 10
    monkeypatch.setattr(hksb, "strict_json", parse)
    forged = manifest.replace(b'"bytes":0', b'"bytes":1', 1)
    bloated = b'{"x":[' + b"{}," * 300_000 + b"{}]}"
    for raw in (forged, bloated):
        for signature in (b"", b"\x00" * 64, KeyPair().sign(raw)):
            blob = rezip(good, {"manifest.json": raw, "manifest.sig": signature})
            assert refused(authority, blob) is Refusal.BAD_SIGNATURE
    assert parsed == []
    assert open_hksb(good, authority.keyring(), kind="rules", clock=CLOCK).trusted
    assert parsed == [len(manifest)]
    # امضای یک کلید شناختهٔ دیگر فقط اجازهٔ خواندن است، نه پذیرش
    wrong = rezip(good, {"manifest.sig": authority.online[SigningPurpose.EXPORT].pair.sign(manifest)})
    assert refused(authority, wrong) is Refusal.BAD_SIGNATURE
    huge = b'{"x":"' + os.urandom(1 << 20).hex().encode() + b'"}'
    assert refused(authority, rezip(good, {"manifest.json": huge, "manifest.sig": pair.sign(huge)})) is (
        Refusal.UNSAFE_ARCHIVE
    )


def test_a_large_manifest_of_an_agent_opens_with_its_session_key(authority: Authority) -> None:
    """بستهٔ مهاجرت هزاران پرونده دارد و سقف manifest آن شانزده مبی‌بایت است."""
    pair, files = KeyPair(), {f"payload/{n:05}": b"" for n in range(9_900)}
    blob = authority.package(
        HksbKind.HIF, files, signer=HksbSigner("session", "s-1"), sign=pair.sign, attributes={"format": "hif/1.2"}
    )
    assert zipfile.ZipFile(io.BytesIO(blob)).getinfo("manifest.json").file_size > 1 << 20
    anchor = TrustAnchor("session", "s-1", pair.public)
    assert len(open_hksb(blob, authority.keyring(), kind="hif", anchor=anchor, clock=CLOCK).files) == 9_900
    thief = TrustAnchor("session", "s-1", KeyPair().public)
    assert refused(authority, blob, kind="hif", anchor=thief) is Refusal.BAD_SIGNATURE


# ---------------------------------------------------------------- zip خطرناک


def _raw_zip(*entries: tuple[str, bytes, dict[str, Any]]) -> bytes:
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as out:
        for name, content, attributes in entries:
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_DEFLATED
            for key, value in attributes.items():
                setattr(info, key, value)
            out.writestr(info, content)
    return target.getvalue()


@pytest.mark.parametrize(
    "name",
    [
        "../evil", "payload/../../evil", "/etc/passwd", "payload//x", "payload/./x", "C:/x", "a\\b", "payload/x ",
        "payload/x.", "payload/\u202etxt", "payload/" + "x" * 600, "payload/dir/",
    ],
)  # fmt: skip
def test_unsafe_names_are_refused(authority: Authority, name: str) -> None:
    assert refused(authority, _raw_zip((name, b"x", {}))) is Refusal.UNSAFE_ARCHIVE


def test_unsafe_entries_are_refused(authority: Authority, monkeypatch: pytest.MonkeyPatch) -> None:
    symlink = {"external_attr": (stat.S_IFLNK | 0o777) << 16, "create_system": 3}
    assert refused(authority, _raw_zip(("payload/link", b"/etc/passwd", symlink))) is Refusal.UNSAFE_ARCHIVE
    assert refused(authority, _raw_zip(("payload/a", b"1", {}), ("payload/A", b"2", {}))) is Refusal.UNSAFE_ARCHIVE
    with pytest.warns(UserWarning, match="Duplicate name"):
        twice = _raw_zip(("payload/a", b"1", {}), ("payload/a", b"2", {}))
    assert refused(authority, twice) is Refusal.UNSAFE_ARCHIVE
    lzma = _raw_zip(("payload/a", b"1" * 50, {"compress_type": zipfile.ZIP_LZMA}))
    assert refused(authority, lzma) is Refusal.UNSAFE_ARCHIVE
    encrypted = bytearray(_raw_zip(("payload/a", b"1", {})))
    central = encrypted.index(b"PK\x01\x02")
    struct.pack_into("<H", encrypted, central + 8, 1)
    assert refused(authority, bytes(encrypted)) is Refusal.UNSAFE_ARCHIVE


def test_a_zip_bomb_is_refused_before_it_is_opened(authority: Authority) -> None:
    bomb = authority.package(files={"payload/zero": b"\x00" * (20 << 20)})
    assert refused(authority, bomb) is Refusal.UNSAFE_ARCHIVE
    assert refused(authority, bomb, limits=HksbLimits(ratio=2000, total_bytes=1 << 20)) is Refusal.UNSAFE_ARCHIVE
    assert open_hksb(bomb, authority.keyring(), kind="rules", limits=HksbLimits(ratio=2000)).trusted
    many = authority.package(files={f"payload/{n}": b"" for n in range(20)})
    assert refused(authority, many, limits=HksbLimits(entries=10)) is Refusal.UNSAFE_ARCHIVE
    assert refused(authority, authority.package(), limits=HksbLimits(manifest_bytes=10)) is Refusal.UNSAFE_ARCHIVE


def test_a_forged_size_does_not_open_more_than_it_says(authority: Authority) -> None:
    """اندازهٔ اعلام‌شده در zip را هر کسی می‌نویسد؛ سقف واقعی هنگام خواندن اعمال می‌شود."""
    good = authority.package(files={"payload/a": b"a" * 100})
    larger = rezip(good, {"payload/a": b"a" * 5000})
    forged = bytearray(larger)
    for signature, offset in ((b"PK\x03\x04", 22), (b"PK\x01\x02", 24)):
        start = 0
        while (start := forged.find(signature, start)) >= 0:
            if struct.unpack_from("<I", forged, start + offset)[0] == 5000:
                struct.pack_into("<I", forged, start + offset, 100)
            start += 4
    assert refused(authority, bytes(forged)) in {Refusal.CONTENT_MISMATCH, Refusal.UNSAFE_ARCHIVE}


def test_streaming_a_large_file(authority: Authority) -> None:
    body = os.urandom(2_500_000)
    blob = authority.package(files={"payload/big": body})
    with HksbArchive(io.BytesIO(blob), authority.keyring(), kind="rules") as archive:
        assert b"".join(archive.stream("payload/big")) == body
        assert archive.files["payload/big"].size == len(body)
        with pytest.raises(KeyError):
            archive.read("payload/missing")


def test_writing_needs_no_private_key(authority: Authority) -> None:
    seen: list[bytes] = []

    def remote(manifest: bytes) -> bytes:
        seen.append(manifest)
        return authority.online[SigningPurpose.LICENSE].pair.sign(manifest)

    target = io.BytesIO()
    write_hksb(
        target,
        kind=HksbKind.LICENSE,
        signer=HksbSigner("online", "license-2026-a"),
        files={},
        sign=remote,
        signed_at=NOW,
    )
    assert open_hksb(target.getvalue(), authority.keyring(), kind="license").manifest == json.loads(seen[0])


# ---------------------------------------------------------------- بردارهای مشترک


CASES = vectors("signing/hksb.json")


@pytest.mark.parametrize("case", CASES["cases"], ids=lambda c: c["name"])
def test_shared_vectors(case: dict[str, Any]) -> None:
    roots = [RootKey(r["name"], bytes.fromhex(r["pub"])) for r in CASES["roots"]]
    source = CASES["keyrings"][case["keyring"]]
    keyring = Keyring.verify(
        b64decode(source["document"]), b64decode(source["signatures"]), roots=roots, allow_development=True
    )
    blob = b64decode(CASES["packages"][case["package"]])
    if case["refusal"] is not None:
        assert refusal(lambda: open_hksb(blob, keyring, kind=case["kind"], clock=CLOCK)) == case["refusal"]
        return
    content = open_hksb(blob, keyring, kind=case["kind"], clock=CLOCK)
    assert {name: body.decode() for name, body in content.files.items()} == case["files"]
    assert content.keyring.version == case["keyring_version"]
