"""فرستندهٔ پیامک ساختگی با امضای درگاه پیامک (۰۲ §۵.۱۳): هیچ چیز بیرون نمی‌رود و هر پیام ضبط می‌شود."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class SentSms:
    to: str
    idem_key: str
    pattern: str | None = None
    params: Mapping[str, str] = field(default_factory=dict)
    text: str | None = None


class FakeSms:
    def __init__(self) -> None:
        self.sent: list[SentSms] = []
        self.fail_with: Exception | None = None  # شکست سرویس‌دهنده را شبیه می‌سازد

    async def send_pattern(self, to: str, pattern: str, params: Mapping[str, str], idem_key: str) -> SentSms:
        return self._record(SentSms(to=to, idem_key=idem_key, pattern=pattern, params=dict(params)))

    async def send_text(self, to: str, text: str, idem_key: str) -> SentSms:
        return self._record(SentSms(to=to, idem_key=idem_key, text=text))

    def _record(self, message: SentSms) -> SentSms:
        if self.fail_with is not None:
            raise self.fail_with
        for earlier in self.sent:
            if earlier.idem_key == message.idem_key:  # تکرار همان درخواست پیام دوم نمی‌فرستد
                return earlier
        self.sent.append(message)
        return message

    def last(self, to: str) -> SentSms:
        return next(m for m in reversed(self.sent) if m.to == to)
