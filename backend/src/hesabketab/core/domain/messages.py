"""متن‌های ثابتی که خود سرور به کاربر می‌گوید و خطا یا قالب اعلان نیستند، به فارسی و انگلیسی.

متن خطا در `core/api/errors/*.yaml` و متن اعلان در `core.notification_template_def` است. این‌جا فقط تکه‌هایی است که در آن
متن‌ها می‌نشیند، و پیامی که قالب پایگاه داده ندارد.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

__all__ = ["CATALOGUE", "Phrase"]

type Text = Mapping[Literal["fa-IR", "en-US"], str]

CATALOGUE: Mapping[str, Text] = {
    "core.client.web": {"fa-IR": "مرورگر", "en-US": "a browser"},
    "core.client.pos": {"fa-IR": "صندوق", "en-US": "the point of sale"},
    "core.client.windows": {"fa-IR": "برنامهٔ ویندوز", "en-US": "the Windows app"},
    "core.client.android": {"fa-IR": "برنامهٔ اندروید", "en-US": "the Android app"},
    "core.work.sms": {"fa-IR": "ارسال پیامک", "en-US": "sending a text message"},
    "core.work.email": {"fa-IR": "ارسال ایمیل", "en-US": "sending an e-mail"},
    "core.work.background": {"fa-IR": "پردازش پس‌زمینه", "en-US": "background processing"},
    "core.invitation.subject": {"fa-IR": "دعوت به حساب‌کتاب", "en-US": "Invitation to HesabKetab"},
    "core.invitation.body": {
        "fa-IR": (
            "شما به یک کسب‌وکار در حساب‌کتاب دعوت شده‌اید.\n"
            "برای پذیرفتن، پیوند زیر را باز کنید و کدی را که به شمارهٔ موبایل خودتان می‌آید وارد کنید:\n\n{link}\n\n"
            "اگر این دعوت را نمی‌شناسید، کاری لازم نیست."
        ),
        "en-US": (
            "You are invited to a business in HesabKetab.\n"
            "To accept, open the link below and enter the code sent to your own mobile number:\n\n{link}\n\n"
            "If you do not know this invitation, you can ignore it."
        ),
    },
}


@dataclass(frozen=True, slots=True)
class Phrase:
    """یک متن کاتالوگ. زبانش را متنی که در آن می‌نشیند تعیین می‌کند، نه کسی که خبر را می‌نویسد."""

    code: str

    def __post_init__(self) -> None:
        if self.code not in CATALOGUE:
            raise LookupError(f"message {self.code!r} is not in the catalogue")

    def say(self, locale: str) -> str:
        text = CATALOGUE[self.code]
        return text["en-US"] if locale == "en-US" else text["fa-IR"]
