"""تنها راه تماس HTTP به بیرون (۰۱ §۵-۹، INV-ARCH-10، INV-SEC-04).

نام یک بار حل می‌شود، همهٔ نشانی‌ها سنجیده می‌شوند و اتصال به **همان** نشانی باز می‌شود؛ پس پاسخ دوم DNS (rebinding)
اثری ندارد. گواهی TLS با نام میزبان سنجیده می‌شود، نه با IP. redirect دنبال نمی‌شود، پراکسی محیط خوانده نمی‌شود و پاسخ
سقف دارد. اتصال میان درخواست‌ها بازمصرف نمی‌شود: دو میزبان با یک IP نباید اتصالِ گواهی‌سنجیِ هم را بگیرند.

نام میزبان همه‌جا (فهرست مجاز، پرسش DNS، SNI و Host) همان شکل ASCII با IDNA 2008 است. حل‌کنندهٔ سیستم نام یونیکد را با
قاعدهٔ کهنه‌تری می‌نویسد و نامی با نیم‌فاصله را به دامنهٔ دیگری می‌برد.

این تماس هرگز درون UnitOfWork نیست؛ کاری که شبکه می‌خواهد `TwoPhaseJob` یا مشترک outbox است.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import socket
import ssl
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from types import MappingProxyType

import httpx2
import structlog

from hesabketab.kernel.outbound.dns import NameNotResolvedError, Resolver, resolver_for
from hesabketab.kernel.outbound.policy import EgressDeniedError, EgressPolicy, EgressRefusal, IpAddress

__all__ = ["OutboundError", "OutboundHttpClient", "OutboundResponse"]

DEFAULT_TIMEOUT = timedelta(seconds=10)
DEFAULT_MAX_RESPONSE = 64 * 1024
_MAX_PORT = 65_535
_MAX_ADDRESSES = 3  # تلاش روی نشانی بعدی همان پاسخ DNS
_RESERVED_HEADERS = frozenset({"host", "content-length", "transfer-encoding", "connection", "accept-encoding"})
log = structlog.get_logger("hesabketab.outbound")


class OutboundError(RuntimeError):
    """تماس به نتیجه نرسید (شبکه، TLS، مهلت). تکرار بعدی ممکن است موفق شود.

    `sent=False` یعنی هیچ بایتی از درخواست نرفته است و سرویس بیرونی از آن خبر ندارد؛ وگرنه نتیجه نامعلوم است.
    """

    def __init__(self, message: str, *, sent: bool = False) -> None:
        super().__init__(message)
        self.sent = sent


class _Progress:
    """`trace` لایهٔ انتقال: آیا نوشتن درخواست آغاز شده است؟"""

    def __init__(self) -> None:
        self.sent = False

    async def __call__(self, event: str, info: object) -> None:
        self.sent = self.sent or event.endswith("send_request_headers.started")


@dataclass(frozen=True, slots=True)
class OutboundResponse:
    status: int
    headers: Mapping[str, str]
    body: bytes = field(repr=False)
    truncated: bool  # پاسخ بیش از سقف بود و بقیه خوانده نشد

    @property
    def ok(self) -> bool:
        return self.status // 100 == 2  # noqa: PLR2004 — ردهٔ 2xx


class OutboundHttpClient:
    def __init__(
        self,
        policy: EgressPolicy,
        *,
        resolver: Resolver | None = None,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        self._policy = policy
        self._resolve = resolver or resolver_for(policy.tenant_id)
        self._ssl = ssl_context or ssl.create_default_context()

    def check(self, url: str) -> None:
        """همان سنجش پیش از تماس، بی پرسیدن از DNS؛ برای وقتی که مستأجر نشانی را ثبت می‌کند. نام عمومی‌ای که به نشانی
        خصوصی می‌رسد فقط در خود تماس دیده می‌شود، چون پاسخ DNS تا آن وقت عوض می‌شود."""
        target = _parse(url)
        host = _ascii_host(target)
        self._policy.check_host(target.scheme, host)
        address = _literal(host)
        if address is not None:
            self._policy.check_address(target.scheme, address)

    async def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        content: bytes = b"",
        timeout: timedelta = DEFAULT_TIMEOUT,  # noqa: ASYNC109 — سقف کل تماس، از DNS تا پایان خواندن پاسخ
        max_response_bytes: int = DEFAULT_MAX_RESPONSE,
    ) -> OutboundResponse:
        """`EgressDeniedError` برای مقصد نامجاز و `OutboundError` برای شکست شبکه. هر پاسخ HTTP (حتی 5xx) نتیجه است."""
        target = _parse(url)
        host = _ascii_host(target)
        self._policy.check_host(target.scheme, host)
        progress = _Progress()
        try:
            async with asyncio.timeout(timeout.total_seconds()):
                addresses = await self._addresses(target)
                return await self._send(method, target, addresses, headers or {}, content, max_response_bytes, progress)
        except TimeoutError as exc:
            log.warning("outbound_failed", host=host, error="Timeout")
            message = f"{host} did not answer in {timeout.total_seconds():g} s"
            raise OutboundError(message, sent=progress.sent) from exc

    async def _addresses(self, target: httpx2.URL) -> Sequence[IpAddress]:
        host, port = _ascii_host(target), target.port or (443 if target.scheme == "https" else 80)
        try:
            addresses = await self._resolve(host, port)
        except NameNotResolvedError as exc:
            raise OutboundError(str(exc)) from exc
        if not addresses:
            raise OutboundError(f"cannot resolve {host!r}")
        for address in addresses:  # یک نشانی خصوصی میان نشانی‌های عمومی هم نشانهٔ حمله است
            try:
                self._policy.check_address(target.scheme, address)
            except EgressDeniedError as exc:
                log.warning("outbound_denied", host=host, reason=exc.reason)
                raise
        return addresses[:_MAX_ADDRESSES]

    async def _send(
        self,
        method: str,
        target: httpx2.URL,
        addresses: Sequence[IpAddress],
        headers: Mapping[str, str],
        content: bytes,
        limit: int,
        progress: _Progress,
    ) -> OutboundResponse:
        failure: Exception | None = None
        host = _ascii_host(target)
        for address in addresses:
            request = httpx2.Request(
                method,
                target.copy_with(host=str(address)),
                headers=_headers(target, headers),
                content=content,
                extensions={"sni_hostname": host, "trace": progress},
            )
            try:
                return await self._exchange(request, limit)
            except (httpx2.ConnectError, httpx2.ConnectTimeout) as exc:
                failure = exc  # هنوز چیزی فرستاده نشده است؛ نشانی بعدی امن است
            except httpx2.HTTPError as exc:
                failure = exc
                break
        log.warning("outbound_failed", host=host, error=type(failure).__name__)
        raise OutboundError(f"the call to {host} failed ({type(failure).__name__})", sent=progress.sent) from failure

    async def _exchange(self, request: httpx2.Request, limit: int) -> OutboundResponse:
        # مهلت کل بیرون است؛ httpx مهلت جدا نمی‌خواهد
        async with httpx2.AsyncHTTPTransport(verify=self._ssl, trust_env=False) as transport:
            response = await transport.handle_async_request(request)
            try:
                if response.headers.get("content-encoding", "identity") != "identity":
                    raise httpx2.DecodingError("an encoded response was not requested")
                body = bytearray()
                async for chunk in response.aiter_raw():
                    body += chunk
                    if len(body) > limit:
                        break
            finally:
                await response.aclose()
        return OutboundResponse(
            status=response.status_code,
            headers=MappingProxyType({k.lower(): v for k, v in response.headers.items()}),
            body=bytes(body[:limit]),
            truncated=len(body) > limit,
        )


def _parse(url: str) -> httpx2.URL:
    try:
        target = httpx2.URL(url)
    except (httpx2.InvalidURL, ValueError, TypeError):
        raise EgressDeniedError(EgressRefusal.URL, "the address is not a valid URL") from None
    if target.port is not None and not 0 < target.port <= _MAX_PORT:
        raise EgressDeniedError(EgressRefusal.URL, "the address has an invalid port")
    if not target.host or target.userinfo:
        raise EgressDeniedError(EgressRefusal.URL, "the address needs a host and must not hold credentials")
    return target


def _ascii_host(target: httpx2.URL) -> str:
    return target.raw_host.decode("ascii")


def _literal(host: str) -> IpAddress | None:
    """نشانی‌ای که خود URL می‌گوید. `getaddrinfo` شکل‌های کهنهٔ IPv4 را هم می‌فهمد: ‎127.1، ‎0x7f000001 و 2130706433."""
    if host == "localhost" or host.endswith((".localhost", "localhost.")):
        return ipaddress.IPv4Address("127.0.0.1")
    with contextlib.suppress(ValueError):
        return ipaddress.ip_address(host.partition("%")[0])
    with contextlib.suppress(OSError):
        return ipaddress.IPv4Address(socket.inet_aton(host))
    return None


def _headers(target: httpx2.URL, headers: Mapping[str, str]) -> dict[str, str]:
    if reserved := sorted(name for name in headers if name.lower() in _RESERVED_HEADERS):
        raise ValueError(f"the client sets these headers itself: {', '.join(reserved)}")
    host = _ascii_host(target)
    host = f"[{host}]" if ":" in host else host
    return {
        "Host": host if target.port is None else f"{host}:{target.port}",
        "Accept-Encoding": "identity",
        "User-Agent": "Hesabketab",
        **headers,
    }
