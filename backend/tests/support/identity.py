"""آزمون هویت: کاربر با رمز واقعی، برنامهٔ واقعی با `SessionResolver` و کلاینتی که مثل مرورگر رفتار می‌کند.

```python
async with signing_in(app_settings, fake_sms) as app:
    browser = app.browser(tenant_a.ref)
    response = await browser.login(person)
```
"""

from __future__ import annotations

import asyncio
import base64
import itertools
import re
import secrets
import time
from collections.abc import AsyncIterator, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, replace
from http.cookies import SimpleCookie
from typing import Any
from uuid import UUID

import httpx
from tests.support.database import Database
from tests.support.sms import FakeSms
from tests.support.tenants import Member, SeedTenant, fake_mobile, joined

from hesabketab.app import create_app
from hesabketab.core.domain.identity_secrets import PasswordHashes, totp_code
from hesabketab.core.infra.identity_cache import CREDENTIALS
from hesabketab.core.infra.identity_runtime import IdentityRuntime, configure_identity, identity_runtime
from hesabketab.core.infra.identity_sms import SmsOutbox, SmsResult
from hesabketab.kernel.context import TenantRef
from hesabketab.kernel.http.headers import CSRF_COOKIE, SESSION_COOKIE
from hesabketab.kernel.http.settings import HttpSettings
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.ratelimit import RateClass
from hesabketab.kernel.settings import Settings

PASSWORD = "Qaleh-Rudkhan 7719"
_HASH = PasswordHashes().hash(PASSWORD)
_addresses = itertools.count(secrets.randbelow(2**22))
API = "/api/v1"


@dataclass(frozen=True, slots=True)
class Person:
    member: Member
    membership_id: UUID
    phone: str
    password: str = PASSWORD

    @property
    def user_id(self) -> UUID:
        return self.member.user_id


def person(
    db: Database, tenant: SeedTenant, label: str = "نمونه", *, owner: bool = False, phone: str | None = None
) -> Person:
    """عضو فعال با موبایل تأییدشده و رمز. همان کسی که نقش «مدیر» یا «فروشنده» را در آزمون بازی می‌کند."""
    user_id, membership_id, phone = uuid7(), uuid7(), phone or fake_mobile()
    with db.admin() as conn:
        conn.execute(
            "INSERT INTO core.app_user (id, kind, display_name, created_via) VALUES (%s, 'human', %s, 'provisioning')",
            (user_id, f"کاربر {label}"),
        )
        conn.execute(
            "INSERT INTO core.user_login_identifier (user_id, kind, value, verified_at, is_primary)"
            " VALUES (%s, 'phone', %s, now(), true)",
            (user_id, phone),
        )
        conn.execute(
            "INSERT INTO core.user_credential (user_id, password_hash, password_changed_at) VALUES (%s, %s, now())",
            (user_id, _HASH),
        )
    enter(db, tenant, user_id, membership_id, owner=owner)
    return Person(Member(tenant.ref, user_id), membership_id, phone)


def enter(
    db: Database, tenant: SeedTenant, user_id: UUID, membership_id: UUID | None = None, *, owner: bool = False
) -> UUID:
    """عضویت فعال کاربر موجود در این مستأجر."""
    membership_id = membership_id or uuid7()
    with db.admin() as conn:
        conn.execute(
            "INSERT INTO core.tenant_membership (id, tenant_id, user_id, status, joined_at, is_owner)"
            " VALUES (%s, %s, %s, 'active', now(), false)",
            (membership_id, tenant.id, user_id),
        )
        if owner:
            make_owner(conn, tenant, membership_id)
    if not owner:
        joined(tenant, membership_id)
    return membership_id


def make_owner(conn: Any, tenant: SeedTenant, membership_id: UUID) -> None:
    """مالک دوم را مالک کنونی می‌افزاید؛ تریگر جز او را نمی‌پذیرد (INV-IAM-15). نقش «همهٔ مجوزها» همراه مالکیت است."""
    conn.execute(
        "SELECT set_config('app.tenant_id', %s, true), set_config('app.user_id', %s, true)",
        (str(tenant.id), str(tenant.owner.user_id)),
    )
    conn.execute("UPDATE core.tenant_membership SET is_owner = true WHERE id = %s", (membership_id,))
    conn.execute(
        "INSERT INTO core.role_assignment (tenant_id, membership_id, role_id, granted_by)"
        " SELECT tenant_id, %s, id, %s FROM core.role WHERE tenant_id = %s AND code = 'owner'",
        (membership_id, tenant.owner.user_id, tenant.id),
    )


