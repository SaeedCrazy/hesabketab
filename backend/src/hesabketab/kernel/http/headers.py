"""خواندن سرآیندهایی که لبه از آن‌ها تصمیم می‌گیرد: نشانی کلاینت، برنامهٔ کلاینت و گواهی."""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from ipaddress import IPv4Network, IPv6Network, ip_address

from starlette.requests import cookie_parser
from starlette.types import Scope

from hesabketab.kernel.context import ClientInfo, normalize_ip
from hesabketab.kernel.http.credentials import CredentialKind

__all__ = [
    "CSRF_COOKIE",
    "SESSION_COOKIE",
    "client_ip",
    "cookies",
    "header",
    "header_bytes",
    "is_trusted_peer",
    "parse_client",
    "presented_secret",
]

SESSION_COOKIE = "__Host-hk_session"
CSRF_COOKIE = "__Host-hk_csrf"
MAX_CREDENTIAL = 512
MAX_HOPS = 20  # زنجیرهٔ پراکسی خود ما هرگز به این درازی نیست
_CLIENT_RE = re.compile(
    r"(?P<app>[a-z][a-z0-9-]{0,31})/(?P<version>[0-9A-Za-z.+-]{1,40})"
    r"(?: \((?P<platform>[A-Za-z0-9 ._-]{1,40})(?:; ?(?P<flavor>[A-Za-z0-9._-]{1,32}))?\))?"
)
_BEARER_RE = re.compile(r"bearer +([A-Za-z0-9._~+/=-]+)", re.IGNORECASE)


def header(scope: Scope, name: bytes) -> str | None:
    """مقدار یک سرآیند. سرآیند تکراری مبهم است و مثل نبودش خوانده می‌شود."""
    values = [value.decode("latin-1") for key, value in scope["headers"] if key == name]
    return values[0] if len(values) == 1 else None


def client_ip(scope: Scope, trusted: Sequence[IPv4Network | IPv6Network]) -> str | None:
    """نشانی کلاینت: `X-Forwarded-For` فقط از پراکسی مورد اعتماد و از راست خوانده می‌شود.

    هر پراکسی نشانی همسایهٔ خودش را به انتها می‌افزاید؛ پس نخستین نشانی نامعتمد از راست را پراکسی ما دیده و هرچه چپ
    آن است نوشتهٔ خود کلاینت است.
    """
    address = _peer(scope)
    hops = _hops(scope)
    while address is not None and _trusted(address, trusted):
        hop = next(hops, None)
        if hop is None:
            break
        previous, address = address, _address(hop)
        if address is None:  # بدشکل: به چیزی که چپ آن است هم اعتماد نیست
            return previous
    return address


def _peer(scope: Scope) -> str | None:
    return _address(scope["client"][0]) if scope.get("client") else None


def _hops(scope: Scope) -> Iterator[str]:
    """نشانی‌های `X-Forwarded-For` از راست، یکی‌یکی: سرآیند دراز کلاینت نامعتمد هرگز شکافته نمی‌شود."""
    values = [value for name, value in scope["headers"] if name == b"x-forwarded-for"]
    left = MAX_HOPS
    for value in reversed(values):
        rest, more = value, True
        while more and left:
            rest, separator, hop = rest.rpartition(b",")
            more, left = bool(separator), left - 1
            yield hop.decode("latin-1")


def is_trusted_peer(scope: Scope, trusted: Sequence[IPv4Network | IPv6Network]) -> bool:
    peer = _peer(scope)
    return peer is not None and _trusted(peer, trusted)


def header_bytes(scope: Scope) -> int:
    """اندازهٔ خط درخواست و سرآیندها. سرور ASGI خودش سقفی برای مجموع آن‌ها ندارد."""
    target = len(scope.get("raw_path") or b"") + len(scope.get("query_string") or b"")
    return target + sum(len(name) + len(value) for name, value in scope["headers"])


def _address(value: str) -> str | None:
    """شکل متعارف. سوکت دوپشته نشانی IPv4 را `::ffff:a.b.c.d` می‌دهد و آن همان کلاینت IPv4 است."""
    address = normalize_ip(value)
    mapped = getattr(ip_address(address), "ipv4_mapped", None) if address is not None else None
    return str(mapped) if mapped is not None else address


def _trusted(address: str, networks: Sequence[IPv4Network | IPv6Network]) -> bool:
    ip = ip_address(address)
    return any(ip.version == network.version and ip in network for network in networks)


def parse_client(value: str | None) -> ClientInfo | None:
    """`pos/2027.3.1 (android; psp-sep)`. سرآیند بدشکل نادیده گرفته می‌شود: کلاینت شخص ثالث آن را ندارد."""
    match = _CLIENT_RE.fullmatch(value.strip()) if value else None
    return ClientInfo(**match.groupdict()) if match else None


def cookies(scope: Scope) -> dict[str, str]:
    return cookie_parser("; ".join(v.decode("latin-1") for k, v in scope["headers"] if k == b"cookie"))


def presented_secret(scope: Scope) -> tuple[CredentialKind, str] | None:
    """گواهی درخواست. `Authorization` بر کوکی مقدم است: مرورگر آن را خودبه‌خود نمی‌فرستد و CSRF ندارد."""
    authorization = header(scope, b"authorization")
    if authorization is not None:
        match = _BEARER_RE.fullmatch(authorization.strip())
        if match is None or len(match[1]) > MAX_CREDENTIAL:
            return None
        return ("api_key" if match[1].startswith("hk_") else "bearer"), match[1]
    session = cookies(scope).get(SESSION_COOKIE)
    return ("cookie", session) if session and len(session) <= MAX_CREDENTIAL else None
