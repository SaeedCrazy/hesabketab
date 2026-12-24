"""محتوای یک بستهٔ `.hkrules` (قالب `hkrules/1`؛ ۰۷ §۵-۳) و دلیل‌های رد آن.

این فایل فقط سند از پیش راستی‌آزمایی‌شده را می‌خواند؛ امضا و امنیت بایگانی کار `kernel.security.hksb` است. فیلد ناشناخته
رد می‌شود، نه نادیده: شاید ناشر چیزی را اجباری کرده باشد که این نسخه نمی‌فهمد.
پایگاه داده همهٔ این قاعده‌ها را دوباره می‌سنجد.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from itertools import pairwise
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import Field, StrictBool, StrictInt, StringConstraints, ValidationError, model_validator

from hesabketab.contracts.dto import Dto, IsoDate
from hesabketab.kernel.security.signing import UntrustedDocumentError, strict_json
from hesabketab.rules.domain.evaluation import ParamDef
from hesabketab.rules.domain.values import binary_numbers, fields_problem, value_valid

__all__ = [
    "GoldenTestIn",
    "HkrulesContent",
    "HkrulesPayload",
    "PackageRefusal",
    "PackageRefusedError",
    "RuleValueIn",
    "check_content",
    "parse_content",
    "version_tuple",
]

FORMAT = "hkrules/1"
_VERSION_RE = re.compile(r"[0-9]{4}\.[0-9]{1,2}\.[0-9]{1,6}")
_MAX_REPORTED = 20


class PackageRefusal(StrEnum):
    """چرا نصب نشد؛ همین نام در `rules.package.not_accepted` و خروجی `hk rules` می‌آید."""

    MALFORMED = "malformed"
    TEST_PACKAGE = "test_package"
    ENGINE_TOO_OLD = "engine_too_old"
    ENGINE_NOT_MIGRATED = "engine_not_migrated"
    KEY_UNKNOWN = "key_unknown"
    KEY_NOT_OWNED = "key_not_owned"
    KEY_DEPRECATED = "key_deprecated"
    VALUE_INVALID = "value_invalid"
    OUTDATED = "outdated"
    CONFLICTING = "conflicting"
    GOLDEN_FAILED = "golden_failed"
    REFERENCE_ROWS = "reference_rows"
    ENDED = "ended"
    NOT_INSTALLED = "not_installed"
    REASON_REQUIRED = "reason_required"


class PackageRefusedError(ValueError):
    """بسته نصب یا فعال نشد. متن انگلیسی برای اپراتور است و محتوای بسته را بازگو می‌کند، نه دادهٔ مشتری."""

    def __init__(self, reason: PackageRefusal, message: str) -> None:
        super().__init__(message)
        self.reason = reason


type Code = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+){1,3}$", max_length=120)]
type Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
type Who = Annotated[str, StringConstraints(min_length=2, max_length=120)]


class RuleValueIn(Dto):
    key: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+){1,6}$", max_length=200)]
    qualifier: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.:-]{0,120}$")] = ""
    effective_from: IsoDate
    effective_to: IsoDate | None = None
    value: dict[str, Any]
    approved_on: IsoDate | None = None
    source_ref: Annotated[str, StringConstraints(min_length=2, max_length=500)]
    source_url: Annotated[str, StringConstraints(max_length=2000)] | None = None
    source_doc_sha256: Sha256 | None = None
    confidence: Literal["high", "medium", "low", "unverified"]
    verified_official: StrictBool = False
    note_fa: Annotated[str, StringConstraints(max_length=2000)] | None = None

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.effective_to is not None and self.effective_to <= self.effective_from:
            raise ValueError("effective_to must follow effective_from")
        if self.verified_official and self.confidence != "high":
            raise ValueError("a value checked against the official text has high confidence")
        return self


class GoldenTestIn(Dto):
    code: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")]
    calculator: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*\.[a-z0-9_.]+$", max_length=120)]
    as_of: IsoDate
    input: dict[str, Any]
    expected: dict[str, Any]
    signed_by: Who


class HkrulesContent(Dto):
    """بار بسته، همان‌گونه که ناشر امضا کرده است."""

    format: Literal["hkrules/1"]
    package_id: UUID
    code: Code
    version: Annotated[str, StringConstraints(pattern=r"^[0-9]{4}\.[0-9]{1,4}$")]
    seq: Annotated[StrictInt, Field(ge=1, le=2_147_483_647)]
    jurisdiction: Annotated[str, StringConstraints(pattern=r"^[A-Z]{2}(-[A-Z0-9]{1,10})?$")] = "IR"
    covers_from: IsoDate
    covers_to: IsoDate | None = None
    min_engine_version: Annotated[str, StringConstraints(pattern=rf"^{_VERSION_RE.pattern}$")]
    authored_by: Who
    approved_by: Annotated[tuple[Who, ...], Field(min_length=1, max_length=20)]
    review_due_on: IsoDate | None = None
    changelog_fa: Annotated[str, StringConstraints(min_length=1, max_length=20_000)]
    values: Annotated[tuple[RuleValueIn, ...], Field(min_length=1, max_length=200_000)]
    golden_tests: Annotated[tuple[GoldenTestIn, ...], Field(min_length=1, max_length=5_000)]
    reference_snapshots: Annotated[tuple[dict[str, Any], ...], Field(max_length=100)] = ()

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.covers_to is not None and self.covers_to <= self.covers_from:
            raise ValueError("covers_to must follow covers_from")
        if self.authored_by in self.approved_by:
            raise ValueError("the author cannot approve the package")
        codes = [test.code for test in self.golden_tests]
        if len(set(codes)) != len(codes):
            raise ValueError("golden test codes must be distinct")
        return self


@dataclass(frozen=True, slots=True)
class HkrulesPayload:
    """بستهٔ راستی‌آزمایی‌شده: محتوا، ردپای امضا، و اینکه ریشهٔ اعتمادش ریشهٔ توسعه است یا نه."""

    content: HkrulesContent
    payload_sha256: bytes
    hksb_sha256: bytes
    signer_kid: str
    published_at: datetime
    development: bool


def version_tuple(version: str) -> tuple[int, ...]:
    """نسخهٔ CalVer برای مقایسهٔ عددی، نه متنی: `2026.9.0` کهنه‌تر از `2026.11.0` است."""
    if _VERSION_RE.fullmatch(version) is None:
        raise ValueError(f"not an engine version: {version!r}")
    return tuple(int(part) for part in version.split("."))


def check_engine(needed: str, engine: str) -> None:
    if version_tuple(needed) > version_tuple(engine):
        raise PackageRefusedError(
            PackageRefusal.ENGINE_TOO_OLD,
            f"the package needs engine {needed}, this is {engine}; upgrade the software first",
        )


def parse_content(raw: bytes, engine: str) -> HkrulesContent:
    """بایت‌هایی که امضایشان سنجیده شده است. `min_engine_version` پیش از بقیه خوانده می‌شود: بسته‌ای که موتور تازه‌تر
    می‌خواهد شاید فیلد تازه هم داشته باشد و پیام درستش «اول ارتقا دهید» است، نه «خراب است»."""
    try:
        document = strict_json(raw)
    except UntrustedDocumentError as exc:
        raise PackageRefusedError(PackageRefusal.MALFORMED, "payload/rules.json is not valid JSON") from exc
    if not isinstance(document, dict):
        raise PackageRefusedError(PackageRefusal.MALFORMED, "payload/rules.json is not an object")
    if document.get("format") != FORMAT:
        raise PackageRefusedError(
            PackageRefusal.ENGINE_TOO_OLD, f"this engine reads {FORMAT}; upgrade the software first"
        )
    needed = document.get("min_engine_version")
    if isinstance(needed, str) and _VERSION_RE.fullmatch(needed) is not None:
        check_engine(needed, engine)
    if (where := next(binary_numbers(document), None)) is not None:
        raise PackageRefusedError(
            PackageRefusal.MALFORMED, f"{where} is a binary fraction; decimals are written as text"
        )
    try:
        return HkrulesContent.model_validate(document)
    except ValidationError as exc:
        problems = exc.errors(include_url=False, include_context=False, include_input=False)
        listed = "; ".join(f"/{'/'.join(map(str, p['loc']))}: {p['msg']}" for p in problems[:_MAX_REPORTED])
        raise PackageRefusedError(PackageRefusal.MALFORMED, listed) from None


def check_content(content: HkrulesContent, defs: Mapping[str, ParamDef], deprecated: Collection[str]) -> None:
    """قاعده‌هایی که کاتالوگ همین نصب را می‌خواهند. همهٔ ایرادها با هم گزارش می‌شوند تا ناشر یک‌جا درستشان کند."""
    if content.reference_snapshots:
        raise PackageRefusedError(
            PackageRefusal.REFERENCE_ROWS, "this engine does not install reference tables; upgrade the software first"
        )
    if unknown := sorted({v.key for v in content.values if v.key not in defs}):
        raise PackageRefusedError(
            PackageRefusal.KEY_UNKNOWN,
            f"this engine does not know {', '.join(unknown[:_MAX_REPORTED])}; upgrade the software first",
        )
    if foreign := sorted({v.key for v in content.values if defs[v.key].package_code != content.code}):
        raise PackageRefusedError(
            PackageRefusal.KEY_NOT_OWNED, f"{content.code} does not own {', '.join(foreign[:_MAX_REPORTED])}"
        )
    if old := sorted({v.key for v in content.values} & set(deprecated)):
        raise PackageRefusedError(PackageRefusal.KEY_DEPRECATED, f"deprecated: {', '.join(old[:_MAX_REPORTED])}")
    problems = [*_value_problems(content, defs), *_overlaps(content)]
    if problems:
        raise PackageRefusedError(PackageRefusal.VALUE_INVALID, "; ".join(problems[:_MAX_REPORTED]))


def _value_problems(content: HkrulesContent, defs: Mapping[str, ParamDef]) -> Iterator[str]:
    for v in content.values:
        definition, where = defs[v.key], f"{v.key}[{v.qualifier}] from {v.effective_from}"
        if not value_valid(definition.value_type, definition.enum_values, v.value):
            yield f"{where} is not a {definition.value_type}"
        elif (missing := fields_problem(definition.value_fields, v.value)) is not None:
            yield f"{where} needs the field {missing}"
        if (definition.qualifier_kind == "none") != (v.qualifier == ""):
            yield f"{where} uses its qualifier wrongly ({definition.qualifier_kind})"


def _overlaps(content: HkrulesContent) -> Iterator[str]:
    ranges: defaultdict[tuple[str, str], list[tuple[date, date]]] = defaultdict(list)
    for v in content.values:
        ranges[v.key, v.qualifier].append((v.effective_from, v.effective_to or date.max))
    for (key, qualifier), spans in ranges.items():
        spans.sort()
        for (_, end), (start, _) in pairwise(spans):
            if start < end:
                yield f"{key}[{qualifier}] has two values on {start}"
