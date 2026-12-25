"""مانع یک کار پایان دوره: قطعی‌کردن، بستن سال یا بستن دوره، با متن آمادهٔ نمایش و پیوند به جای رفع آن."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any, Self

from pydantic import Field, JsonValue, StrictBool

from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.ledger.api.calendar import CloseBlocker
from hesabketab.ledger.domain.closing_texts import OBSTACLES, OTHER_MODULE, LocalText, Severity

__all__ = ["ClosingObstacle", "LocalText"]

OWN = "ledger"


class ClosingObstacle(CloseBlocker):
    """One thing that stands in the way, or that the user should know first."""

    severity: Severity = Field(default="blocker", description="A `warning` does not stop the action.")
    can_override: StrictBool = Field(
        default=False, description="True when the user may go on with `override_blockers` and a reason."
    )
    title: LocalText
    hint: LocalText
    params: dict[str, JsonValue] = Field(default_factory=dict, description="Amounts, dates and codes behind the text.")

    @classmethod
    def own(
        cls,
        code: str,
        count: int = 1,
        *,
        ref: str | None = None,
        link: str | None = None,
        severity: Severity = "blocker",
        can_override: bool = False,
        **params: Any,
    ) -> Self:
        """مانعی که خود دفتر کل پیدا کرده است؛ متنش در `domain/closing_texts.py` است."""
        name = f"{OWN}.{code}"
        text = OBSTACLES[name]
        return cls(
            module=OWN,
            code=name,
            count=count,
            ref=None if ref is None else ref[:200],
            link=link,
            severity=severity,
            can_override=can_override,
            title=text.title,
            hint=text.hint,
            params=params,
        )

    @classmethod
    def of(cls, blocker: CloseBlocker, *, can_override: bool) -> Self:
        """مانع ماژول دیگر؛ اگر خودش متن داشته باشد همان می‌آید."""
        if isinstance(blocker, cls):
            return blocker.model_copy(update={"can_override": can_override})
        return cls(
            **blocker.model_dump(), can_override=can_override, title=OTHER_MODULE.title, hint=OTHER_MODULE.hint
        )


def stopping(found: Iterable[ClosingObstacle]) -> list[ClosingObstacle]:
    """موانعی که واقعاً جلو کار را می‌گیرند."""
    return [item for item in found if item.severity == "blocker"]


def refuse(code: ErrorCode, found: Sequence[ClosingObstacle]) -> ProblemError:
    """۴۰۹ با فهرست موانع؛ صفحه همان فهرست را با پیوندهایش نشان می‌دهد."""
    return ProblemError(code, params={"blockers": [item.model_dump(mode="json") for item in found]})
