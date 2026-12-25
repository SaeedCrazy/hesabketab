"""قالب `.hkx`: ردیف‌های فشرده، سقف باز شدن و جعبهٔ رازها."""

from __future__ import annotations

import gzip
import zlib
from collections.abc import AsyncIterator, Iterator
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from hesabketab.core.domain import hkx
from hesabketab.core.domain.hkx import (
    HkxError,
    LineDecoder,
    LineEncoder,
    PackageRecipient,
    SealedSecrets,
    SecretBox,
    attached_file,
)


def packed(*lines: str) -> tuple[bytes, LineEncoder]:
    encoder = LineEncoder()
    body = b"".join(encoder.feed(line) for line in lines)
    return body + encoder.finish(), encoder


def decoded(body: bytes, *, rows: int, size: int, piece: int = 5) -> list[bytes]:
    chunks = (body[i : i + piece] for i in range(0, len(body), piece))
    return list(LineDecoder("data/x", rows=rows, size=size).lines(chunks))


def test_lines_come_back_as_they_went() -> None:
    lines = ['{"a":"سلام"}', "{}", '{"b":"' + "x" * 300_000 + '"}']
    body, encoder = packed(*lines)
    assert (encoder.rows, encoder.bytes) == (3, sum(len(line.encode()) + 1 for line in lines))
    assert [line.decode() for line in decoded(body, rows=3, size=encoder.bytes, piece=1000)] == lines
    assert packed(*lines)[0] == body


def test_more_than_the_manifest_says_is_not_even_opened() -> None:
    """بمب فشرده: ۵۰ مگابایت صفر در چند ده کیلوبایت. پس از چند تکه بریده می‌شود."""
    bomb = gzip.compress(b"0" * (50 << 20))
    opened = 0

    def counted() -> Iterator[bytes]:
        nonlocal opened
        for i in range(0, len(bomb), 512):
            opened += 1
            yield bomb[i : i + 512]

    with pytest.raises(HkxError, match="opens to more than"):
        list(LineDecoder("data/x", rows=1, size=1000).lines(counted()))
    assert opened <= 2


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda b: b[:-9], "cut short"),
        (lambda b: b + b"tail", "data after the end"),
        (lambda b: b + b, "data after the end"),
        (lambda b: b[:12] + bytes([b[12] ^ 0xFF]) + b[13:], "damaged|cut short|opens to more|rows"),
        (lambda _: b"not gzip at all", "damaged"),
        (lambda _: b"", "cut short"),
        (lambda _: gzip.compress(b"{}\n{}"), "cut short"),
    ],
)
def test_a_damaged_stream_is_refused(change: object, message: str) -> None:
    body, encoder = packed("{}", "{}", '{"a":1}')
    with pytest.raises(HkxError, match=message):
        decoded(change(body), rows=3, size=encoder.bytes)  # type: ignore[operator]


def test_the_counts_must_be_exact() -> None:
    body, encoder = packed("{}", "{}")
    for rows, size in ((1, encoder.bytes), (3, encoder.bytes), (2, encoder.bytes + 1)):
        with pytest.raises(HkxError, match="the manifest says"):
            decoded(body, rows=rows, size=size)


def test_a_row_has_a_limit_on_both_sides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hkx, "MAX_LINE", 100)
    with pytest.raises(HkxError, match="the format allows"):
        LineEncoder().feed("x" * 101)
    body = gzip.compress(b"x" * 1000 + b"\n")
    with pytest.raises(HkxError, match="longer than"):
        decoded(body, rows=1, size=1001, piece=1000)


def test_the_place_of_an_attached_file() -> None:
    assert attached_file("core.attachment", "a") == "files/a"
    assert attached_file("migration.upload", "a") == "files/migration.upload/a"


# ---------------------------------------------------------------- جعبهٔ رازها


async def pieces(body: bytes, size: int = 1000) -> AsyncIterator[bytes]:
    for start in range(0, len(body), size):
        yield body[start : start + size]


async def sealed(body: bytes) -> tuple[X25519PrivateKey, SealedSecrets, list[bytes], object]:
    private, export_id = X25519PrivateKey.generate(), uuid4()
    recipient = PackageRecipient(private.public_key().public_bytes_raw())
    box = SecretBox.seal_for(recipient, export_id)
    segments = [part async for part in box.seal(pieces(body))]
    info = SealedSecrets(
        recipient_fingerprint=recipient.fingerprint, ephemeral_public=box.ephemeral.hex(), rows=1, bytes=len(body)
    )
    return private, info, segments, export_id


SEGMENT = SecretBox.SEGMENT


@pytest.mark.parametrize("size", [0, 1, SEGMENT - 1, SEGMENT, SEGMENT + 1, 3 * SEGMENT + 5])
async def test_only_the_recipient_opens_the_secrets(size: int) -> None:
    body = bytes(i % 251 for i in range(size))
    private, info, segments, export_id = await sealed(body)
    blob = b"".join(segments)
    assert size < 64 or body[:64] not in blob  # یک بایت تنها شاید تصادفی در متن رمز هم باشد
    box = SecretBox.open_with(private, info, export_id)  # type: ignore[arg-type]
    assert b"".join(box.open(blob[i : i + 777] for i in range(0, len(blob), 777))) == body


async def test_cut_moved_or_changed_secrets_do_not_open() -> None:
    private, info, segments, export_id = await sealed(b"s" * (3 * SEGMENT + 5))
    first, second, third, last = segments
    wrong = {
        "cut": [first, second, third],
        "cut in the middle": [first, second, last],
        "moved": [second, first, third, last],
        "repeated": [first, first, second, third, last],
        "changed": [first, second, third, last[:-1] + bytes([last[-1] ^ 1])],
        "empty": [],
    }
    refused: dict[str, str] = {}
    for name, parts in wrong.items():
        box = SecretBox.open_with(private, info, export_id)  # type: ignore[arg-type]
        try:
            list(box.open(parts))
        except HkxError as error:
            refused[name] = str(error)
    assert refused.keys() == wrong.keys()
    assert all("do not open" in reason for reason in refused.values())


async def test_the_secrets_belong_to_one_package_and_one_key() -> None:
    private, info, segments, export_id = await sealed(b"secret")
    with pytest.raises(HkxError, match="do not open"):
        list(SecretBox.open_with(private, info, uuid4()).open(segments))
    with pytest.raises(HkxError, match="another recipient"):
        SecretBox.open_with(X25519PrivateKey.generate(), info, export_id)  # type: ignore[arg-type]
    low_order = info.model_copy(update={"ephemeral_public": "00" * 32})
    with pytest.raises(HkxError, match="invalid sender key"):
        SecretBox.open_with(private, low_order, export_id)  # type: ignore[arg-type]


def test_a_recipient_key_has_32_bytes() -> None:
    with pytest.raises(ValueError, match="32 bytes"):
        PackageRecipient(b"short")


def test_the_gzip_header_has_no_time() -> None:
    body, _ = packed("{}")
    assert body[4:8] == b"\x00" * 4
    assert zlib.decompress(body, wbits=31) == b"{}\n"