def owner_membership(db: Database, tenant: SeedTenant) -> UUID:
    found = value(
        db,
        "SELECT id FROM core.tenant_membership WHERE tenant_id = %s AND user_id = %s",
        tenant.id,
        tenant.owner.user_id,
    )
    assert isinstance(found, UUID)
    return found


def value(db: Database, sql: str, *params: object) -> Any:
    """نخستین ستون نخستین ردیف با چشم ابرکاربر، یا None."""
    with db.admin() as conn:
        row = conn.execute(sql, params).fetchone()
    return row[0] if row is not None else None


def execute(db: Database, sql: str, *params: object) -> None:
    with db.admin() as conn:
        conn.execute(sql, params)


def events(db: Database, user_id: UUID) -> list[str]:
    with db.admin() as conn:
        rows = conn.execute("SELECT event FROM core.auth_event WHERE user_id = %s ORDER BY id", (user_id,)).fetchall()
    return [str(row[0]) for row in rows]


WIDE = ((100_000, 60),)


def unlimited(settings: Settings) -> Settings:
    """بی سقف نرخ، برای آزمونی که خود سقف موضوعش نیست و ده‌ها درخواست می‌فرستد."""
    names = (RateClass.AUTH_LOGIN, RateClass.AUTH_LOGIN_NAME, RateClass.AUTH_OTP_SEND, RateClass.AUTH_VERIFY)
    return settings.model_copy(update={"http": HttpSettings(rate_limits=dict.fromkeys(names, WIDE))})


