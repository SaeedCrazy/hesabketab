"""تماس خروجی: فهرست میزبان، شبکهٔ خصوصی، DNS rebinding و سقف‌ها (INV-ARCH-10، INV-SEC-04)."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
import ssl
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from hesabketab.kernel.outbound import (
    EgressDeniedError,
    EgressPolicy,
    EgressRefusal,
    OutboundError,
    OutboundHttpClient,
)
from hesabketab.kernel.outbound.dns import Lookups, resolver_for
from hesabketab.kernel.outbound.policy import IpAddress
from hesabketab.kernel.settings import Settings
from hesabketab.kernel.time.clock import SystemClock

pytestmark = pytest.mark.inv("INV-SEC-04", "INV-ARCH-10")
HOST = "api.example.test"
LOCAL = EgressPolicy(hosts=frozenset({HOST}), allow_loopback=True)
TENANT, NEIGHBOUR = uuid4(), uuid4()
SECOND = timedelta(seconds=1)
OK = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nX-A: b\r\n\r\nok"


class Dns:
    """پاسخ‌های پشت سر هم؛ شمار پرسش‌ها rebinding را نشان می‌دهد."""

    def __init__(self, *answers: Sequence[str]) -> None:
        self._answers = [[ipaddress.ip_address(a) for a in answer] for answer in answers]
        self.asked: list[tuple[str, int]] = []

    async def __call__(self, host: str, port: int) -> Sequence[IpAddress]:
        self.asked.append((host, port))
        return self._answers[min(len(self.asked), len(self._answers)) - 1]


class Server:
    def __init__(self, reply: bytes, *, pause: float = 0) -> None:
        self.reply, self.pause = reply, pause
        self.requests: list[str] = []
        self.port = 0

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode()
            size = next((int(v) for k, v in _headers(head) if k == "content-length"), 0)
            self.requests.append(head + (await reader.readexactly(size)).decode())
            await asyncio.sleep(self.pause)
            writer.write(self.reply)
            await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()


def _headers(head: str) -> list[tuple[str, str]]:
    return [(k.lower(), v.strip()) for k, _, v in (line.partition(":") for line in head.split("\r\n")[1:]) if k]


@asynccontextmanager
async def server(reply: bytes = OK, **options: Any) -> AsyncIterator[Server]:
    tls = options.pop("tls", None)
    running = Server(reply, **options)
    listening = await asyncio.start_server(running.handle, "127.0.0.1", 0, ssl=tls)
    running.port = listening.sockets[0].getsockname()[1]
    try:
        yield running
    finally:
        listening.close()
        await listening.wait_closed()


async def denied(call: Awaitable[object]) -> EgressRefusal:
    with pytest.raises(EgressDeniedError) as error:
        await call
    return error.value.reason


# ---------------------------------------------------------------- سیاست


async def test_rejects_unlisted_host() -> None:
    dns = Dns(["8.8.8.8"])
    client = OutboundHttpClient(EgressPolicy(hosts=frozenset({HOST})), resolver=dns)
    assert await denied(client.request("GET", "https://evil.example/")) is EgressRefusal.HOST_NOT_LISTED
    assert await denied(client.request("GET", f"https://{HOST}.evil.example/")) is EgressRefusal.HOST_NOT_LISTED
    assert await denied(client.request("GET", f"http://{HOST}/")) is EgressRefusal.SCHEME
    assert await denied(client.request("GET", f"ftp://{HOST}/")) is EgressRefusal.SCHEME
    for url in ("", "/path", f"https://user:pass@{HOST}/", "https://", "https://[::1", f"https://{HOST}:99999999/"):
        assert await denied(client.request("GET", url)) in {EgressRefusal.URL, EgressRefusal.SCHEME}
    assert dns.asked == []  # نام میزبان نامجاز حتی پرسیده نمی‌شود


PRIVATE = [
    "127.0.0.1", "0.0.0.0",  # noqa: S104
     "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "224.0.0.1",
    "255.255.255.255", "::1", "::", "fe80::1", "fc00::1", "fd00:ec2::254", "ff02::1", "::ffff:10.0.0.1",
    "::ffff:127.0.0.1", "64:ff9b::a9fe:a9fe", "2002:0a00:0001::1", "198.18.0.1", "192.0.2.1", "192.88.99.1",
    "::127.0.0.1", "::10.0.0.1", "::ffff:0:10.0.0.1", "fec0::1", "5f00::1", "64:ff9b:1::a00:1", "2001:db8::1",
    "2606:4700::5efe:10.0.0.1", "2606:4700::200:5efe:10.0.0.1",
]  # fmt: skip


@pytest.mark.parametrize("address", PRIVATE)
async def test_blocks_private_ranges(address: str) -> None:
    client = OutboundHttpClient(EgressPolicy(hosts=None), resolver=Dns([address]))
    assert await denied(client.request("GET", "https://hook.example/")) is EgressRefusal.ADDRESS
    mixed = OutboundHttpClient(EgressPolicy(hosts=None), resolver=Dns(["8.8.8.8", address]))
    assert await denied(mixed.request("GET", "https://hook.example/")) is EgressRefusal.ADDRESS


@pytest.mark.parametrize(
    "url", ["https://169.254.169.254/latest", "https://[::1]/", "https://127.1/", "https://2130706433/"]
)
async def test_an_address_in_the_url_is_checked_too(url: str) -> None:
    client = OutboundHttpClient(EgressPolicy(hosts=None))
    with pytest.raises((EgressDeniedError, OutboundError)):
        await client.request("GET", url, timeout=SECOND)


def test_public_addresses_are_allowed() -> None:
    for address in ("8.8.8.8", "2001:4860:4860::8888", "::ffff:8.8.8.8", "64:ff9b::808:808", "2a00:1450::200e"):
        EgressPolicy(hosts=None).check_address("https", ipaddress.ip_address(address))


def _settings(deployment: Any) -> Settings:
    return Settings.model_construct(deployment=deployment, egress_allowlist=frozenset({HOST}))


def test_the_site_network_opens_only_outside_saas() -> None:
    """پایانهٔ پوز و سامانهٔ محلی مشتری در شبکهٔ داخلی اوست؛ در SaaS شبکهٔ داخلی مال ماست."""
    local, metadata = ipaddress.ip_address("192.168.1.20"), ipaddress.ip_address("169.254.169.254")
    for deployment in ("saas", "onprem", "edge"):
        settings = _settings(deployment)
        for policy in (
            EgressPolicy.listed(settings, allow_private_network=True),
            EgressPolicy.tenant_supplied(settings, TENANT, allow_private_network=True),
        ):
            if deployment == "saas":
                with pytest.raises(EgressDeniedError):
                    policy.check_address("https", local)
                with pytest.raises(EgressDeniedError):
                    policy.check_host("http", HOST)
            else:
                policy.check_address("https", local)
                policy.check_host("http", HOST)
                policy.check_address("http", local)
            for never in (metadata, ipaddress.ip_address("fd00:ec2::254"), ipaddress.ip_address("127.0.0.1")):
                with pytest.raises(EgressDeniedError):
                    policy.check_address("https", never)
    with pytest.raises(EgressDeniedError):
        EgressPolicy.listed(_settings("saas")).check_host("https", "other.example")
    EgressPolicy.tenant_supplied(_settings("saas"), TENANT).check_host("https", "other.example")
    EgressPolicy.listed(_settings("dev")).check_address("http", ipaddress.ip_address("127.0.0.1"))


@pytest.mark.inv("INV-OBX-03")
@pytest.mark.parametrize("deployment", ["saas", "onprem", "edge"])
def test_plain_http_never_goes_to_the_internet(deployment: Any) -> None:
    """نشانی پیامک یا درگاه که اشتباهی `http://` نوشته شده است نباید راز را بی‌رمز بفرستد."""
    settings = _settings(deployment)
    for closed in (EgressPolicy.listed(settings), EgressPolicy.tenant_supplied(settings, TENANT)):
        with pytest.raises(EgressDeniedError) as error:
            closed.check_host("http", HOST)
        assert error.value.reason is EgressRefusal.SCHEME
    if deployment == "saas":
        return
    site = EgressPolicy.listed(settings, allow_private_network=True)
    for public in ("8.8.8.8", "2001:4860:4860::8888", "::ffff:8.8.8.8", "64:ff9b::808:808"):
        with pytest.raises(EgressDeniedError) as error:
            site.check_address("http", ipaddress.ip_address(public))
        assert error.value.reason is EgressRefusal.SCHEME
        site.check_address("https", ipaddress.ip_address(public))


async def test_a_name_that_leaves_the_site_network_is_not_called_with_http() -> None:
    policy = EgressPolicy(hosts=frozenset({HOST}), allow_private=True)
    for answer in (["8.8.8.8"], ["192.168.1.5", "8.8.8.8"]):
        client = OutboundHttpClient(policy, resolver=Dns(answer))
        assert await denied(client.request("GET", f"http://{HOST}/")) is EgressRefusal.SCHEME


# ---------------------------------------------------------------- تماس


async def test_dns_rebinding_uses_pinned_ip() -> None:
    """پاسخ دوم DNS به شبکهٔ داخلی می‌رود، ولی نام فقط یک بار پرسیده و همان نشانی سنجیده‌شده صدا زده می‌شود."""
    dns = Dns(["127.0.0.1"], ["10.0.0.5"])
    async with server() as running:
        response = await OutboundHttpClient(LOCAL, resolver=dns).request("GET", f"http://{HOST}:{running.port}/a?b=1")
    assert (response.status, response.body, response.headers["x-a"], response.ok) == (200, b"ok", "b", True)
    assert dns.asked == [(HOST, running.port)]
    [request] = running.requests
    assert request.startswith("GET /a?b=1 HTTP/1.1\r\n")
    assert ("host", f"{HOST}:{running.port}") in _headers(request)


async def test_a_redirect_is_a_result_not_an_order() -> None:
    reply = b"HTTP/1.1 302 Found\r\nLocation: http://169.254.169.254/\r\nContent-Length: 0\r\n\r\n"
    async with server(reply) as running:
        response = await OutboundHttpClient(LOCAL, resolver=Dns(["127.0.0.1"])).request(
            "POST", f"http://{HOST}:{running.port}/", content=b"{}", headers={"Content-Type": "application/json"}
        )
    assert (response.status, response.ok, len(running.requests)) == (302, False, 1)
    assert running.requests[0].endswith("\r\n\r\n{}")


async def test_limits_of_size_time_and_encoding() -> None:
    client = OutboundHttpClient(LOCAL, resolver=Dns(["127.0.0.1"]))
    async with server(b"HTTP/1.1 200 OK\r\n\r\n" + b"x" * 5000) as running:
        response = await client.request("GET", f"http://{HOST}:{running.port}/", max_response_bytes=100)
        assert (len(response.body), response.truncated) == (100, True)
    async with server(pause=1) as running:
        with pytest.raises(OutboundError, match=r"0\.2 s"):
            await client.request("GET", f"http://{HOST}:{running.port}/", timeout=timedelta(seconds=0.2))
    encoded = b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: 2\r\n\r\nxx"
    async with server(encoded) as running:
        with pytest.raises(OutboundError, match="DecodingError"):
            await client.request("GET", f"http://{HOST}:{running.port}/")
    async with server(b"") as running:
        with pytest.raises(OutboundError):
            await client.request("GET", f"http://{HOST}:{running.port}/")
        assert len(running.requests) == 1  # درخواست رسیده است؛ نشانی دیگری امتحان نمی‌شود


async def test_the_next_address_is_tried_when_nothing_was_sent() -> None:
    async with server() as running:
        dns = Dns(["127.0.0.9", "127.0.0.1"])  # روی اولی کسی گوش نمی‌دهد
        response = await OutboundHttpClient(LOCAL, resolver=dns).request("GET", f"http://{HOST}:{running.port}/")
        assert response.ok
    with pytest.raises(OutboundError, match="ConnectError"):
        await OutboundHttpClient(LOCAL, resolver=dns).request("GET", f"http://{HOST}:{running.port}/")
    with pytest.raises(OutboundError, match="resolve"):
        await OutboundHttpClient(LOCAL, resolver=Dns([])).request("GET", f"http://{HOST}/")


async def test_reserved_headers_are_refused() -> None:
    client = OutboundHttpClient(LOCAL, resolver=Dns(["127.0.0.1"]))
    with pytest.raises(ValueError, match="Host"):
        await client.request("GET", f"http://{HOST}/", headers={"Host": "internal"})


async def test_an_ipv6_host_header_has_brackets() -> None:
    client = OutboundHttpClient(EgressPolicy(hosts=None, allow_loopback=True))
    with pytest.raises(OutboundError):  # درگاه بسته؛ مهم ساختن درخواست است
        await client.request("GET", "http://[::1]:1/", timeout=SECOND)


async def test_the_system_resolver() -> None:
    for owner in (None, TENANT):
        assert ipaddress.ip_address("127.0.0.1") in await resolver_for(owner)("localhost", 80)
        client = OutboundHttpClient(EgressPolicy(hosts=None, tenant_id=owner))
        for name in ("no-such-host.invalid", "a" * 63 + "." + "b" * 200 + ".test"):
            with pytest.raises((OutboundError, EgressDeniedError)):
                await client.request("GET", f"https://{name}/")


@pytest.mark.parametrize(
    ("written", "asked"),
    [
        ("نامه‌ای.example", "xn--mgba3gch31f060k.example"),  # با نیم‌فاصله؛ قاعدهٔ ۲۰۰۳ آن را می‌اندازد: دامنهٔ دیگری است
        ("xn--fa-hia.example", "xn--fa-hia.example"),  # ß؛ قاعدهٔ ۲۰۰۳ آن را fass.example می‌کند
        ("API.Example.TEST", HOST),
    ],
)
async def test_one_name_everywhere(written: str, asked: str) -> None:
    """فهرست مجاز، پرسش DNS و Host یک نام می‌گویند؛ وگرنه بدنهٔ درخواست به میزبان دیگری می‌رسید."""
    dns = Dns(["127.0.0.1"])
    async with server() as running:
        policy = EgressPolicy(hosts=frozenset({asked}), allow_loopback=True)
        url = f"http://{written}:{running.port}/"
        assert (await OutboundHttpClient(policy, resolver=dns).request("GET", url)).ok
        assert dns.asked == [(asked, running.port)]
        assert ("host", f"{asked}:{running.port}") in _headers(running.requests[0])


# ---------------------------------------------------------------- DNS بی‌جواب


class SilentDns:
    """`getaddrinfo`ی که برای نام‌های `*.silent.example` رشته‌اش را تا فرمان آزمون نگه می‌دارد، مثل سرور DNS بی‌جواب."""

    def __init__(self) -> None:
        self.answer = threading.Event()
        self.blocked: list[str] = []

    def __call__(self, host: str, port: int, **_: Any) -> list[Any]:
        if host.endswith(".silent.example"):
            self.blocked.append(host)
            self.answer.wait(30)
            raise socket.gaierror(socket.EAI_AGAIN, "Temporary failure in name resolution")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]


@pytest.fixture
def silent(monkeypatch: pytest.MonkeyPatch) -> Iterator[SilentDns]:
    fake = SilentDns()
    monkeypatch.setattr(socket, "getaddrinfo", fake)
    yield fake
    fake.answer.set()


async def test_silent_names_of_one_tenant_block_nobody_else(silent: SilentDns) -> None:
    def client(owner: UUID | None) -> OutboundHttpClient:
        return OutboundHttpClient(EgressPolicy(hosts=None, tenant_id=owner, allow_loopback=True))

    async def lost(n: int) -> None:
        with pytest.raises(OutboundError, match="did not answer"):
            await client(TENANT).request("GET", f"https://a{n}.silent.example/", timeout=timedelta(seconds=0.3))

    async with server() as running:
        healthy = f"http://healthy.example:{running.port}/"
        await asyncio.gather(*(lost(n) for n in range(60)))
        assert len(silent.blocked) == 4  # سهم یک مستأجر؛ بقیه رشته‌ای نگرفتند
        for owner in (NEIGHBOUR, None):
            assert (await client(owner).request("GET", healthy, timeout=SECOND)).ok
        async with asyncio.timeout(1):
            assert await asyncio.to_thread(lambda: "free") == "free"
        # تماس‌ها مدت‌هاست تمام شده‌اند، ولی رشته‌ها هنوز گیرند: جا تا برگشتن رشته آزاد نمی‌شود
        with pytest.raises(OutboundError, match="did not answer"):
            await client(TENANT).request("GET", healthy, timeout=timedelta(seconds=0.2))
        assert len(silent.blocked) == 4
        silent.answer.set()
        assert (await client(TENANT).request("GET", healthy, timeout=SECOND)).ok


def test_a_lookup_that_outlives_its_loop_does_no_harm(silent: SilentDns) -> None:
    lookups = Lookups("dns-test", threads=1, per_owner=1)

    async def ask(host: str) -> int:
        async with asyncio.timeout(0.5):
            return len(await lookups.resolve(TENANT, host, 80))

    with pytest.raises(TimeoutError):
        asyncio.run(ask("a.silent.example"))
    silent.answer.set()
    assert asyncio.run(ask("healthy.example")) == 1


# ---------------------------------------------------------------- TLS


def certificate(tmp_path: Path, name: str) -> tuple[ssl.SSLContext, ssl.SSLContext]:
    """گواهی خودامضای تازه: زمینهٔ سرور و زمینهٔ کلاینتی که به آن اعتماد دارد."""
    key, now = ec.generate_private_key(ec.SECP256R1()), SystemClock().now()
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    built = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    public = built.public_bytes(serialization.Encoding.PEM)
    chain = tmp_path / "chain"
    chain.write_bytes(
        public
        + key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    serving = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    serving.load_cert_chain(chain)
    trusting = ssl.create_default_context(cadata=public.decode())
    return serving, trusting


async def test_the_certificate_is_checked_against_the_name(tmp_path: Path) -> None:
    async def call(name: str, trust: Callable[[ssl.SSLContext], ssl.SSLContext]) -> int:
        serving, trusting = certificate(tmp_path, name)
        async with server(tls=serving) as running:
            client = OutboundHttpClient(LOCAL, resolver=Dns(["127.0.0.1"]), ssl_context=trust(trusting))
            return (await client.request("GET", f"https://{HOST}:{running.port}/")).status

    assert await call(HOST, lambda context: context) == 200
    with pytest.raises(OutboundError, match="ConnectError"):
        await call("other.example.test", lambda context: context)
    with pytest.raises(OutboundError, match="ConnectError"):
        await call(HOST, lambda _: ssl.create_default_context())


def test_an_error_never_shows_the_full_address() -> None:
    secret = "token=s3cret"
    with pytest.raises(EgressDeniedError) as error:
        asyncio.run(OutboundHttpClient(LOCAL).request("GET", f"https://evil.example/?{secret}"))
    assert secret not in str(error.value)
    assert isinstance(SystemClock().now(), datetime)


@pytest.mark.parametrize(
    "url",
    [
        "https://10.0.0.1/x", "https://192.168.1.4", "https://127.0.0.1", "https://localhost/x", "https://a.localhost",
        "https://localhost./x", "https://127.1/x", "https://2130706433/x", "https://0x7f000001/x", "https://0177.0.0.1",
        "https://169.254.169.254/latest", "https://100.64.0.1", "https://[::1]/", "https://[::ffff:10.0.0.1]/",
        "https://[fe80::1%25eth0]/", "https://0.0.0.0", "https://user:pw@example.com/", "http://example.com/",
        "ftp://example.com/", "https:///x", "https://example.com:99999/", "http://8.8.8.8/",
    ],
)  # fmt: skip
def test_an_address_is_checked_when_it_is_registered(url: str) -> None:
    """همان سنجش تماس، بی DNS (INV-SEC-04)."""
    with pytest.raises(EgressDeniedError):
        OutboundHttpClient(EgressPolicy(hosts=None)).check(url)


@pytest.mark.parametrize(
    "url", ["https://example.com/x?a=1", "https://8.8.8.8/x", "https://نمونه.ایران/", "https://e.com:8443"]
)
def test_a_public_address_can_be_registered(url: str) -> None:
    OutboundHttpClient(EgressPolicy(hosts=None)).check(url)
    with pytest.raises(EgressDeniedError):
        OutboundHttpClient(EgressPolicy(hosts=frozenset({"other.example"}))).check(url)
