"""ساخت جریانی بستهٔ امضاشده و فهرست پرونده‌های بیرون از manifest (بستهٔ `.hkx`)."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from typing import Any

import pytest
from tests.support.clock import FrozenClock
from tests.support.signing import NOW, Authority, rezip

from hesabketab.kernel.security.hksb import HksbArchive, HksbKind, HksbLimits, HksbWriter
from hesabketab.kernel.security.signing import Refusal, SigningPurpose, UntrustedDocumentError

pytestmark = pytest.mark.inv("INV-OPS-07")
CLOCK = FrozenClock(NOW)
INDEX = "files/index.jsonl"


@pytest.fixture(scope="module")
def authority() -> Authority:
    return Authority()


def written(
    authority: Authority,
    files: dict[str, bytes],
    *,
    listed: list[dict[str, Any]] | None = None,
    index: str | None = INDEX,
    **manifest: Any,
) -> bytes:
    """`files` زیر `files/` در فهرست جدا می‌آیند؛ `listed` همان فهرست را عوض می‌کند."""
    online = authority.online[SigningPurpose.EXPORT]
    writer, blob = HksbWriter(), b""
    attached = {path: body for path, body in files.items() if path.startswith("files/")}
    entries = listed if listed is not None else [entry(path, body) for path, body in attached.items()]
    lines = b"".join(json.dumps(e).encode() + b"\n" for e in entries)
    for path, body in {**files, **({INDEX: lines} if attached or listed is not None else {})}.items():
        writer.open(path)
        for start in range(0, len(body), 7):
            writer.write(body[start : start + 7])
            blob += writer.take()
        file = writer.close(listed=path not in attached)
        assert (file.path, file.size, file.sha256) == (path, len(body), hashlib.sha256(body).hexdigest())
    head = {"format": "hkx/1", "signed_at": NOW, "signature": {"key_id": online.kid, "alg": "Ed25519"}} | manifest
    writer.finish(head | ({"file_index": index} if index else {}), online.pair.sign)
    return blob + writer.take()


def entry(path: str, body: bytes) -> dict[str, Any]:
    return {"path": path, "bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()}


def opened(authority: Authority, blob: bytes, **options: Any) -> dict[str, bytes]:
    with HksbArchive(io.BytesIO(blob), authority.keyring(), kind=HksbKind.EXPORT, clock=CLOCK, **options) as archive:
        return {path: b"".join(archive.stream(path)) for path in archive.files}


def refused(authority: Authority, blob: bytes, **options: Any) -> Refusal:
    with pytest.raises(UntrustedDocumentError) as error:
        opened(authority, blob, **options)
    return error.value.reason


FILES = {"data/core.branch.jsonl.gz": b"rows", "files/a": b"first file", "files/b": b""}


def test_what_goes_in_piece_by_piece_comes_out(authority: Authority) -> None:
    found = opened(authority, written(authority, FILES))
    assert {path: found[path] for path in FILES} == FILES
    assert found.keys() - FILES.keys() == {INDEX}


def test_the_same_content_gives_the_same_bytes(authority: Authority) -> None:
    assert written(authority, FILES) == written(authority, FILES)


def test_a_file_outside_the_manifest_is_protected_too(authority: Authority) -> None:
    """پیوست در manifest نیست، ولی hash آن در فهرستی است که خودش امضا شده است."""
    blob = written(authority, FILES)
    for change in ({"files/a": b"FIRST file"}, {"files/a": None}, {"files/c": b"new"}, {INDEX: b""}):
        assert refused(authority, rezip(blob, change)) is Refusal.CONTENT_MISMATCH, change


def test_a_wrong_index_is_refused(authority: Authority) -> None:
    good = [entry(path, FILES[path]) for path in ("files/a", "files/b")]
    wrong: dict[str, list[dict[str, Any]]] = {
        "twice": [*good, good[0]],
        "a file of the manifest": [*good, entry("data/core.branch.jsonl.gz", b"rows")],
        "itself": [*good, entry(INDEX, b"")],
        "outside": [*good, entry("files/../x", b"")],
        "no size": [{"path": "files/a", "sha256": "0" * 64}, good[1]],
    }
    for name, listed in wrong.items():
        assert refused(authority, written(authority, FILES, listed=listed)) in {
            Refusal.MALFORMED, Refusal.CONTENT_MISMATCH, Refusal.UNSAFE_ARCHIVE,
        }, name  # fmt: skip
    assert refused(authority, written(authority, FILES, index=None)) is Refusal.CONTENT_MISMATCH
    assert refused(authority, written(authority, FILES, index="files/none")) is Refusal.MALFORMED


def test_only_an_export_has_a_separate_index(authority: Authority) -> None:
    package = authority.package(attributes={"file_index": "payload/a"})
    with pytest.raises(UntrustedDocumentError) as error:
        HksbArchive(io.BytesIO(package), authority.keyring(), kind=HksbKind.RULES, clock=CLOCK)
    assert error.value.reason is Refusal.MALFORMED


def test_the_limits_hold_for_the_index(authority: Authority) -> None:
    blob = written(authority, FILES)
    assert refused(authority, blob, limits=HksbLimits(entries=3)) is Refusal.UNSAFE_ARCHIVE
    assert refused(authority, blob, limits=HksbLimits(total_bytes=16)) is Refusal.UNSAFE_ARCHIVE


@pytest.mark.parametrize("path", ["../x", "/x", "a//b", "a\\b", "manifest.json", "manifest.sig", ""])
def test_the_writer_refuses_an_unsafe_name(path: str) -> None:
    writer = HksbWriter()
    with pytest.raises(ValueError, match="cannot start"):
        writer.open(path)
    writer.discard()


def test_one_file_at_a_time() -> None:
    writer = HksbWriter()
    with pytest.raises(ValueError, match="no file is open"):
        writer.write(b"x")
    writer.open("files/a")
    with pytest.raises(ValueError, match="cannot start"):
        writer.open("files/b")
    writer.discard()  # بستهٔ نیمه‌کاره بی هیچ خروجی و هشدار رها می‌شود
    writer.discard()
    assert writer.take() == b""


def test_a_link_in_the_archive_is_refused(authority: Authority) -> None:
    out = io.BytesIO(written(authority, FILES))
    with zipfile.ZipFile(out) as archive:
        entries = [(info, archive.read(info)) for info in archive.infolist()]
    linked = io.BytesIO()
    with zipfile.ZipFile(linked, "w") as archive:
        for info, body in entries:
            if info.filename == "files/a":
                info.external_attr = 0o120777 << 16
            archive.writestr(info, body)
    assert refused(authority, linked.getvalue()) is Refusal.UNSAFE_ARCHIVE
