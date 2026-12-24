"""جایگزینی میان سرویس‌دهنده‌های پیامک، بی پیام تکراری.

نفر بعدی فقط وقتی همان پیام را می‌فرستد که معلوم باشد قبلی نفرستاده است: یا خودش نپذیرفته، یا پس از بی‌پاسخ ماندن
استعلام کلید گفته است چنین پیامی ندارد. سرویس‌دهنده‌ای که نه جواب داده و نه استعلام دارد پایان نامعلوم است و هیچ‌کس
دیگری آن را نمی‌فرستد؛ پیام بعدی، مثل کد تازهٔ ورود، چند دقیقه از سرویس‌دهندهٔ سالم آغاز می‌شود.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping, Sequence

import structlog

from hesabketab.core.api import SmsOutcomeUnknownError, SmsRefusedError, SmsResult
from hesabketab.integrations.infra.sms.http_sender import HttpSmsSender

__all__ = ["FailoverSmsSender"]

log = structlog.get_logger(__name__)
_COOLDOWN_S = 120.0
_REMEMBERED = 1000


class FailoverSmsSender:
    def __init__(self, senders: Sequence[HttpSmsSender], *, clock: Callable[[], float] = time.monotonic) -> None:
        self._senders = tuple(senders)
        self._clock = clock
        self._resting: dict[str, float] = {}  # سرویس‌دهنده‌ای که جواب نداد ← پایان نوبت آخر بودن
        self._sent: OrderedDict[str, SmsResult] = OrderedDict()  # تکرار همان کلید در همین فرایند

    async def send_pattern(self, to: str, pattern: str, params: Mapping[str, str], idem_key: str) -> SmsResult:
        return await self._first(idem_key, lambda sender: sender.send_pattern(to, pattern, params, idem_key))

    async def send_text(self, to: str, text: str, idem_key: str) -> SmsResult:
        return await self._first(idem_key, lambda sender: sender.send_text(to, text, idem_key))

    async def find(self, idem_key: str) -> SmsResult | None:
        """همه را می‌پرسد، چون معلوم نیست پیش از قطع کار نوبت کدام بوده است. یک «نمی‌دانم» یعنی نامعلوم."""
        if idem_key in self._sent:
            return self._sent[idem_key]
        silent: list[SmsOutcomeUnknownError] = []
        for sender in self._senders:
            try:
                found = await sender.find(idem_key)
            except SmsOutcomeUnknownError as exc:
                silent.append(exc)
                continue
            if found is not None:
                return self._remember(idem_key, found)
        if silent:
            raise SmsOutcomeUnknownError(str(silent[0]), final=any(exc.final for exc in silent))
        return None

    async def _first(self, idem_key: str, send: Callable[[HttpSmsSender], Awaitable[SmsResult]]) -> SmsResult:
        if idem_key in self._sent:
            return self._sent[idem_key]
        for sender in self._in_order():
            try:
                return self._remember(idem_key, await send(sender))
            except SmsRefusedError as exc:
                log.warning("sms_provider_refused", provider=sender.name, reason=str(exc))
            except SmsOutcomeUnknownError as exc:
                log.warning("sms_provider_silent", provider=sender.name, reason=str(exc))
                self._resting[sender.name] = self._clock() + _COOLDOWN_S
                found = await sender.find(idem_key)  # بی استعلام: همین‌جا تمام می‌شود
                if found is not None:
                    return self._remember(idem_key, found)
        raise SmsRefusedError("no SMS provider accepted the message")

    def _in_order(self) -> list[HttpSmsSender]:
        """ترتیب تنظیمات؛ سرویس‌دهنده‌ای که همین تازگی جواب نداده است آخر می‌رود، ولی کنار نمی‌رود."""
        now = self._clock()
        return sorted(self._senders, key=lambda sender: self._resting.get(sender.name, now) > now)

    def _remember(self, idem_key: str, result: SmsResult) -> SmsResult:
        self._sent[idem_key] = result
        while len(self._sent) > _REMEMBERED:
            self._sent.popitem(last=False)
        return result
