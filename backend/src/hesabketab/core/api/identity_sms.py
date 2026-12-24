"""درگاه پیامک `core`: آنچه `integrations` پیاده می‌کند و هر ناحیهٔ `core` که پیام می‌فرستد می‌خواهد."""

from __future__ import annotations

from hesabketab.core.infra.identity_sms import SmsResult, SmsSender, SmsSenderFactory, sms_senders

__all__ = ["SmsResult", "SmsSender", "SmsSenderFactory", "sms_senders"]
