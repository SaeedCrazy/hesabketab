"""فرستندهٔ ایمیل. تا حساب SMTP نباشد فقط فرستندهٔ ساختگی آزمون هست و کانال ایمیل پیش‌فرض بسته است (برنامهٔ فاز ۱ §۴-۳)."""

from __future__ import annotations

from dataclasses import dataclass, field

from hesabketab.core.api import EmailSender
from hesabketab.kernel.settings import Deployment, Settings

__all__ = ["EmailConfigurationError", "EmailSenders", "FakeEmailSender", "SentEmail"]


class EmailConfigurationError(RuntimeError):
    """ایمیلی که به هیچ صندوقی نمی‌رسد نباید بی‌صدا جای ایمیل واقعی را بگیرد؛ فرایند بالا نمی‌آید."""


@dataclass(frozen=True, slots=True)
class SentEmail:
    to: str = field(repr=False)
    subject: str = field(repr=False)
    body: str = field(repr=False)
    idem_key: str


class FakeEmailSender:
    """در حافظه نگه می‌دارد؛ هیچ چیز بیرون نمی‌رود."""

    def __init__(self, deployment: Deployment) -> None:
        if deployment not in {"dev", "test"}:
            raise EmailConfigurationError(f"the fake e-mail sender never runs with deployment={deployment}")
        self.sent: list[SentEmail] = []

    async def send(self, to: str, subject: str, body: str, idem_key: str) -> str:
        if all(earlier.idem_key != idem_key for earlier in self.sent):
            self.sent = [*self.sent[-999:], SentEmail(to, subject, body, idem_key)]
        return idem_key


class EmailSenders:
    """پیاده‌سازی درگاه `email_senders`."""

    def __call__(self, settings: Settings) -> EmailSender | None:
        return FakeEmailSender(settings.deployment) if settings.email.kind == "fake" else None
