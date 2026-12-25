"""لاگ ساخت‌یافته با structlog (۰۱ D-15، §۵-۱۷).

خروجی JSON در stdout (یا نمایش خوانا در توسعه با `HK_LOG_FORMAT=console`). contextvarها (`request_id`) را
`RequestContextMiddleware` bind و reset می‌کند. `redact_sensitive` پس از `format_exc_info` اجرا می‌شود تا متن استثنا را
هم ببیند: مقدار کلیدهای حساس را در هر عمق (dict، list، سرآیندها) می‌پوشاند و در متن‌ها توکن، رمز DSN، query حساس نشانی،
پارامترهای SQL و سطر DETAIL پایگاه داده را. لاگ stdlib (uvicorn، alembic) همان پوشاندن متن را با `RedactingFormatter`
دارد و لاگ دسترسی query را هرگز نمی‌نویسد. الگوهای رقمی دادهٔ شخصی (کارت، شبا، موبایل، کد ملی؛ INV-SEC-02) را `pii` در هر
متن، عدد و کلید می‌پوشاند، در شکل کدشدهٔ نشانی (`%DB%B0`) و گریز JSON هم. هر متن پیش از سنجش سقف طول دارد.
"""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import Mapping, MutableMapping, Sequence
from collections.abc import Set as AbstractSet
from typing import Any, override
from urllib.parse import unquote_plus

import structlog

from hesabketab.kernel.observability.pii import redact_pii

__all__ = ["REDACTED", "RedactingFormatter", "configure_logging", "is_sensitive_key", "redact_sensitive", "redact_text"]

REDACTED = "[REDACTED]"
_MAX_DEPTH = 12
_MAX_REDACTED = 64 * 1024  # متن بلندتر پیش از سنجش بریده می‌شود: کلاینت طول متن خطا را تعیین می‌کند، نه زمان پاسخ را
_MAX_LOGGED = 16 * 1024
_MAX_DECODES = 3

# نام کلید پس از شکستن camelCase، کوچک‌سازی و تبدیل «-»، «.» و فاصله به «_»
_KEY_WORDS = (
    "otp|totp|hotp|mfa|pin|dsn|pwd|jwt|cvv2?|passcodes?|recovery|backup|verification|assertion|challenge|signature|seed"
)
_SENSITIVE_KEY = re.compile(
    r"passw(?:or)?d|passphrase|secret|authorization|cookie|api_?key|private_?key|credentials?"
    rf"|(?:^|_)(?:{_KEY_WORDS}|token)(?:_|$)|tokens?$|_key$|_pem$"
)
# همان مجموعه برای نام پارامتر درون متن. همهٔ تکرارها کران دارند: متن لاگ (مسیر URL) را کلاینت می‌سازد و تکرار بی‌کران
# برای ورودی خصمانه زمان درجهٔ دو می‌برد.
_NAME_IN_TEXT = (
    r"[\w.-]{0,40}(?:passw(?:or)?d|passphrase|secret|authorization|cookie|api[_-]?key|private[_-]?key|credentials?|token)"
    r"[\w.-]{0,40}|[\w.-]{0,40}[_-](?:key|pem)"
    rf"|(?:[\w.-]{{0,40}}[_.-])?(?:{_KEY_WORDS})(?:[_.-][\w.-]{{0,40}}|Codes?)?"
)
_PARAMETERS_START = "[parameters: "
_PARAMETERS_END = re.compile(r"\](?=[ \t]*(?:\n|\Z))")
_TEXT_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    # PostgreSQL مقدار سطر و کلید را در DETAIL می‌نویسد (تا پیشوند بعدی یا خط خالی)
    (
        re.compile(
            r"^([ \t]*DETAIL:)[^\n]*"
            r"(?:\n(?![ \t]*(?:HINT|CONTEXT|SCHEMA|TABLE|COLUMN|\[SQL|\(Background)|[ \t]*\n)[^\n]*)*",
            re.MULTILINE,
        ),
        rf"\1 {REDACTED}",
    ),
    # رمز در نشانی: scheme://user:password@host
    (re.compile(r"(\b[a-z][a-z0-9+.-]{0,20}://[^\s:/@'\"]{0,128}:)[^\s'\"]{0,512}(@)", re.IGNORECASE),
     rf"\1{REDACTED}\2"),
    # repr یا JSON: 'authorization': 'Bearer …'، "recovery_codes": ["…", "…"]
    (
        re.compile(rf"((['\"])(?:{_NAME_IN_TEXT})\2\s?[:=]\s?)"
                   r"(?:b?'(?:[^'\\]|\\.)*(?:'|\Z)|b?\"(?:[^\"\\]|\\.)*(?:\"|\Z)|[\[({][^\])}]*[\])}]?|[^\s,}\])]+)",
                   re.IGNORECASE),
        rf"\1{REDACTED}",
    ),
    # query و conninfo: ?token=…، &api_key=…، password=…
    (re.compile(rf"(?<![\w.-])((?:{_NAME_IN_TEXT})\s?=\s?)(?:'[^']*'|\"[^\"]*\"|[^\s&'\",;)\]}}]+)", re.IGNORECASE),
     rf"\1{REDACTED}"),
    # سرآیند در متن: Authorization: …، و طرح‌های احراز هویت در هر جا
    (re.compile(r"\b((?:proxy-)?authorization|(?:set-)?cookie)(\s?:\s?)(?!\[REDACTED\])[^\n'\"]+", re.IGNORECASE),
     rf"\1\2{REDACTED}"),
    (re.compile(r"\b(Bearer|Basic)\s[A-Za-z0-9._~+/=-]{6,}", re.IGNORECASE), rf"\1 {REDACTED}"),
)  # fmt: skip
# رقم فارسی و عربی و جداکننده‌هایی که JSON یا repr بایت‌ها با گریز نوشته است: \u06f0، \xdb\xb0، \u200c، \xe2\x80\x8c
_ESCAPED_DIGIT = re.compile(r"\\(?:u06[6f]|xdb\\xb|xd9\\xa)([0-9])", re.IGNORECASE)
_ESCAPED_SPACE = re.compile(r"\\(?:u00a0|xc2\\xa0|u200c|u202f|u201[0-5]|xe2\\x80\\x(?:8c|af|9[0-5]))", re.IGNORECASE)
# نیمهٔ شماره‌ای که لب مرز بریده شده الگوی خودش را ندارد؛ دور می‌افتد
_CUT_NUMBER = re.compile(r"[\d\W]*\Z")
_WORD = re.compile(r"[^\s\"'<>]+")
_ACCESS_LOGGER = "uvicorn.access"
_QUERY = re.compile(r"\?[^\s\"]*")


