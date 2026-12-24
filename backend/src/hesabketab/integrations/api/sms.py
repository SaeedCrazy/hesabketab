"""فرستندهٔ پیامک (برنامهٔ فاز ۱ §S04، §۴-۳ ردیف پیامک). این نسخه فقط فرستندهٔ ساختگی دارد؛ آداپتر HTTP با برش S07 می‌آید.

فرستندهٔ ساختگی در نصب واقعی ساخته نمی‌شود: کد ورودی که به هیچ گوشی‌ای نمی‌رسد، یا در پرونده‌ای می‌ماند، نباید بی‌صدا
جای پیامک واقعی را بگیرد.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path

import structlog

from hesabketab.core.api import SmsResult, SmsSender
from hesabketab.kernel.settings import Deployment, Settings

__all__ = ["DEV_SMS_LOG", "FakeSmsSender", "SmsConfigurationError", "SmsResult", "SmsSender", "SmsSenders"]

DEV_SMS_LOG = "dev_sms.log"
_MAX_REMEMBERED = 1000
log = structlog.get_logger(__name__)


class SmsConfigurationError(RuntimeError):
    """پیامک این نصب پیکربندی نشده است؛ فرایند نباید بالا بیاید."""


class FakeSmsSender:
    """پیام‌ها را در حافظه نگه می‌دارد. در `dev` در پرونده‌ای با دسترسی `0600` هم می‌نویسد تا برنامه‌نویس کد را ببیند؛ در
    لاگ برنامه هرگز نمی‌آید."""

    def __init__(self, deployment: Deployment, *, log_file: Path | None = None) -> None:
        if deployment not in {"dev", "test"}:
            raise SmsConfigurationError(f"the fake SMS sender never runs with deployment={deployment}")
        self.sent: list[dict[str, object]] = []
        self._file = log_file

    async def send_pattern(self, to: str, pattern: str, params: Mapping[str, str], idem_key: str) -> SmsResult:
        return self._record(idem_key, {"to": to, "pattern": pattern, "params": dict(params)})

    async def send_text(self, to: str, text: str, idem_key: str) -> SmsResult:
        return self._record(idem_key, {"to": to, "text": text})

    def _record(self, idem_key: str, message: dict[str, object]) -> SmsResult:
        if all(earlier["idem_key"] != idem_key for earlier in self.sent):
            self.sent = [*self.sent[1 - _MAX_REMEMBERED :], {"idem_key": idem_key, **message}]
            if self._file is not None:
                fd = os.open(self._file, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "a", encoding="utf-8") as stream:
                    stream.write(json.dumps(message, ensure_ascii=False) + "\n")
        return SmsResult(provider="fake", message_id=idem_key)


class SmsSenders:
    """پیاده‌سازی درگاه `sms_senders`."""

    def __call__(self, settings: Settings) -> Sequence[SmsSender]:
        if settings.deployment not in {"dev", "test"}:
            raise SmsConfigurationError(
                f"no SMS provider is configured and the fake sender never runs with deployment={settings.deployment}"
            )
        return (FakeSmsSender(settings.deployment, log_file=_dev_log(settings)),)


def _dev_log(settings: Settings) -> Path | None:
    if settings.deployment != "dev":
        return None
    folder = settings.object_store.fs_root.parent
    try:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / DEV_SMS_LOG
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600))
    except OSError as exc:
        log.warning("dev_sms_log_unavailable", folder=str(folder), reason=exc.strerror, setting="HK_OBJECT_STORE")
        return None
    log.info("dev_sms_log", path=str(path))
    return path
