"""استثنای یک کار یا تحویل برای لاگ، بی دادهٔ کسب‌وکار (INV-SEC-02).

پیام `pydantic.ValidationError` خود مقدارهای نادرست را دارد: نام مشتری، نشانی، مبلغ. پوشانندهٔ لاگ فقط الگوهای رقمی را
می‌شناسد، پس این‌جا جای پیام فقط محل و نوع هر خطا می‌ماند.
"""

from __future__ import annotations

import re

from pydantic import ValidationError

__all__ = ["InvalidDataError", "loggable"]

_FIELD = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_MAX_ERRORS = 20


class InvalidDataError(Exception):
    """جانشین `ValidationError` در لاگ."""


def loggable(exc: BaseException, _seen: frozenset[int] = frozenset()) -> BaseException:
    """همان استثنا برای `exc_info`. هر `ValidationError`ی که علت، زمینه یا عضو گروهش باشد با جانشینش عوض می‌شود."""
    if id(exc) in _seen:
        return exc
    seen = _seen | {id(exc)}
    shown = exc
    if isinstance(exc, ValidationError):
        shown = InvalidDataError(_places(exc))
    elif isinstance(exc, BaseExceptionGroup):
        shown = exc.derive([loggable(inner, seen) for inner in exc.exceptions])
    cause, context, suppressed = exc.__cause__, exc.__context__, exc.__suppress_context__
    shown.__cause__ = loggable(cause, seen) if cause is not None else None
    shown.__context__ = loggable(context, seen) if context is not None else None
    shown.__suppress_context__ = suppressed
    return shown.with_traceback(exc.__traceback__)


def _places(exc: ValidationError) -> str:
    errors = exc.errors(include_url=False, include_context=False, include_input=False)
    shown = [f"{'.'.join(map(_place, e['loc'])) or '(root)'}: {e['type']}" for e in errors[:_MAX_ERRORS]]
    return f"{exc.title}, {len(errors)} errors; {'; '.join(shown)}"


def _place(part: int | str) -> str:
    """کلید یک `dict` هم داده است؛ فقط چیزی که شکل نام فیلد دارد نوشته می‌شود."""
    return str(part) if isinstance(part, int) or _FIELD.fullmatch(part) else "*"
