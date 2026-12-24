"""سرویس‌دهندهٔ ساختگی پیامک روی یک سوکت واقعی، و وابستگی‌های زمان اجرای پیام برای آزمون."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote

from tests.support.database import Database
from tests.support.tenants import Member, SeedTenant, fake_mobile

from hesabketab.core.infra.identity_sms import SmsOutcomeUnknownError, SmsRefusedError, SmsResult
from hesabketab.core.infra.notifications_runtime import ServiceRuntime, configure_services
from hesabketab.kernel.security.local_keys import key_manager_for
from hesabketab.kernel.settings import SecretRef, Settings, SmsProviderSettings, SmsSettings
from hesabketab.kernel.storage import object_store_for

__all__ = [
    "ALERT_TEMPLATE",
    "SMS_TEMPLATE",
    "FakeProvider",
    "Heard",
    "RecordingSms",
    "grant_sms_credit",
    "offer_alert",
    "offer_sms",
    "provider_settings",
    "reachable",
    "serving_with",
    "sms_settings",
    "using_services",
]

SMS_TEMPLATE = "core.test_notice"  # قالب عادی آزمون در دستهٔ `core.system`، با پیامک و درون‌برنامه و ایمیل
ALERT_TEMPLATE = "core.test_alert"  # پیامک دستهٔ امنیتی؛ خود محصول هنوز فقط کد ورود را دارد که از صف نمی‌گذرد

type Mood = str  # ok | refuse | refuse_body | unavailable | error | silent | lost


@dataclass(frozen=True, slots=True)
class Heard:
    """یک درخواست، همان‌طور که سرویس‌دهنده دید."""

    path: str
    headers: Mapping[str, str]
    body: Any


@dataclass
class FakeProvider:
    """`mood` رفتار با پیام بعدی است: `silent` پیام را می‌گیرد و جواب نمی‌دهد؛ `lost` جواب نمی‌دهد و پیام را هم ندارد."""

    mood: Mood = "ok"
    lookup: str = "ok"  # ok | broken | silent
    accepted: dict[str, Any] = field(default_factory=dict)  # کلید ← بدنه؛ پیامی که به گوشی می‌رسد
    deliveries: list[str] = field(default_factory=list)  # کلید هر پیامی که رفته، با تکرار
    heard: list[Heard] = field(default_factory=list)
    raw: bytes | None = None  # بدنهٔ خام پاسخ 200 به پیامی که رفته است
    port: int = 0

    @asynccontextmanager
    async def serving(self) -> AsyncIterator[FakeProvider]:
        self._hung: set[asyncio.Task[Any]] = set()
        server = await asyncio.start_server(self._talk, "127.0.0.1", 0)
        self.port = server.sockets[0].getsockname()[1]
        try:
            yield self
        finally:
            server.close()
            for task in self._hung:
                task.cancel()
            await asyncio.gather(*self._hung, return_exceptions=True)

    async def _talk(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        self._hung.add(task)
        try:
            heard = await _read(reader)
            self.heard.append(heard)
            status, body = await self._answer(heard)
            content = body if isinstance(body, bytes) else json.dumps(body).encode()
            writer.write(f"HTTP/1.1 {status} X\r\nContent-Length: {len(content)}\r\n\r\n".encode() + content)
            await writer.drain()
        finally:
            self._hung.discard(task)
            writer.close()

    async def _answer(self, heard: Heard) -> tuple[int, Any]:
        if heard.path.startswith("/status/"):
            return await self._look_up(unquote(heard.path.removeprefix("/status/")))
        key = heard.headers.get("x-message-key", "")
        match self.mood:
            case "refuse":
                return 400, {"message": "bad number"}
            case "refuse_body":
                return 200, {"return": {"status": 411}}
            case "unavailable":
                return 503, {}
            case "lost":
                await asyncio.sleep(3600)
        self.accepted[key] = heard.body
        self.deliveries.append(key)
        if self.mood == "error":
            return 500, {}
        if self.mood == "silent":
            await asyncio.sleep(3600)
        said = {"return": {"status": 200}, "entries": [{"messageid": 7000 + len(self.deliveries)}]}
        return 200, said if self.raw is None else self.raw

    async def _look_up(self, key: str) -> tuple[int, Any]:
        if self.lookup == "silent":
            await asyncio.sleep(3600)
        if self.lookup == "broken":
            return 502, {}
        if key not in self.accepted:
            return 200, {"entries": []}
        return 200, {"entries": [{"messageid": 7000 + self.deliveries.index(key) + 1}]}


async def _read(reader: asyncio.StreamReader) -> Heard:
    head = (await reader.readuntil(b"\r\n\r\n")).decode()
    first, *lines = head.split("\r\n")
    headers = {name.lower(): value.strip() for name, _, value in (line.partition(":") for line in lines if line)}
    content = await reader.readexactly(int(headers.get("content-length", "0")))
    kind = headers.get("content-type", "")
    body = json.loads(content) if content and "json" in kind else content.decode()
    return Heard(first.split(" ")[1], headers, body)


def provider_settings(provider: FakeProvider, *, lookup: bool = True, **changes: Any) -> SmsProviderSettings:
    """شکل رایج سرویس‌دهنده‌های ایرانی: کلید در سرآیند، متغیرها فهرست نام و مقدار، و نتیجهٔ واقعی درون بدنهٔ 200."""
    base = f"http://127.0.0.1:{provider.port}"
    return SmsProviderSettings.model_validate(
        {
            "credential": SecretRef.parse("env://HK_T_SMS_CREDENTIAL"),
            "sender": "3000",
            "headers": {"x-api-key": "{credential}", "x-message-key": "{key}"},
            "pattern_url": f"{base}/pattern",
            "pattern_body": {"mobile": "{to}", "templateId": "{pattern}", "parameters": "{params:name:value}"},
            "patterns": {"otp": "100001", "invitation": "100002"},
            "text_url": f"{base}/text",
            "text_body": {"receptor": ["{to}"], "message": "{text}", "line": "{sender}"},
            "accepted_path": "return.status",
            "accepted_values": ("200",),
            "message_id_path": "entries.0.messageid",
            "lookup_url": f"{base}/status/{{key}}" if lookup else None,
            "lookup_path": "entries.0.messageid" if lookup else None,
            "timeout_s": 1,
            **changes,
        }
    )


def sms_settings(settings: Settings, **providers: SmsProviderSettings) -> Settings:
    """`settings` با این سرویس‌دهنده‌ها؛ ترتیب آن‌ها همان ترتیب جایگزینی است."""
    sms = SmsSettings(providers=dict(providers), order=tuple(providers))
    return settings.model_copy(update={"sms": sms, "egress_allowlist": frozenset({"127.0.0.1"})})


def serving_with(
    settings: Settings, *, sms: Any = None, email: Any = None, prepaid: bool = False, **others: Any
) -> ServiceRuntime:
    """`prepaid=True` همان نصب ابری است: پیامک خط پلتفرم اعتبار پیش‌خرید می‌خواهد."""
    if prepaid:
        settings = settings.model_copy(update={"deployment": "saas"})
    ports: dict[str, Any] = {
        "keys": lambda: key_manager_for(settings),
        "store": lambda: object_store_for(settings),
        **others,
    }
    return ServiceRuntime(settings=settings, sms=sms, email=email, **ports)


@contextmanager
def using_services(runtime: ServiceRuntime) -> Iterator[ServiceRuntime]:
    previous = configure_services(runtime)
    try:
        yield runtime
    finally:
        configure_services(previous)


class RecordingSms:
    """فرستنده‌ای که می‌شمارد. `mood`: ok، refuse، unknown (رفته ولی پاسخ نیامده)، lost (نرفته و پاسخ نیامده) یا broken
    (خطایی که قراردادش نیست)."""

    def __init__(self, mood: str = "ok", *, lookup: bool = True, final: bool = False) -> None:
        self.mood, self.lookup, self.final = mood, lookup, final
        self.sent: list[tuple[str, str, str]] = []  # کلید، شماره، متن

    async def send_pattern(self, to: str, pattern: str, params: Mapping[str, str], idem_key: str) -> SmsResult:
        return await self.send_text(to, f"{pattern}:{json.dumps(dict(params), ensure_ascii=False)}", idem_key)

    async def send_text(self, to: str, text: str, idem_key: str) -> SmsResult:
        if self.mood == "refuse":
            raise SmsRefusedError("refused on request")
        if self.mood == "broken":
            raise RuntimeError("a fault of the sender itself")
        if self.mood != "lost":
            self.sent.append((idem_key, to, text))
        if self.mood in {"unknown", "lost"}:
            raise SmsOutcomeUnknownError("no answer", final=self.final)
        return SmsResult("recorder", idem_key[:8])

    async def find(self, idem_key: str) -> SmsResult | None:
        if not self.lookup:
            raise SmsOutcomeUnknownError("no lookup", final=True)
        known = any(key == idem_key for key, _, _ in self.sent)
        return SmsResult("recorder", idem_key[:8]) if known else None


def offer_sms(db: Database) -> str:
    """قالب آزمون در کاتالوگ پایگاه: هنوز هیچ خبر عادی خود محصول پیامک ندارد."""
    with db.admin() as conn:
        for channel in ("in_app", "sms", "email"):
            conn.execute(
                "INSERT INTO core.notification_template_def (code, category, channel, locale, subject, body, variables,"
                " tenant_overridable) VALUES (%s, 'core.system', %s, 'fa-IR', 'خبر', 'خبر {text}', '{text}', true)"
                " ON CONFLICT DO NOTHING",
                (SMS_TEMPLATE, channel),
            )
    return SMS_TEMPLATE


def offer_alert(db: Database) -> str:
    with db.admin() as conn:
        conn.execute(
            "INSERT INTO core.notification_template_def (code, category, channel, locale, body, variables,"
            " tenant_overridable) VALUES (%s, 'core.security', 'sms', 'fa-IR', 'هشدار {text}', '{text}', false)"
            " ON CONFLICT DO NOTHING",
            (ALERT_TEMPLATE,),
        )
    return ALERT_TEMPLATE


def reachable(db: Database, member: Member, *, email: str | None = None, prefers: str | None = "sms") -> str:
    """شمارهٔ (و ایمیل) تأییدشدهٔ عضو، و انتخاب کانال او در دستهٔ `core.system`."""
    phone = fake_mobile()
    with db.admin() as conn:
        for kind, value in (("phone", phone), ("email", email)):
            if value is not None:
                conn.execute(
                    "INSERT INTO core.user_login_identifier (user_id, kind, value, verified_at)"
                    " VALUES (%s, %s, %s, now())",
                    (member.user_id, kind, value),
                )
        if prefers is not None:
            conn.execute(
                "INSERT INTO core.notification_preference (tenant_id, user_id, category, channel, enabled)"
                " VALUES (%s, %s, 'core.system', %s, true)",
                (member.tenant.tenant_id, member.user_id, prefers),
            )
    return phone


def grant_sms_credit(db: Database, tenant: SeedTenant, parts: int | None, *, version: int = 1) -> None:
    """سند حالت مطلوب با این سقف پیامک؛ امضا کار S08 است و این‌جا موضوع آزمون نیست."""
    document = json.dumps({"credit": {} if parts is None else {"credit.sms_parts": parts}})
    with db.admin() as conn:
        conn.execute(
            "INSERT INTO core.tenant_desired_state (tenant_id, version, document, doc_sha256, signature, kid)"
            " VALUES (%(t)s, %(v)s, %(d)s, sha256(convert_to(%(d)s, 'UTF8')), %(s)s, 'test')"
            " ON CONFLICT (tenant_id) DO UPDATE SET version = excluded.version, document = excluded.document,"
            " doc_sha256 = excluded.doc_sha256",
            {"t": tenant.id, "v": version, "d": document, "s": b"0" * 64},
        )