def is_sensitive_key(key: object) -> bool:
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", str(key)[:256])
    return _SENSITIVE_KEY.search(re.sub(r"[-.\s]", "_", words).lower()) is not None


def redact_text(text: str) -> str:
    if len(text) > _MAX_REDACTED:
        edge = _MAX_REDACTED - 128
        text = text[:edge] + _CUT_NUMBER.sub(" …", text[edge:_MAX_REDACTED], count=1)
    text = _ESCAPED_SPACE.sub(" ", _ESCAPED_DIGIT.sub(r"\1", _redact_parameters(text)))
    text = _WORD.sub(_redact_encoded, _redact_plain(text))
    if len(text) <= _MAX_LOGGED:
        return text
    # آغاز و پایان، چون علت در آخرین سطرهای traceback است
    half = _MAX_LOGGED // 2
    return f"{text[:half]}\n… {len(text) - 2 * half} characters …\n{text[-half:]}"


def _redact_plain(text: str) -> str:
    for pattern, replacement in _TEXT_RULES:
        text = pattern.sub(replacement, text)
    return redact_pii(text)


def _redact_parameters(text: str) -> str:
    """«[parameters: {...}]» از SQLAlchemy، تا پایان همان بند؛ بند بی پایان تا آخر متن. یک گذر خطی."""
    parts: list[str] = []
    position = 0
    while (start := text.find(_PARAMETERS_START, position)) >= 0:
        parts += [text[position:start], _PARAMETERS_START, REDACTED, "]"]
        end = _PARAMETERS_END.search(text, start)
        if end is None:
            return "".join(parts)
        position = end.end()
    return "".join((*parts, text[position:]))


def _redact_encoded(word: re.Match[str]) -> str:
    """نشانی و فرم کدشده (`%DB%B0…`، `ali+0912…`): شکل بازشده سنجیده می‌شود و فقط اگر چیزی پوشاند جای اصل می‌نشیند."""
    decoded = word[0]
    if "%" not in decoded and "+" not in decoded:
        return decoded
    for _ in range(_MAX_DECODES):
        previous, decoded = decoded, unquote_plus(decoded, errors="replace")
        cleaned = _redact_plain(decoded)
        if cleaned != decoded:
            return cleaned
        if decoded == previous:
            break
    return word[0]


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
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int | float):  # کد ملی یا کارتی که عدد شده است
        raw = repr(value)
        return value if redact_pii(raw) == raw else redact_pii(raw)
    if isinstance(value, bytes | bytearray):
        return redact_text(value[: _MAX_REDACTED + 1].decode("utf-8", "backslashreplace"))
    if depth < _MAX_DEPTH:
        if isinstance(value, Mapping):
            # کلید هم داده است: {"0912…": "sent"}
            return {
                redact_text(str(k)): REDACTED if is_sensitive_key(k) else _redact(v, depth + 1)
                for k, v in value.items()
            }
        if isinstance(value, Sequence | AbstractSet) and not isinstance(value, str | memoryview):
            return _redact_items(value, depth + 1)
    # هر شیء دیگر همان repr می‌شود که JSONRenderer می‌ساخت، با پوشاندن
    return redact_text(value if isinstance(value, str) else repr(value))


def redact_sensitive(_: Any, __: str, event_dict: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    return {redact_text(k): REDACTED if is_sensitive_key(k) else _redact(v) for k, v in event_dict.items()}


class RedactingFormatter(logging.Formatter):
    """قالب لاگ stdlib؛ متن پایانی (با traceback) پوشانده می‌شود. لاگ دسترسی query ندارد: جست‌وجوی کاربر دادهٔ شخصی است."""

    @override
    def format(self, record: logging.LogRecord) -> str:
        text = super().format(record)
        if record.name == _ACCESS_LOGGER:
            text = _QUERY.sub(f"?{REDACTED}", text)
        return redact_text(text)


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
    # alembic هنگام import شش خط دربارهٔ افزونه‌های خودش می‌نویسد؛ در خروجی هر فرمان اپراتور فقط شلوغی است
    logging.getLogger("alembic.runtime.plugins").setLevel(max(numeric, logging.WARNING))
