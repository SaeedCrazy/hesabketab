"""پر کردن قالب درخواست سرویس‌دهنده و خواندن نتیجه از پاسخ JSON آن.

قالب فقط جای‌گذاری نام است، نه زبان: مقدار جای‌گذاری‌شده دوباره خوانده نمی‌شود، پس متنی که خودش `{credential}` دارد راز
را بیرون نمی‌دهد.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any
from urllib.parse import quote

__all__ = ["TemplateError", "at_path", "fill", "fill_url", "names_in"]

_NAME = re.compile(r"\{([a-z_]+(?:\.[a-z][a-z0-9_]*)?)\}")
_PARAMS = re.compile(r"\{params(?::([A-Za-z_]+):([A-Za-z_]+))?\}")


class TemplateError(ValueError):
    """قالب نامی دارد که این پیام پر نمی‌کند."""


def fill(template: Any, values: Mapping[str, str], params: Mapping[str, str]) -> Any:
    """بدنهٔ درخواست. ساختار و نوع غیرمتنی همان قالب می‌ماند."""
    if isinstance(template, str):
        if whole := _PARAMS.fullmatch(template):
            name, value = whole.groups()
            return dict(params) if name is None else [{name: k, value: v} for k, v in params.items()]
        return _filled(template, values, params, str)
    if isinstance(template, Mapping):
        return {key: fill(item, values, params) for key, item in template.items()}
    if isinstance(template, Sequence):
        return [fill(item, values, params) for item in template]
    return template


def fill_url(template: str, values: Mapping[str, str]) -> str:
    return _filled(template, values, {}, lambda value: quote(value, safe=""))


def _filled(template: str, values: Mapping[str, str], params: Mapping[str, str], encode: Callable[[str], str]) -> str:
    def value_of(match: re.Match[str]) -> str:
        name = match[1]
        found = params.get(name.removeprefix("param.")) if name.startswith("param.") else values.get(name)
        if found is None:
            raise TemplateError(f"nothing fills {{{name}}}")
        return encode(found)

    return _NAME.sub(value_of, template)


def names_in(template: Any) -> Iterator[str]:
    """نام‌هایی که قالب می‌خواهد؛ برای سنجش پیکربندی پیش از نخستین پیام."""
    if isinstance(template, str):
        if not _PARAMS.fullmatch(template):
            yield from _NAME.findall(template)
    elif isinstance(template, Mapping):
        for item in template.values():
            yield from names_in(item)
    elif isinstance(template, Sequence):
        for item in template:
            yield from names_in(item)


def at_path(document: Any, path: str) -> str | None:
    """مقدار یک مسیر نقطه‌دار (`messages.0.id`) به شکل متن. نبود، `null`، متن خالی و شیء خالی یکی‌اند: `None`."""
    for part in path.split("."):
        if isinstance(document, Mapping):
            document = document.get(part)
        elif isinstance(document, list) and part.isdecimal() and int(part) < len(document):
            document = document[int(part)]
        else:
            return None
    if document is None or document in ("", [], {}):
        return None
    if isinstance(document, bool):
        return "true" if document else "false"
    return str(document)
