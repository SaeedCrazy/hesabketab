"""درگاه ایمیل از دید `core` (۰۲ §۵.۱۳). تا مالک حساب SMTP ندهد هیچ نصبی فرستنده ندارد و کانال ایمیل بسته است."""

from __future__ import annotations

from typing import Protocol

from hesabketab.kernel.http.errors import ProblemError
from hesabketab.kernel.ports import Port, declare_port
from hesabketab.kernel.settings import Settings

__all__ = ["EmailSender", "EmailSenderFactory", "email_senders", "open_email"]


class EmailSender(Protocol):
    """شکست استثناست؛ همان دو نوع پیامک (`SmsRefusedError` و `SmsOutcomeUnknownError`) معنای تلاش دوباره را می‌گوید.
    `idem_key` در سرآیند `Message-ID` می‌آید و همان کلید دو ایمیل نمی‌فرستد."""

    async def send(self, to: str, subject: str, body: str, idem_key: str) -> str:
        """شناسهٔ پیام نزد سرویس‌دهنده."""
        ...


class EmailSenderFactory(Protocol):
    def __call__(self, settings: Settings) -> EmailSender | None:
        """None: این نصب ایمیل ندارد."""
        ...


email_senders: Port[EmailSenderFactory] = declare_port("email_senders")


def open_email(settings: Settings) -> EmailSender | None:
    try:
        factory = email_senders.get()
    except ProblemError:  # نقشی که ماژول `integrations` را ندارد
        return None
    return factory(settings)
