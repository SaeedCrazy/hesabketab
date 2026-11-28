"""لاگ ساخت‌یافته با structlog (۰۱ D-15، §۵-۱۷).

خروجی JSON در stdout (یا نمایش خوانا در توسعه با `HK_LOG_FORMAT=console`). contextvarها (`request_id`) را
`RequestContextMiddleware` bind و reset می‌کند. `redact_sensitive` مقدار کلیدهای حساس را می‌پوشاند؛ پوشاندن الگوهای
رقمی (کارت، شبا، کد ملی؛ INV-SEC-02) با `RedactingProcessor` کامل فاز ۱ می‌آید.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import MutableMapping
from typing import Any

import structlog

__all__ = ["SENSITIVE_KEYS", "configure_logging", "redact_sensitive"]

SENSITIVE_KEYS: frozenset[str] = frozenset(
    {"password", "passwd", "secret", "token", "authorization", "cookie", "set-cookie", "dsn", "api_key", "otp", "pin"}
)
REDACTED = "[REDACTED]"


def _is_sensitive(key: str) -> bool:
    lowered = key.lower()
    return lowered in SENSITIVE_KEYS or lowered.endswith(("_password", "_secret", "_token", "_dsn", "_key"))


def redact_sensitive(_: Any, __: str, event_dict: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    for key in list(event_dict):
        if _is_sensitive(key):
            event_dict[key] = REDACTED
    return event_dict


def configure_logging(level: str = "INFO", fmt: str = "json") -> None:
    numeric = logging.getLevelNamesMapping()[level]
    renderer: Any = structlog.dev.ConsoleRenderer() if fmt == "console" else structlog.processors.JSONRenderer()
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            redact_sensitive,
            structlog.processors.format_exc_info,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(numeric),
        logger_factory=structlog.PrintLoggerFactory(sys.stdout),
        cache_logger_on_first_use=True,
    )
    # لاگ کتابخانه‌ها (uvicorn، alembic) از stdlib و با همان سطح به stderr
    logging.basicConfig(level=numeric, stream=sys.stderr, format="%(levelname)s [%(name)s] %(message)s")
