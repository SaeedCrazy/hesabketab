"""سرآیندهایی که لبه به آن‌ها اعتماد می‌کند: نشانی کلاینت، گواهی، برنامهٔ کلاینت، میزبان و نسخه."""

from __future__ import annotations

import time
from ipaddress import ip_network

import pytest
from starlette.types import Scope
from tests.support.problems import raises_problem

from hesabketab.kernel.context import ClientInfo
from hesabketab.kernel.http.errors import ErrorCode
from hesabketab.kernel.http.etag import IfMatch, etag
from hesabketab.kernel.http.headers import client_ip, cookies, header, parse_client, presented_secret
from hesabketab.kernel.http.settings import HttpSettings, parse_version
from hesabketab.kernel.http.tenancy import normalize_host, slug_of

TRUSTED = (ip_network("10.1.0.0/24"), ip_network("fd00::/8"))


def scope(*headers: tuple[str, str], peer: str | None = "10.1.0.5") -> Scope:
    return {
        "type": "http",
        "client": (peer, 1) if peer else None,
        "headers": [(k.lower().encode(), v.encode("latin-1")) for k, v in headers],
    }


@pytest.mark.parametrize(
    ("peer", "forwarded", "expected"),
    [
        ("203.0.113.1", [], "203.0.113.1"),
        ("203.0.113.1", ["8.8.8.8"], "203.0.113.1"),  # همسایه پراکسی ما نیست
        ("10.1.0.5", ["203.0.113.9"], "203.0.113.9"),
        ("10.1.0.5", ["1.1.1.1, 203.0.113.9"], "203.0.113.9"),  # چپ‌تر را خود کلاینت نوشته است
        ("10.1.0.5", ["1.1.1.1", "203.0.113.9"], "203.0.113.9"),
        ("10.1.0.5", ["203.0.113.9, 10.1.0.7"], "203.0.113.9"),  # دو پراکسی ما پشت هم
        ("10.1.0.5", ["203.0.113.9, junk"], "10.1.0.5"),
        ("10.1.0.5", ["203.0.113.9, 10.1.0.7, , "], "10.1.0.5"),
        ("10.1.0.5", ["10.1.0.8, 10.1.0.7"], "10.1.0.8"),
        ("fd00::1", ["2001:DB8::9"], "2001:db8::9"),
        ("::ffff:10.1.0.5", ["203.0.113.9"], "203.0.113.9"),
        ("not-an-ip", ["203.0.113.9"], None),
        (None, ["203.0.113.9"], None),
    ],
)
def test_client_ip(peer: str | None, forwarded: list[str], expected: str | None) -> None:
    assert client_ip(scope(*(("X-Forwarded-For", f) for f in forwarded), peer=peer), TRUSTED) == expected


def test_a_long_forwarded_chain_is_read_only_from_the_trusted_end() -> None:
    """زنجیرهٔ ۳۲ کیلوبایتی را هر ناشناس می‌تواند بفرستد؛ فقط چند خانهٔ آخر به پراکسی‌های ما مربوط است."""
    chain = "1.1.1.1," * 100_000 + "203.0.113.9"
    started = time.thread_time()
    assert client_ip(scope(("X-Forwarded-For", chain)), TRUSTED) == "203.0.113.9"
    assert client_ip(scope(("X-Forwarded-For", "10.1.0.7," * 100_000 + "10.1.0.8")), TRUSTED) is not None
    assert time.thread_time() - started < 0.1


def test_the_default_trusts_only_the_same_machine() -> None:
    trusted = HttpSettings().trusted_proxies
    for private in ("10.0.0.1", "172.18.0.1", "192.168.1.1", "169.254.1.1"):
        assert client_ip(scope(("X-Forwarded-For", "8.8.8.8"), peer=private), trusted) == private


