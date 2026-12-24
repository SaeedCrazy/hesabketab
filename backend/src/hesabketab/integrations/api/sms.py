"""فرستندهٔ پیامک (برنامهٔ فاز ۱ §S04 و §S07، §۴-۳ ردیف پیامک): سرویس‌دهنده‌های تنظیمات، یا فرستندهٔ ساختگی.

فرستندهٔ ساختگی در نصب واقعی ساخته نمی‌شود: کد ورودی که به هیچ گوشی‌ای نمی‌رسد، یا در پرونده‌ای می‌ماند، نباید بی‌صدا
جای پیامک واقعی را بگیرد.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from urllib.parse import urlsplit

import structlog

from hesabketab.core.api import SmsResult, SmsSender
from hesabketab.integrations.domain.sms.template import names_in
from hesabketab.integrations.infra.sms.failover import FailoverSmsSender
from hesabketab.integrations.infra.sms.http_sender import HttpSmsSender
from hesabketab.kernel.outbound.client import OutboundHttpClient
from hesabketab.kernel.outbound.policy import EgressPolicy
from hesabketab.kernel.settings import Deployment, SecretResolutionError, Settings, SmsProviderSettings

__all__ = ["DEV_SMS_LOG", "FakeSmsSender", "SmsConfigurationError", "SmsResult", "SmsSender", "SmsSenders"]

DEV_SMS_LOG = "dev_sms.log"
REQUIRED_PATTERNS = frozenset({"otp", "invitation"})  # الگوهایی که هویت می‌فرستد (S04)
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

    async def find(self, idem_key: str) -> SmsResult | None:
        known = any(earlier["idem_key"] == idem_key for earlier in self.sent)
        return SmsResult(provider="fake", message_id=idem_key) if known else None

    def _record(self, idem_key: str, message: dict[str, object]) -> SmsResult:
        if all(earlier["idem_key"] != idem_key for earlier in self.sent):
            self.sent = [*self.sent[1 - _MAX_REMEMBERED :], {"idem_key": idem_key, **message}]
            if self._file is not None:
                fd = os.open(self._file, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "a", encoding="utf-8") as stream:
                    stream.write(json.dumps(message, ensure_ascii=False) + "\n")
        return SmsResult(provider="fake", message_id=idem_key)


class SmsSenders:
    """پیاده‌سازی درگاه `sms_senders`: آداپتر HTTP با سرویس‌دهنده‌های تنظیمات، و در `dev` و `test` بی آن‌ها فرستندهٔ
    ساختگی."""

    def __call__(self, settings: Settings) -> Sequence[SmsSender]:
        if settings.sms.providers:
            return (_provider_chain(settings),)
        if settings.deployment not in {"dev", "test"}:
            raise SmsConfigurationError(
                f"no SMS provider is configured (HK_SMS) and the fake sender never runs with "
                f"deployment={settings.deployment}"
            )
        return (FakeSmsSender(settings.deployment, log_file=_dev_log(settings)),)


def _provider_chain(settings: Settings) -> FailoverSmsSender:
    policy = EgressPolicy.listed(settings, allow_private_network=True)  # در SaaS بی‌اثر است
    client = OutboundHttpClient(policy)
    providers = settings.sms.providers
    problems = [
        f"sms.providers.{name}: {problem}"
        for name, provider in providers.items()
        for problem in _problems(provider, settings.egress_allowlist)
    ]
    if problems:
        raise SmsConfigurationError("; ".join(problems))
    return FailoverSmsSender([HttpSmsSender(name, providers[name], client) for name in settings.sms.order])


def _problems(provider: SmsProviderSettings, allowlist: frozenset[str]) -> Iterator[str]:
    """خطایی که وگرنه با نخستین کد ورود پیدا می‌شد. مقدار راز در متن نمی‌آید."""
    try:
        provider.credential.resolve()
    except SecretResolutionError:
        yield "the credential cannot be read"
    urls = {"pattern_url": provider.pattern_url, "text_url": provider.text_url, "lookup_url": provider.lookup_url}
    for name, url in urls.items():
        host = urlsplit(url).hostname if url is not None else None
        if url is not None and host not in allowlist:
            yield f"the host of {name} is not in egress_allowlist"
    if missing := sorted(REQUIRED_PATTERNS - provider.patterns.keys()):
        yield f"no pattern code for {', '.join(missing)}"
    shared = {"to", "key", "sender", "credential"}
    checked = (
        ("pattern_body", provider.pattern_body, shared | {"pattern"}),
        ("text_body", provider.text_body, shared | {"text"}),
        ("headers", provider.headers, {"credential", "sender", "key"}),
        ("pattern_url", provider.pattern_url, {"credential", "sender", "key"}),
        ("text_url", provider.text_url, {"credential", "sender", "key"}),
        ("lookup_url", provider.lookup_url, {"credential", "key"}),
    )
    for name, template, known in checked:
        given = {n for n in names_in(template) if not (name == "pattern_body" and n.startswith("param."))}
        if unknown := sorted(given - known):
            yield f"{name} uses unknown names: {', '.join(unknown)}"
    for name, body in (("pattern_body", provider.pattern_body), ("text_body", provider.text_body)):
        if "to" not in set(names_in(body)):
            yield f"{name} does not use {{to}}"
        flat = all(isinstance(value, str) and not value.startswith("{params") for value in body.values())
        if provider.encoding == "form" and not flat:
            yield f"{name} must be flat text for a form"
    if provider.accepted_path is not None and not provider.accepted_values:
        yield "accepted_path needs accepted_values"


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
