"""یک سرویس‌دهندهٔ پیامک با پروتکل HTTP، از روی تنظیمات (برنامهٔ فاز ۱ §S07).

سه پایان دارد: پذیرفته، نپذیرفته (`SmsRefusedError`) و نامعلوم (`SmsOutcomeUnknownError`). نامعلوم یعنی درخواست رفته و
پاسخ روشنی نیامده است: قطع تماس، مهلت، خطای 5xx که از دروازهٔ میانی هم می‌آید، یا پاسخ موفقی که نتیجه‌اش خوانده نمی‌شود.
فرق این دو جلوی پیام دوم را می‌گیرد.
متن خطا شماره، متن پیام و نشانی کامل را ندارد؛ در نشانی بعضی سرویس‌دهنده‌ها کلید هم هست.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import timedelta
from typing import Any
from urllib.parse import urlencode

from hesabketab.core.api import SmsOutcomeUnknownError, SmsRefusedError, SmsResult
from hesabketab.integrations.domain.sms.template import TemplateError, at_path, fill, fill_url
from hesabketab.kernel.outbound.client import OutboundError, OutboundHttpClient, OutboundResponse
from hesabketab.kernel.outbound.policy import EgressDeniedError
from hesabketab.kernel.settings import SecretResolutionError, SmsProviderSettings

__all__ = ["HttpSmsSender"]

_SERVER_ERROR = 500
_UNAVAILABLE = 503  # سرویس می‌گوید درخواست را نگرفته است
_NOT_FOUND = 404
_LOOKUP_TIMEOUT = timedelta(seconds=3)
_CONTENT_TYPES = {"json": "application/json", "form": "application/x-www-form-urlencoded"}


class HttpSmsSender:
    def __init__(self, name: str, config: SmsProviderSettings, client: OutboundHttpClient) -> None:
        self.name = name
        self.timeout = timedelta(seconds=config.timeout_s)
        self._config = config
        self._client = client

    async def send_pattern(self, to: str, pattern: str, params: Mapping[str, str], idem_key: str) -> SmsResult:
        code = self._config.patterns.get(pattern)
        if code is None:
            raise SmsRefusedError(f"{self.name} has no code for the pattern {pattern!r}")
        values = {"to": to, "key": idem_key, "pattern": code}
        return await self._send(self._config.pattern_url, self._config.pattern_body, values, params)

    async def send_text(self, to: str, text: str, idem_key: str) -> SmsResult:
        values = {"to": to, "key": idem_key, "text": text}
        return await self._send(self._config.text_url, self._config.text_body, values, {})

    async def find(self, idem_key: str) -> SmsResult | None:
        """آیا سرویس‌دهنده پیام این کلید را دارد؟ پاسخ ناخوانا «نه» نیست؛ نامعلوم است."""
        config = self._config
        if config.lookup_url is None:
            raise SmsOutcomeUnknownError(f"{self.name} cannot look up a message", final=True)
        try:
            values = self._known({"key": idem_key})
            response = await self._client.request(
                "GET",
                fill_url(config.lookup_url, values),
                headers=self._headers(values),
                timeout=min(self.timeout, _LOOKUP_TIMEOUT),
            )
        except (OutboundError, EgressDeniedError, SecretResolutionError) as exc:
            raise SmsOutcomeUnknownError(f"{self.name} did not answer the lookup") from exc
        if response.status == _NOT_FOUND:
            return None
        document = _json(response)
        if not response.ok or document is None:
            raise SmsOutcomeUnknownError(f"{self.name} answered the lookup with status {response.status}")
        if config.lookup_path is not None and at_path(document, config.lookup_path) is None:
            return None
        return self._result(document, idem_key)

    async def _send(self, url: str, template: Any, values: Mapping[str, str], params: Mapping[str, str]) -> SmsResult:
        encoding = self._config.encoding
        try:
            values = self._known(values)
            target, body, headers = fill_url(url, values), fill(template, values, params), self._headers(values)
        except TemplateError as exc:
            raise SmsRefusedError(f"{self.name}: {exc}") from None
        except SecretResolutionError:  # پروندهٔ راز نیست یا خوانده نمی‌شود؛ هنوز چیزی نرفته است
            raise SmsRefusedError(f"{self.name}: the credential cannot be read") from None
        content = json.dumps(body, ensure_ascii=False) if encoding == "json" else urlencode(body)
        try:
            response = await self._client.request(
                "POST",
                target,
                headers={"Content-Type": _CONTENT_TYPES[encoding], **headers},
                content=content.encode(),
                timeout=self.timeout,
            )
        except EgressDeniedError as exc:
            raise SmsRefusedError(f"{self.name}: {exc}") from None
        except OutboundError as exc:
            failure = SmsOutcomeUnknownError if exc.sent else SmsRefusedError
            raise failure(f"{self.name} did not answer") from exc
        if response.status >= _SERVER_ERROR and response.status != _UNAVAILABLE:
            raise SmsOutcomeUnknownError(f"{self.name} answered with status {response.status}")
        document = _json(response)
        if not response.ok or not self._accepted(document):
            raise SmsRefusedError(f"{self.name} refused the message (status {response.status})")
        return self._result(document, values["key"])

    def _accepted(self, document: Any) -> bool:
        path = self._config.accepted_path
        if path is None:
            return True
        said = at_path(document, path)
        if said is None:  # خالی، HTML دروازهٔ میانی، بریده یا بی فیلد نتیجه: پیام شاید رفته باشد
            raise SmsOutcomeUnknownError(f"{self.name} answered without a readable result")
        return said in self._config.accepted_values

    def _result(self, document: Any, idem_key: str) -> SmsResult:
        path = self._config.message_id_path
        found = at_path(document, path) if path is not None else None
        return SmsResult(provider=self.name, message_id=(found or idem_key)[:200])

    def _known(self, values: Mapping[str, str]) -> dict[str, str]:
        return {**values, "sender": self._config.sender, "credential": self._config.credential.resolve()}

    def _headers(self, values: Mapping[str, str]) -> dict[str, str]:
        return {name: str(fill(value, values, {})) for name, value in self._config.headers.items()}


def _json(response: OutboundResponse) -> Any:
    if response.truncated:
        return None
    try:
        return json.loads(response.body)
    except (ValueError, RecursionError):
        return None
