"""ارجاع به راز (۰۱ D-18): جای راز در پیکربندی، نه خود راز.

`openbao://<mount>/<path>#<field>`، `file:///run/secrets/<name>`، `dpapi://machine/<name>` (فقط ویندوز) و `env://<VAR>`
(فقط dev و test). این ماژول فقط `file://` و `env://` را می‌خواند؛ `openbao://` و `dpapi://` کار `KeyManager` است.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Literal, override

from pydantic import GetCoreSchemaHandler
from pydantic_core import CoreSchema, core_schema

__all__ = ["SecretRef", "SecretResolutionError"]

SecretScheme = Literal["openbao", "file", "dpapi", "env"]
_ENV_VAR_RE = re.compile(r"^[A-Z_][A-Z0-9_]*$")
# openbao://<mount>/<path>#<field>: mount، هر بخش مسیر و field ناخالی‌اند (بی بخش تهی مثل «a//b»، «/a» یا «a/»)
# و فاصله، «#»، «?» یا نویسهٔ کنترلی ندارند. مسیر دست‌کم یک بخش دارد.
_OPENBAO_SEGMENT = r"[^/\s#?\x00-\x1f\x7f]+"
_OPENBAO_RE = re.compile(rf"{_OPENBAO_SEGMENT}(?:/{_OPENBAO_SEGMENT})+#{_OPENBAO_SEGMENT}")


class SecretResolutionError(RuntimeError):
    """راز ارجاع‌شده در دسترس نیست. پیام هرگز مقدار راز را ندارد."""


class SecretRef:
    """ارجاع به راز؛ خود راز نیست و در لاگ و repr بی‌خطر است (D-18).

    عمداً dataclass نیست: pydantic-settings مقدار env فیلد dataclass را JSON می‌پندارد.
    """

    __slots__ = ("scheme", "target")

    scheme: SecretScheme
    target: str

    def __init__(self, scheme: SecretScheme, target: str) -> None:
        object.__setattr__(self, "scheme", scheme)
        object.__setattr__(self, "target", target)

    @override
    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("SecretRef is immutable")

    @override
    def __eq__(self, other: object) -> bool:
        return isinstance(other, SecretRef) and (self.scheme, self.target) == (other.scheme, other.target)

    @override
    def __hash__(self) -> int:
        return hash((self.scheme, self.target))

    @override
    def __repr__(self) -> str:
        return f"SecretRef({str(self)!r})"

    @classmethod
    def parse(cls, raw: str) -> SecretRef:
        value = raw.strip()
        scheme, sep, rest = value.partition("://")
        if not sep:
            raise ValueError(
                "secret reference must be openbao://, file://, dpapi:// or env:// (never a literal secret)"
            )
        if scheme == "openbao":
            if not _OPENBAO_RE.fullmatch(rest):
                raise ValueError("openbao reference must look like openbao://<mount>/<path>#<field>")
            return cls("openbao", rest)
        if scheme == "file":
            if not rest.startswith("/") or "\x00" in rest:
                raise ValueError("file reference must be an absolute path: file:///run/secrets/<name>")
            return cls("file", rest)
        if scheme == "dpapi":
            if not rest.startswith("machine/") or len(rest) <= len("machine/"):
                raise ValueError("dpapi reference must look like dpapi://machine/<name>")
            return cls("dpapi", rest)
        if scheme == "env":
            if not _ENV_VAR_RE.fullmatch(rest):
                raise ValueError("env reference must name an upper-case environment variable: env://<VAR>")
            return cls("env", rest)
        # خود scheme بازگو نمی‌شود: ممکن است بخشی از راز نوشته‌شده به‌جای ارجاع باشد
        raise ValueError("unsupported secret reference scheme (expected openbao, file, dpapi or env)")

    def resolve(self) -> str:
        """مقدار راز را برمی‌گرداند (فقط env و file؛ بقیه با KeyManager)."""
        if self.scheme == "env":
            value = os.environ.get(self.target)
            if value is None:
                raise SecretResolutionError(f"environment variable {self.target} referenced by {self} is not set")
            return value
        if self.scheme == "file":
            try:
                return Path(self.target).read_text(encoding="utf-8").rstrip("\r\n")
            except OSError as exc:
                raise SecretResolutionError(f"cannot read secret file referenced by {self}: {exc.strerror}") from None
        raise SecretResolutionError(f"{self.scheme}:// secrets are resolved by KeyManager")

    @override
    def __str__(self) -> str:
        return f"{self.scheme}://{self.target}"

    @classmethod
    def __get_pydantic_core_schema__(cls, source: Any, handler: GetCoreSchemaHandler) -> CoreSchema:
        from_str = core_schema.no_info_after_validator_function(cls.parse, core_schema.str_schema())
        return core_schema.json_or_python_schema(
            json_schema=from_str,
            python_schema=core_schema.union_schema([core_schema.is_instance_schema(cls), from_str]),
            serialization=core_schema.plain_serializer_function_ser_schema(str),
        )
