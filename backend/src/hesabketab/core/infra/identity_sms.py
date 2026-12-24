"""درگاه پیامک از دید `core` (۰۲ §۵.۱۳) و فرستادن پس از COMMIT.

یال import از `core` به `integrations` ممنوع است (۰۱ §۵-۱)؛ پس `Protocol` این‌جاست، `integrations.api.sms` همان را دوباره
صادر می‌کند و پیاده‌سازی آن از راه درگاه `sms_senders` به `core` می‌رسد.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Coroutine, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

import structlog

from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.ports import Port, declare_port
from hesabketab.kernel.settings import Settings

__all__ = [
    "SmsLookup",
    "SmsOutbox",
    "SmsOutcomeUnknownError",
    "SmsRefusedError",
    "SmsResult",
    "SmsSender",
    "SmsSenderFactory",
    "open_senders",
    "sms_senders",
]

log = structlog.get_logger(__name__)
_SEND_TIMEOUT_S = 12.0  # یک فرستنده خودش میان سرویس‌دهنده‌ها جابه‌جا می‌شود؛ سقف هر کدام در تنظیمات است
_SENDERS_TRIED = 2  # سرویس‌دهندهٔ اول و یک جایگزین
_MAX_PARALLEL_SENDS = 20
_DRAIN_S = 15.0  # بیش از بدترین حالت یک پیام
_MAX_WAITING = 1000  # وقتی سرویس‌دهنده کند است سیل درخواست حافظه را پر نمی‌کند


@dataclass(frozen=True, slots=True)
class SmsResult:
    """سرویس‌دهنده پیام را پذیرفت؛ رسیدن به گوشی را فقط پیگیری بعدی نشان می‌دهد."""

    provider: str
    message_id: str


class SmsRefusedError(Exception):
    """پیام نرفت و این معلوم است: نشانی در دسترس نبود یا همهٔ سرویس‌دهنده‌ها نپذیرفتند. تلاش دوباره امن است."""


class SmsOutcomeUnknownError(Exception):
    """درخواست رفت و پاسخی نیامد؛ شاید پیام رسیده باشد. همان کلید نباید از راه دیگری فرستاده شود.

    `final=True`: پرسیدن دوباره هم چیزی نمی‌گوید، چون سرویس‌دهنده استعلام ندارد.
    """

    def __init__(self, message: str, *, final: bool = False) -> None:
        super().__init__(message)
        self.final = final


@runtime_checkable
class SmsLookup(Protocol):
    """فرستنده‌ای که می‌تواند بگوید پیام یک کلید رفته است یا نه؛ برای کاری که پس از فرستادن کشته شده است."""

    async def find(self, idem_key: str) -> SmsResult | None:
        """`None` یعنی قطعاً نرفته است. نامعلوم: `SmsOutcomeUnknownError`."""
        ...


class SmsSender(Protocol):
    """یک سرویس‌دهنده. شکست یا نپذیرفتن پیام استثناست. `idem_key` یکسان نباید دو پیام بفرستد."""

    async def send_pattern(self, to: str, pattern: str, params: Mapping[str, str], idem_key: str) -> SmsResult:
        """پیام با الگوی تأییدشده؛ کد یک‌بارمصرف فقط از این راه می‌رود."""
        ...

    async def send_text(self, to: str, text: str, idem_key: str) -> SmsResult: ...


class SmsSenderFactory(Protocol):
    def __call__(self, settings: Settings) -> Sequence[SmsSender]:
        """فرستنده‌ها به ترتیب اولویت: دومی فقط وقتی است که اولی شکست بخورد. پیکربندی نادرست استثناست و فرایند بالا
        نمی‌آید."""
        ...


sms_senders: Port[SmsSenderFactory] = declare_port("sms_senders")


def open_senders(settings: Settings) -> Sequence[SmsSender] | None:
    """فرستنده‌های این فرایند. None: نقشی که ماژول `integrations` را ندارد (`edge`)."""
    try:
        factory = sms_senders.get()
    except ProblemError:  # درگاه بسته نشده است
        log.warning("sms_not_available", role=settings.role.value)
        return None
    return factory(settings)


class SmsOutbox:
    """پیامکی که پس از COMMIT و پس از پاسخ می‌رود (تصمیم §S04): کد فقط در حافظهٔ همین فرایند است.

    پاسخ «کد فرستاده شد» منتظر سرویس‌دهنده نمی‌ماند؛ وگرنه زمان پاسخ می‌گفت شماره ثبت شده است یا نه. شکست هر دو
    سرویس‌دهنده در لاگ می‌آید، بی شماره و بی متن.
    """

    def __init__(self, senders: Sequence[SmsSender] | None, *, timeout_s: float = _SEND_TIMEOUT_S) -> None:
        self._senders = senders
        self._timeout_s = timeout_s
        self._tasks: set[asyncio.Task[None]] = set()
        self._slots = asyncio.Semaphore(_MAX_PARALLEL_SENDS)

    @property
    def available(self) -> bool:
        return self._senders is not None

    def require(self) -> None:
        """پیش از پذیرش درخواست کد: این فرایند پیامک دارد؟ (نقش `edge` ماژول `integrations` را ندارد.)"""
        if self._senders is None:
            raise ProblemError(ErrorCode.INTERNAL_PORT_MISSING, params={"port": sms_senders.name})

    def spawn(self, work: Coroutine[Any, Any, None]) -> None:
        if len(self._tasks) >= _MAX_WAITING:
            work.close()
            log.error("sms_queue_full", waiting=len(self._tasks))
            return
        task = asyncio.create_task(self._guarded(work))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _guarded(self, work: Awaitable[None]) -> None:
        async with self._slots:
            try:
                await work
            except Exception as exc:  # noqa: BLE001 — پاسخ درخواست رفته است؛ متن خطا ممکن است شماره داشته باشد
                log.error("sms_work_failed", reason=type(exc).__name__)

    async def deliver(self, to: str, pattern: str, params: Mapping[str, str], idem_key: str) -> bool:
        """فرستندهٔ اول با مهلت، و در صورت شکست یک جایگزین؛ کلید یکسان جلوی دو پیام یک سرویس‌دهنده را می‌گیرد."""
        for number, sender in enumerate((self._senders or ())[:_SENDERS_TRIED], start=1):
            try:
                async with asyncio.timeout(self._timeout_s):
                    await sender.send_pattern(to, pattern, params, idem_key)
            except SmsOutcomeUnknownError:  # شاید رفته باشد؛ کاربر پس از یک دقیقه کد تازه می‌خواهد
                break
            except Exception as exc:  # noqa: BLE001 — هر شکست سرویس‌دهنده؛ متن آن نوشته نمی‌شود
                log.warning("sms_failed", attempt=number, pattern=pattern, reason=type(exc).__name__)
                continue
            return True
        log.error("sms_not_delivered", pattern=pattern)
        return False

    async def drain(self) -> None:
        """پایان کارهای در جریان، برای خاموش شدن و آزمون. پیامکی که تا این مهلت نرفته است رها می‌شود؛ کاربر کد تازه
        می‌گیرد و خاموش شدن فرایند گیر نمی‌کند."""
        if self._tasks:
            _, late = await asyncio.wait(set(self._tasks), timeout=_DRAIN_S)
            for task in late:
                task.cancel()
