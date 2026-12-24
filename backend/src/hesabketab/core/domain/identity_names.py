"""نام نمایشی کاربر، دستگاه و کلید: همان متنی که CHECKهای `core.fa_normalize_text` می‌پذیرند."""

from __future__ import annotations

from typing import Annotated

from pydantic import AfterValidator, Field

from hesabketab.kernel.text import fa_normalize_text

__all__ = ["DisplayName", "ShortName"]


def _named(max_length: int) -> AfterValidator:
    """طول پس از نرمال‌سازی هم سنجیده می‌شود: یک نویسهٔ پیوندی می‌تواند چند حرف شود."""

    def check(value: str) -> str:
        name = fa_normalize_text(value).strip()
        if not 1 <= len(name) <= max_length:
            raise ValueError(f"a name has 1 to {max_length} visible characters")
        return name

    return AfterValidator(check)


DisplayName = Annotated[str, Field(min_length=1, max_length=200), _named(200)]
ShortName = Annotated[str, Field(min_length=1, max_length=100), _named(100)]