def test_a_repeated_header_is_ambiguous() -> None:
    assert header(scope(("X-A", "1")), b"x-a") == "1"
    assert header(scope(("X-A", "1"), ("X-A", "2")), b"x-a") is None


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ([("Authorization", "Bearer abc.DEF-1_~+/=")], ("bearer", "abc.DEF-1_~+/=")),
        ([("Authorization", "bearer   abc")], ("bearer", "abc")),
        ([("Authorization", "Bearer hk_live_abc")], ("api_key", "hk_live_abc")),
        ([("Cookie", "a=b; __Host-hk_session=s1")], ("cookie", "s1")),
        ([("Cookie", "__Host-hk_session=s1"), ("Authorization", "Bearer t")], ("bearer", "t")),
        # Authorization نادرست به کوکی برنمی‌گردد
        ([("Cookie", "__Host-hk_session=s1"), ("Authorization", "Basic x")], None),
        ([("Authorization", "Bearer é")], None),
        ([("Authorization", "Bearer " + "x" * 513)], None),
        ([("Cookie", "__Host-hk_session=" + "x" * 513)], None),
        ([("Cookie", "__Host-hk_session=")], None),
        ([("Cookie", "hk_session=s1")], None),  # نام بی __Host- پذیرفته نیست
        ([], None),
    ],
)
def test_presented_secret(headers: list[tuple[str, str]], expected: tuple[str, str] | None) -> None:
    assert presented_secret(scope(*headers)) == expected


def test_cookies_of_several_headers() -> None:
    assert cookies(scope(("Cookie", "a=1"), ("Cookie", "b=2"))) == {"a": "1", "b": "2"}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("web/2027.3.1", ClientInfo(app="web", version="2027.3.1")),
        ("pos/2027.3.1 (android)", ClientInfo(app="pos", version="2027.3.1", platform="android")),
        (
            " pos/2027.3.1-beta (Android 14; psp-sep) ",
            ClientInfo(app="pos", version="2027.3.1-beta", platform="Android 14", flavor="psp-sep"),
        ),
        ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit", None),
        ("web", None),
        ("web/" + "1" * 41, None),
        ("", None),
        (None, None),
    ],
)
def test_parse_client(value: str | None, expected: ClientInfo | None) -> None:
    assert parse_client(value) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2027", (2027, 0, 0, 0)),
        ("2027.3.1", (2027, 3, 1, 0)),
        ("2027.3.1.4", (2027, 3, 1, 4)),
        ("2027.3.1-beta.2", (2027, 3, 1, 0)),
        ("2027.3+build", (2027, 3, 0, 0)),
        ("2027.3x", None),
        ("v1", None),
        ("", None),
    ],
)
def test_parse_version(text: str, expected: tuple[int, ...] | None) -> None:
    assert parse_version(text) == expected


def test_hosts_and_slugs() -> None:
    assert normalize_host(" Shop.Example.IR.:443 ".replace(".:", ":")) == "shop.example.ir"
    assert normalize_host("shop.example.ir.") == "shop.example.ir"
    assert normalize_host("[::1]:8000") == "[::1]"
    assert slug_of("shop.example.ir", "example.ir") == "shop"
    for other in (
        "example.ir",
        "a.shop.example.ir",
        "shop.example.com",
        "-shop.example.ir",
        "x.example.ir",
        "é.example.ir",
    ):
        assert slug_of(other, "example.ir") is None


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ('"1"', 1),
        (' "2147483647" ', 2147483647),
        (None, ErrorCode.CONCURRENCY_PRECONDITION_REQUIRED),
        ("  ", ErrorCode.CONCURRENCY_PRECONDITION_REQUIRED),
        ("*", ErrorCode.CONCURRENCY_STALE),
        ('W/"3"', ErrorCode.CONCURRENCY_STALE),
        ("3", ErrorCode.CONCURRENCY_STALE),
        ('"0"', ErrorCode.CONCURRENCY_STALE),
        ('"2147483648"', ErrorCode.CONCURRENCY_STALE),
        ('"1", "2"', ErrorCode.CONCURRENCY_STALE),
        ('"۳"', ErrorCode.CONCURRENCY_STALE),
    ],
)
async def test_if_match(value: str | None, expected: int | ErrorCode) -> None:
    read = IfMatch.__metadata__[0].dependency  # type: ignore[attr-defined]
    if isinstance(expected, int):
        assert await read(value) == expected
        assert etag(expected) == value.strip() if value else False
    else:
        with raises_problem(expected):
            await read(value)
