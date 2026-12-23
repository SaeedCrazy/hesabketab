"""نویسه‌هایی که PostgreSQL در `text` و `jsonb` نمی‌پذیرد: U+0000 و جانشین تنها (U+D800 تا U+DFFF).

هر دو در JSON با `\\u0000` و `\\ud800` فرستادنی‌اند. ورودی کاربر در مرز (`dto.Dto`) رد می‌شود؛ متنی که نباید به
خاطر محتوایش گم شود (دلیل ممیزی) با U+FFFD پاک می‌شود.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from typing import Any

__all__ = ["replace_unstorable", "unstorable_paths"]

_UNSTORABLE = re.compile("[\x00\ud800-\udfff]")
_REPLACEMENT = "\N{REPLACEMENT CHARACTER}"


def replace_unstorable(value: Any) -> Any:
    """همان مقدار JSON (متن، فهرست، شیء) با U+FFFD به‌جای هر نویسهٔ نپذیرفتنی، در کلیدها هم."""
    match value:
        case str():
            return _UNSTORABLE.sub(_REPLACEMENT, value)
        case Mapping():
            return {replace_unstorable(k): replace_unstorable(v) for k, v in value.items()}
        case list() | tuple():
            return [replace_unstorable(v) for v in value]
        case _:
            return value


def unstorable_paths(value: Any) -> Iterator[tuple[int | str, ...]]:
    """نشانی هر متن (یا کلید) نپذیرفتنی درون یک مقدار JSON خام. بی بازگشت، چون عمق بدنه را کلاینت تعیین می‌کند."""
    pending: list[tuple[Any, _Path | None]] = [(value, None)]
    while pending:
        item, path = pending.pop()
        if isinstance(item, str):
            if _UNSTORABLE.search(item):
                yield _unwind(path)
        elif isinstance(item, Mapping):
            for key, inner in item.items():
                if isinstance(key, str) and _UNSTORABLE.search(key):
                    yield _unwind(path)  # خود کلید در نشانی نمی‌آید: پاسخ خطا هم باید متن درست باشد
                elif isinstance(inner, str | Mapping | list | tuple):
                    pending.append((inner, (key, path)))
        elif isinstance(item, list | tuple):
            pending += [
                (inner, (i, path)) for i, inner in enumerate(item) if isinstance(inner, str | Mapping | list | tuple)
            ]


type _Path = tuple[int | str, _Path | None]


def _unwind(path: _Path | None) -> tuple[int | str, ...]:
    parts: list[int | str] = []
    while path is not None:
        part, path = path
        parts.append(part)
    return tuple(reversed(parts))
