"""لاگ ساخت‌یافته با structlog (۰۱ D-15، §۵-۱۷).

خروجی JSON در stdout (یا نمایش خوانا در توسعه با `HK_LOG_FORMAT=console`). contextvarها (`request_id`) را
`RequestContextMiddleware` bind و reset می‌کند. `redact_sensitive` پس از `format_exc_info` اجرا می‌شود تا متن استثنا را
هم ببیند: مقدار کلیدهای حساس را در هر عمق (dict، list، سرآیندها) می‌پوشاند و در متن‌ها توکن، رمز DSN، query حساس نشانی،
پارامترهای SQL و سطر DETAIL پایگاه داده را. لاگ stdlib (uvicorn، alembic) همان پوشاندن متن را با `RedactingFormatter`
دارد. پوشاندن الگوهای رقمی (کارت، شبا، کد ملی؛ INV-SEC-02) با `RedactingProcessor` کامل فاز ۱ می‌آید.
"""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import Mapping, MutableMapping, Sequence
from collections.abc import Set as AbstractSet
from typing import Any, override

import structlog

__all__ = ["REDACTED", "RedactingFormatter", "configure_logging", "is_sensitive_key", "redact_sensitive", "redact_text"]

REDACTED = "[REDACTED]"
_MAX_DEPTH = 12

# نام کلید پس از کوچک‌سازی و تبدیل «-»، «.» و فاصله به «_»؛ شکل چسبیده (apiKey، accessToken) هم پوشش دارد
_SENSITIVE_WORDS = (
    r"passw(?:or)?d|passphrase|secret|authorization|cookie|api_?key|private_?key|credentials?"
    r"|(?:^|_)(?:otp|pin|dsn|pwd|jwt|cvv2?)$|token$|_key$|_pem$"
)
_SENSITIVE_KEY = re.compile(_SENSITIVE_WORDS)
# همان مجموعه برای نام پارامتر درون متن. همهٔ تکرارها کران دارند: متن لاگ (مسیر URL) را کلاینت می‌سازد و تکرار بی‌کران
# برای ورودی خصمانه زمان درجهٔ دو می‌برد.
_NAME_IN_TEXT = (
    r"[\w.-]{0,40}(?:passw(?:or)?d|passphrase|secret|authorization|cookie|api[_-]?key|private[_-]?key|credentials?|token)"
    r"[\w.-]{0,40}|[\w.-]{0,40}[_-](?:key|pem|otp|pin|pwd)|otp|pin|pwd|jwt|cvv2?"
)
_TEXT_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    # SQLAlchemy بی hide_parameters: «[parameters: {...}]» تا پایان همان بند
    (re.compile(r"\[parameters: .*?\](?=\s*(?:\n|$))", re.DOTALL), f"[parameters: {REDACTED}]"),
    # PostgreSQL مقدار سطر و کلید را در DETAIL می‌نویسد (تا پیشوند بعدی یا خط خالی)
    (
        re.compile(r"^(\s*DETAIL:)[^\n]*(?:\n(?!\s*(?:HINT|CONTEXT|SCHEMA|TABLE|COLUMN|\[SQL|\(Background)|\s*\n)[^\n]*)*",
                   re.MULTILINE),
        rf"\1 {REDACTED}",
    ),
    # رمز در نشانی: scheme://user:password@host
    (re.compile(r"(\b[a-z][a-z0-9+.-]{0,20}://[^\s:/@'\"]{0,128}:)[^\s'\"]{0,512}(@)", re.IGNORECASE),
     rf"\1{REDACTED}\2"),
    # repr یا JSON: 'authorization': 'Bearer …'
    (
        re.compile(rf"((['\"])(?:{_NAME_IN_TEXT})\2\s*[:=]\s*)(?:b?'(?:[^'\\]|\\.)*'|b?\"(?:[^\"\\]|\\.)*\"|[^\s,}})\]]+)",
                   re.IGNORECASE),
        rf"\1{REDACTED}",
    ),
    # query و conninfo: ?token=…، &api_key=…، password=…
    (re.compile(rf"(?<![\w.-])((?:{_NAME_IN_TEXT})\s?=\s?)(?:'[^']*'|\"[^\"]*\"|[^\s&'\",;)\]}}]+)", re.IGNORECASE),
     rf"\1{REDACTED}"),
    # سرآیند در متن: Authorization: …، و طرح‌های احراز هویت در هر جا
    (re.compile(r"\b((?:proxy-)?authorization|(?:set-)?cookie)(\s*:\s*)(?!\[REDACTED\])[^\n'\"]+", re.IGNORECASE),
     rf"\1\2{REDACTED}"),
    (re.compile(r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{6,}", re.IGNORECASE), rf"\1 {REDACTED}"),
)  # fmt: skip


def is_sensitive_key(key: object) -> bool:
    return _SENSITIVE_KEY.search(re.sub(r"[-.\s]+", "_", str(key)).lower()) is not None


def redact_text(text: str) -> str:
    for pattern, replacement in _TEXT_RULES:
        text = pattern.sub(replacement, text)
    return text


def _redact_items(items: Sequence[Any] | AbstractSet[Any], depth: int) -> list[Any]:
    # جفت (نام، مقدار)، مثل سرآیندهای خام ASGI
    match items:
        case (str() | bytes() as raw, _) if isinstance(items, tuple):
            name = raw.decode("latin-1") if isinstance(raw, bytes) else raw
            if is_sensitive_key(name):
                return [name, REDACTED]
        case _:
            pass
    return [_redact(item, depth) for item in items]


def _redact(value: Any, depth: int = 0) -> Any:
    if value is None or isinstance(value, bool | int | float):
        return value
    if depth < _MAX_DEPTH:
        if isinstance(value, Mapping):
            return {
                k if isinstance(k, str) else str(k): REDACTED if is_sensitive_key(k) else _redact(v, depth + 1)
                for k, v in value.items()
            }
        if isinstance(value, Sequence | AbstractSet) and not isinstance(value, str | bytes | bytearray | memoryview):
            return _redact_items(value, depth + 1)
    # هر شیء دیگر همان repr می‌شود که JSONRenderer می‌ساخت، با پوشاندن
    return redact_text(value if isinstance(value, str) else repr(value))


def redact_sensitive(_: Any, __: str, event_dict: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    for key, value in list(event_dict.items()):
        event_dict[key] = REDACTED if is_sensitive_key(key) else _redact(value)
    return event_dict


class RedactingFormatter(logging.Formatter):
    """قالب لاگ stdlib؛ متن پایانی (با traceback) پوشانده می‌شود."""

    @override
    def format(self, record: logging.LogRecord) -> str:
        return redact_text(super().format(record))


def configure_logging(level: str = "INFO", fmt: str = "json") -> None:
    numeric = logging.getLevelNamesMapping()[level]
    # plain_traceback: قالب rich متغیرهای محلی را هم چاپ می‌کند
    renderer: Any = (
        structlog.dev.ConsoleRenderer(exception_formatter=structlog.dev.plain_traceback)
        if fmt == "console"
        else structlog.processors.JSONRenderer()
    )
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.format_exc_info,
            redact_sensitive,  # پس از format_exc_info و درست پیش از renderer: هیچ متنی از کنارش رد نمی‌شود
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(numeric),
        logger_factory=structlog.PrintLoggerFactory(sys.stdout),
        cache_logger_on_first_use=True,
    )
    # لاگ کتابخانه‌ها (uvicorn، alembic) از stdlib و با همان سطح به stderr
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(RedactingFormatter("%(levelname)s [%(name)s] %(message)s"))
    logging.basicConfig(level=numeric, handlers=[handler])
