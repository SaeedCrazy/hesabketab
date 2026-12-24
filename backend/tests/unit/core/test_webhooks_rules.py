"""امضای Standard Webhooks، بدنهٔ رویداد نازک و جدول تکرار (INV-API-10)."""

from __future__ import annotations

import json
from base64 import b64decode
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from hesabketab.core.domain.webhooks import (
    MAX_ATTEMPTS,
    ROUND,
    event_body,
    new_secret,
    next_wait,
    shown_address,
    shown_secret,
    signed_headers,
)


@pytest.mark.inv("INV-API-10")
def test_standard_webhooks_vectors() -> None:
    """بردار مرجع مشخصه: همان که کتابخانه‌های رسمی گیرنده با آن آزموده می‌شوند."""
    secret = b64decode("MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw")
    sent = signed_headers(
        "msg_p5jXN8AQM9LWM0D4loKWxJek",
        datetime.fromtimestamp(1_614_265_330, UTC),
        b'{"test": 2432232314}',
        [secret],
    )
    assert sent == {
        "Content-Type": "application/json",
        "webhook-id": "msg_p5jXN8AQM9LWM0D4loKWxJek",
        "webhook-timestamp": "1614265330",
        "webhook-signature": "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE=",
    }


@pytest.mark.inv("INV-API-10")
def test_every_part_is_signed() -> None:
    at, keys = datetime(2026, 3, 21, tzinfo=UTC), [bytes(32), b"\x01" * 32]
    base = signed_headers("a", at, b"{}", keys)["webhook-signature"].split(" ")
    assert len(base) == len(set(base)) == 2
    changed = [
        signed_headers("b", at, b"{}", keys),
        signed_headers("a", at + timedelta(seconds=1), b"{}", keys),
        signed_headers("a", at, b"{ }", keys),
    ]
    for other in changed:
        assert not set(other["webhook-signature"].split(" ")) & set(base)
    assert signed_headers("a", at, b"{}", keys[:1])["webhook-signature"] == base[0]


def test_a_secret_is_shown_in_the_form_receivers_read() -> None:
    first, second = new_secret(), new_secret()
    assert first != second
    shown = shown_secret(first)
    assert shown.startswith("whsec_")
    assert b64decode(shown.removeprefix("whsec_"), validate=True) == first
    assert len(first) == 32


def test_the_body_is_the_same_bytes_every_time() -> None:
    def body() -> bytes:
        return event_body(
            id=UUID(int=1),
            type="core.attachment.scanned",
            api_version="2026-12",
            created_at=datetime(2026, 3, 20, 20, 30, tzinfo=UTC),
            tenant_id=UUID(int=2),
            company_id=None,
            data={"name": "پیراهن", "amount": "1250000", "b": 1, "a": None},
        )

    assert body() == body()
    assert "پیراهن".encode() in body()
    assert json.loads(body()) == {
        "id": str(UUID(int=1)),
        "type": "core.attachment.scanned",
        "api_version": "2026-12",
        "created_at": "2026-03-20T20:30:00Z",
        "tenant_id": str(UUID(int=2)),
        "company_id": None,
        "data": {"name": "پیراهن", "amount": "1250000", "b": 1, "a": None},
    }


def test_the_retry_table() -> None:
    """۰۱ §۵-۱۰: یک دقیقه، ۵ دقیقه، ۳۰ دقیقه، ۲، ۶، ۱۲ و ۲۴ ساعت، سپس هر ۲۴ ساعت تا هفت روز."""
    waits = [next_wait(n) for n in range(1, MAX_ATTEMPTS)]
    minutes = [round(wait.total_seconds() / 60) for wait in waits if wait is not None]
    assert minutes == [1, 5, 30, 120, 360, 720, *[1440] * 6]
    assert timedelta(days=6) < sum((w for w in waits if w is not None), timedelta()) == ROUND <= timedelta(days=7)
    assert next_wait(MAX_ATTEMPTS) is None
    assert next_wait(MAX_ATTEMPTS + 5) is None


@pytest.mark.parametrize(
    ("url", "shown"),
    [
        ("https://example.com", "https://example.com"),
        ("https://example.com/", "https://example.com/"),
        ("https://example.com:8443/a/b", "https://example.com:8443/***"),
        ("https://example.com/?key=1", "https://example.com/***"),
        ("https://example.com?key=1", "https://example.com/***"),
        ("https://example.com/#key", "https://example.com/***"),
    ],
)
def test_an_address_is_shown_without_its_path(url: str, shown: str) -> None:
    assert shown_address(url) == shown