class Browser:
    """کوکی‌ها را با قاعدهٔ مرورگر نگه می‌دارد (`__Host-` فقط با `Secure`، `Path=/` و بی `Domain`) و مثل برنامهٔ وب کوکی
    CSRF را در سرآیند برمی‌گرداند."""

    def __init__(self, http: httpx.AsyncClient, host: str) -> None:
        self.http = http
        self.host = host
        self.cookies: dict[str, str] = {}
        self.attributes: dict[str, Mapping[str, str]] = {}

    @property
    def token(self) -> str | None:
        return self.cookies.get(SESSION_COOKIE)

    async def call(
        self,
        method: str,
        path: str,
        body: object = None,
        *,
        csrf: bool = True,
        headers: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        sent = {"Host": self.host, **(headers or {})}
        if self.cookies:
            sent["Cookie"] = "; ".join(f"{name}={text}" for name, text in self.cookies.items())
        if csrf and method not in {"GET", "HEAD"} and CSRF_COOKIE in self.cookies:
            sent["X-HK-CSRF"] = self.cookies[CSRF_COOKIE]
        response = await self.http.request(method, f"{API}{path}", json=body, headers=sent)
        for line in response.headers.get_list("set-cookie"):
            self._keep(line)
        return response

    async def get(self, path: str) -> httpx.Response:
        return await self.call("GET", path)

    async def post(self, path: str, body: object = None, **options: Any) -> httpx.Response:
        return await self.call("POST", path, body, **options)

    async def patch(self, path: str, body: object, *, version: int) -> httpx.Response:
        return await self.call("PATCH", path, body, headers={"If-Match": f'"{version}"'})

    async def login(self, who: Person, password: str | None = None) -> httpx.Response:
        return await self.post("/auth/login", {"login": who.phone, "password": password or who.password})

    def _keep(self, line: str) -> None:
        jar = SimpleCookie(line)
        (name, morsel), *more = jar.items()
        assert not more
        assert name.startswith("__Host-")
        assert morsel["secure"]
        assert morsel["path"] == "/"
        assert not morsel["domain"]
        self.attributes[name] = dict(morsel)
        if morsel["max-age"] == "0":
            self.cookies.pop(name, None)
        else:
            self.cookies[name] = morsel.value


class NativeApp:
    """اپ ویندوز، اندروید یا صندوق: توکن در بدنهٔ پاسخ می‌آید و در سرآیند `Authorization` می‌رود."""

    def __init__(self, http: httpx.AsyncClient, host: str, app: str) -> None:
        self.http = http
        self.host = host
        self.app = app
        self.token: str | None = None

    async def call(
        self, method: str, path: str, body: object = None, *, headers: Mapping[str, str] | None = None
    ) -> httpx.Response:
        sent = {"Host": self.host, "X-HK-Client": f"{self.app}/2027.1.0", **(headers or {})}
        if self.token is not None:
            sent.setdefault("Authorization", f"Bearer {self.token}")
        return await self.http.request(method, f"{API}{path}", json=body, headers=sent)

    async def get(self, path: str) -> httpx.Response:
        return await self.call("GET", path)

    async def post(self, path: str, body: object = None, **options: Any) -> httpx.Response:
        return await self.call("POST", path, body, **options)

    async def login(self, who: Person) -> httpx.Response:
        response = await self.post("/auth/login", {"login": who.phone, "password": who.password})
        if response.status_code == 200 and response.json()["session"] is not None:
            self.token = response.json()["session"]["access_token"]
        return response


class _Provider:
    """`FakeSms` در قالب درگاه `SmsSender`."""

    def __init__(self, sms: FakeSms) -> None:
        self._sms = sms

    async def send_pattern(self, to: str, pattern: str, params: Mapping[str, str], idem_key: str) -> SmsResult:
        await self._sms.send_pattern(to, pattern, params, idem_key)
        return SmsResult(provider="test", message_id=idem_key)

    async def send_text(self, to: str, text: str, idem_key: str) -> SmsResult:
        await self._sms.send_text(to, text, idem_key)
        return SmsResult(provider="test", message_id=idem_key)


class IdentityApp:
    def __init__(self, asgi: Any, runtime: IdentityRuntime, sms: FakeSms, stack: AsyncExitStack[bool | None]) -> None:
        self.asgi = asgi
        self.runtime = runtime
        self.sms = sms
        self._stack = stack

    async def browser(self, tenant: TenantRef) -> Browser:
        return Browser(await self._http(), f"{tenant.slug}.localhost")

    async def native(self, tenant: TenantRef, app: str = "windows") -> NativeApp:
        return NativeApp(await self._http(), f"{tenant.slug}.localhost", app)

    async def _http(self) -> httpx.AsyncClient:
        """نشانی هر کلاینت تازه است تا سقف نرخ IP دو آزمون به هم نرسد."""
        number = next(_addresses)
        address = f"10.{number >> 16 & 63}.{number >> 8 & 255}.{number & 255}"
        transport = httpx.ASGITransport(app=self.asgi, raise_app_exceptions=False, client=(address, 40000))
        client = httpx.AsyncClient(transport=transport, base_url="https://localhost")
        return await self._stack.enter_async_context(client)

    @staticmethod
    def uncached() -> None:
        """همان اثر گذشتن ۳۰ ثانیه: گواهی بعدی از پایگاه داده خوانده می‌شود."""
        CREDENTIALS.clear()

    def age_second_factor(self, db: Database, who: Person) -> None:
        """همان اثر گذشتن ۱۶ دقیقه از عامل دوم همهٔ نشست‌های این کاربر."""
        execute(
            db, "UPDATE core.user_session SET mfa_at = now() - interval '16 minutes' WHERE user_id = %s", who.user_id
        )
        self.uncached()

    async def step_up(self, client: Browser | NativeApp, who: Person) -> None:
        """عامل دوم تازه با کد پیامکی، که کارهای بحرانی می‌خواهند."""
        asked = await client.post("/auth/otp/request", {"purpose": "mfa"})
        assert asked.status_code == 202, asked.text
        body = {"method": "otp_sms", "challenge": asked.json()["challenge"], "code": await self.code_for(who.phone)}
        verified = await client.post("/auth/mfa/verify", body)
        assert verified.status_code == 200, verified.text
        if isinstance(client, NativeApp):
            client.token = verified.json()["session"]["access_token"]

    async def code_for(self, phone: str) -> str:
        """کدی که به این شماره رفت. فرستادن پس از پاسخ است، پس اول پایان آن را می‌بیند."""
        await self.runtime.sms.drain()
        return self.sms.last(phone).params["code"]


@dataclass(frozen=True, slots=True)
class Enrolled:
    who: Person
    secret: bytes
    recovery_codes: list[str]
    browser: Browser

    def code(self, offset: int = 0) -> str:
        return totp_code(self.secret, int(time.time()) // 30 + offset)


async def away_from_the_step_edge(margin_s: float = 5) -> None:
    """گام رمزساز در چند درخواست بعدی عوض نمی‌شود؛ کد گام پیشین لب مرز ۳۰ ثانیه دو گام کهنه می‌شد."""
    left = 30 - time.time() % 30
    if left < margin_s:
        await asyncio.sleep(left + 0.05)


async def enrol(app: IdentityApp, tenant: SeedTenant, who: Person) -> Enrolled:
    """کاربری که با رمز و کد پیامکی وارد شده و برنامهٔ رمزساز را ثبت کرده است. ثبت با کد گام پیشین است تا گام کنونی برای
    خود آزمون بماند."""
    browser = await app.browser(tenant.ref)
    assert (await browser.login(who)).status_code == 200
    await app.step_up(browser, who)
    started = await browser.post("/auth/totp", {"password": who.password})
    assert started.status_code == 200, started.text
    raw = totp_secret(started)
    await away_from_the_step_edge()
    confirmed = await browser.post("/auth/totp/confirm", {"code": totp_code(raw, int(time.time()) // 30 - 1)})
    assert confirmed.status_code == 200, confirmed.text
    return Enrolled(who, raw, confirmed.json()["recovery_codes"], browser)


def totp_secret(started: httpx.Response) -> bytes:
    text = started.json()["secret"]
    return base64.b32decode(text + "=" * (-len(text) % 8))


async def sign_in(app: IdentityApp, tenant: SeedTenant, who: Person, *, strong: bool = True) -> Browser:
    """نشست تازه؛ `strong` یعنی با عامل دوم. مالک و کسی که مجوز بحرانی دارد همیشه عامل دوم می‌دهند."""
    browser = await app.browser(tenant.ref)
    response = await browser.login(who)
    assert response.status_code == 200, response.text
    if response.json()["status"] == "mfa_required":
        ticket = response.json()["mfa_token"]
        asked = await browser.post("/auth/otp/request", {"purpose": "mfa", "token": ticket})
        body = {"mfa_token": ticket, "method": "otp_sms", "challenge": asked.json()["challenge"]}
        entered = await browser.post("/auth/mfa/verify", {**body, "code": await app.code_for(who.phone)})
        assert entered.status_code == 200, entered.text
    elif strong:
        await app.step_up(browser, who)
    return browser


# ---------------------------------------------------------------- دعوت و عضویت

MANAGE = {"core.member.read", "core.member.invite", "core.member.manage", "core.member.contact.read"}


async def invite(browser: Browser, phone: str, **more: object) -> httpx.Response:
    body = {"phone": phone, "display_name": "همکار تازه", **more}
    return await browser.post("/core/members/invitations", body)


async def link_for(app: IdentityApp, phone: str) -> tuple[str, str]:
    """(شناسهٔ دعوت، توکن) از پیوندی که پیامک شده است."""
    await app.runtime.sms.drain()
    message = app.sms.last(phone)
    assert message.pattern == "invitation"
    found = re.fullmatch(
        r"(?:https://[^/]+)?/invitation/([0-9a-f-]{36})#(hki\.[A-Za-z0-9_-]{43})", message.params["link"]
    )
    assert found is not None, message.params["link"]
    return found[1], found[2]


async def prove(app: IdentityApp, browser: Browser, phone: str, token: str) -> httpx.Response:
    asked = await browser.post("/auth/otp/request", {"purpose": "invitation", "token": token})
    assert asked.status_code == 202, asked.text
    return await browser.post(
        "/auth/otp/verify", {"challenge": asked.json()["challenge"], "code": await app.code_for(phone)}
    )


async def join(
    app: IdentityApp, tenant: SeedTenant, phone: str, name: str = "نام خودم"
) -> tuple[Browser, httpx.Response]:
    """صاحب شماره با مرورگری تازه آخرین دعوتش را می‌پذیرد."""
    invitation, token = await link_for(app, phone)
    guest = await app.browser(tenant.ref)
    entered = await prove(app, guest, phone, token)
    assert entered.status_code == 200, entered.text
    body = {"token": token, "display_name": name}
    return guest, await guest.post(f"/core/members/invitations/{invitation}/accept", body)


def role(db: Database, tenant: SeedTenant, code: str) -> UUID:
    found = value(db, "SELECT id FROM core.role WHERE tenant_id = %s AND code = %s", tenant.id, code)
    assert isinstance(found, UUID)
    return found


def status_of(db: Database, membership_id: UUID | str) -> str:
    return str(value(db, "SELECT status FROM core.tenant_membership WHERE id = %s", membership_id))


# ---------------------------------------------------------------- برنامه


@asynccontextmanager
async def signing_in(settings: Settings, sms: FakeSms, **runtime: Any) -> AsyncIterator[IdentityApp]:
    """برنامهٔ واقعی با `SessionResolver` واقعی. `runtime` فیلدهای `IdentityRuntime` را عوض می‌کند (`clock`، `keys`)."""
    app = create_app(settings.plane, settings.role, settings=settings)
    async with app.router.lifespan_context(app), AsyncExitStack[bool | None]() as stack:
        real = identity_runtime()
        tested = replace(real, sms=SmsOutbox([_Provider(sms)]), **runtime)
        configure_identity(tested)
        CREDENTIALS.clear()
        try:
            yield IdentityApp(app, tested, sms, stack)
        finally:
            await tested.sms.drain()
            configure_identity(real)
            CREDENTIALS.clear()
