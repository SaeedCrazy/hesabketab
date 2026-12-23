"""خواندن و سنجش کاتالوگ خطا (R-ERR؛ ۰۱ §۵-۲۲-۲).

کاتالوگ در `kernel/errors.yaml` (`module: core`) و فایل‌های `<module>/api/errors/<area>.yaml` است. این ماژول به
`ErrorCode` تولیدشده وابسته نیست، چون همان را `hk codegen errors` از خروجی این تابع‌ها می‌سازد. قواعد `lint` هم در `hk
lint errors` و هم هنگام بار شدن فرایند اجرا می‌شوند، پس نگاشت یک پیام پایگاه داده هرگز به ترتیب بار شدن فایل‌ها بستگی
ندارد.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, get_args

import yaml

__all__ = [
    "CODE_RE",
    "FOUNDATION_PREFIXES",
    "PARAM_TYPES",
    "PLACEHOLDER_RE",
    "Category",
    "ErrorCatalogError",
    "ErrorDef",
    "catalog_files",
    "lint",
    "load_defs",
    "member_name",
    "parse_file",
    "released_violations",
]

CODE_RE = re.compile(r"^[a-z]+(\.[a-z0-9_]+){2,3}$")
_PREFIX_RE = re.compile(r"^HK_[A-Z0-9_]*[A-Z0-9*]$")
_POINTER_RE = re.compile(r"^(/[a-z0-9_]+)*$")
_SQLSTATE_RE = re.compile(r"^[0-9A-Z]{5}$")
_SINCE_RE = re.compile(r"^20\d\d\.\d{1,2}\.\d+$")
_PERSIAN_RE = re.compile("[\u0600-\u06ff]")
_LATIN_WORD_RE = re.compile(r"[A-Za-z_-]*[a-z][A-Za-z_-]*")  # نام فیلد، سرآیند یا کد؛ سرواژه‌ای مثل PDF نه
PLACEHOLDER_RE = re.compile(r"\{([a-z_]+)\}")
CORE = "core"
INTERNAL_STATUS = 500
FIELD_STATUS = 422
KERNEL_FILE = "kernel/errors.yaml"

Category = Literal[
    "validation", "conflict", "not_found", "auth", "forbidden", "rule", "integration", "rate_limit", "unavailable",
    "internal",
]  # fmt: skip
CATEGORIES: frozenset[str] = frozenset(get_args(Category))
PARAM_TYPES: frozenset[str] = frozenset(
    {"string", "integer", "boolean", "amount", "date", "datetime", "uuid", "list", "object"}
)
# پیام‌های 00_foundation.sql: فقط کاتالوگ kernel آن‌ها را نگاشت می‌کند (بند ۶)
FOUNDATION_PREFIXES: tuple[str, ...] = ("HK_IMMUTABLE", "HK_TENANT_", "HK_DEFINER_")
_ROW_KEYS = frozenset(
    {"code", "status", "category", "retryable", "title", "detail", "params", "since", "db", "alias_of"}
)
_REQUIRED = frozenset({"code", "status", "category", "retryable", "title", "detail", "since"})
_ALIAS_KEYS = frozenset({"code", "alias_of", "since"})
_DB_KEYS = frozenset({"message_prefix", "constraint", "sqlstate", "pointer"})


class ErrorCatalogError(ValueError):
    """کاتالوگ خطا ناقص یا ناسازگار است؛ فرایند بالا نمی‌آید."""


@dataclass(frozen=True, slots=True)
class ErrorDef:
    code: str
    status: int
    category: Category
    retryable: bool
    title_fa: str
    title_en: str
    detail_fa: str
    detail_en: str
    since: str
    params: Mapping[str, str] = field(default_factory=dict)
    db_prefixes: tuple[str, ...] = ()
    db_constraints: tuple[str, ...] = ()
    db_sqlstates: tuple[str, ...] = ()
    # اگر باشد، خطای پایگاه داده `core.validation.failed` با `errors[{pointer, code}]` می‌شود، نه خود این کد (۰۲ §۶)
    db_pointer: str | None = None
    alias_of: str | None = None
    module: str = CORE
    source: str = KERNEL_FILE

    def title(self, lang: str) -> str:
        return self.title_en if lang == "en" else self.title_fa

    def detail(self, lang: str) -> str:
        return self.detail_en if lang == "en" else self.detail_fa


def member_name(code: str) -> str:
    """نام عضو `ErrorCode`: کد با حروف بزرگ و `_`؛ پیشوند `core.` کنار می‌رود."""
    return code.removeprefix(f"{CORE}.").replace(".", "_").upper()


def catalog_files(package_root: Path) -> list[Path]:
    """`kernel/errors.yaml` و سپس فایل‌های ماژول‌ها به ترتیب نام."""
    return [package_root / KERNEL_FILE, *sorted(package_root.glob("*/api/errors/*.yaml"))]


def _strings(value: object, where: str) -> tuple[str, ...]:
    items = value if isinstance(value, list) else [value]
    if not items or not all(isinstance(i, str) for i in items):
        raise ErrorCatalogError(f"{where}: expected a string or a list of strings")
    return tuple(items)


def _texts(row: Mapping[str, Any], key: str, where: str) -> tuple[str, str]:
    value = row[key]
    if not isinstance(value, dict) or set(value) != {"fa", "en"} or not all(isinstance(v, str) for v in value.values()):
        raise ErrorCatalogError(f"{where}: {key} needs exactly fa and en texts")
    return value["fa"], value["en"]


def _parse_row(row: object, module: str, source: str) -> ErrorDef:
    if not isinstance(row, dict) or not isinstance(row.get("code"), str):
        raise ErrorCatalogError(f"{source}: every entry needs a string code")
    where = f"{source}: {row['code']}"
    unknown = set(row) - _ROW_KEYS
    if unknown:
        raise ErrorCatalogError(f"{where}: unknown keys {sorted(unknown)}")
    if "alias_of" in row:
        if set(row) != _ALIAS_KEYS:
            raise ErrorCatalogError(f"{where}: an alias has exactly code, alias_of and since")
        return ErrorDef(
            code=row["code"], status=0, category="internal", retryable=False, title_fa="", title_en="", detail_fa="",
            detail_en="", since=str(row["since"]), alias_of=str(row["alias_of"]), module=module, source=source,
        )  # fmt: skip
    missing = _REQUIRED - set(row)
    if missing:
        raise ErrorCatalogError(f"{where}: missing keys {sorted(missing)}")
    if type(row["status"]) is not int or type(row["retryable"]) is not bool:
        raise ErrorCatalogError(f"{where}: status is an integer and retryable a boolean")
    db = row.get("db", {})
    pointer = db.get("pointer") if isinstance(db, dict) else None
    params = row.get("params", {})
    if not isinstance(db, dict) or set(db) - _DB_KEYS:
        raise ErrorCatalogError(f"{where}: db accepts only {sorted(_DB_KEYS)}")
    if not isinstance(params, dict):
        raise ErrorCatalogError(f"{where}: params is a mapping of name to type")
    if pointer is not None and not (isinstance(pointer, str) and _POINTER_RE.fullmatch(pointer)):
        raise ErrorCatalogError(f"{where}: db.pointer is a JSON Pointer")
    title_fa, title_en = _texts(row, "title", where)
    detail_fa, detail_en = _texts(row, "detail", where)
    return ErrorDef(
        code=row["code"], status=row["status"], category=row["category"], retryable=row["retryable"],
        title_fa=title_fa, title_en=title_en, detail_fa=detail_fa, detail_en=detail_en, since=str(row["since"]),
        params=MappingProxyType({str(k): str(v) for k, v in params.items()}),
        db_prefixes=_strings(db["message_prefix"], where) if "message_prefix" in db else (),
        db_constraints=_strings(db["constraint"], where) if "constraint" in db else (),
        db_sqlstates=_strings(db["sqlstate"], where) if "sqlstate" in db else (),
        db_pointer=pointer, module=module, source=source,
    )  # fmt: skip


def parse_file(text: str, source: str) -> list[ErrorDef]:
    try:
        document = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ErrorCatalogError(f"{source}: {exc}") from exc
    if not isinstance(document, dict) or set(document) != {"module", "errors"} or not document["errors"]:
        raise ErrorCatalogError(f"{source}: the file has exactly `module` and a non-empty `errors`")
    return [_parse_row(row, str(document["module"]), source) for row in document["errors"]]


def load_defs(package_root: Path) -> list[ErrorDef]:
    out: list[ErrorDef] = []
    for path in catalog_files(package_root):
        out.extend(parse_file(path.read_text(encoding="utf-8"), path.relative_to(package_root).as_posix()))
    return out


def _file_module(source: str) -> str:
    """ماژولی که فایل در آن است؛ کاتالوگ kernel فضای نام `core` دارد."""
    return CORE if source == KERNEL_FILE else source.split("/", 1)[0]


def _lint_code(d: ErrorDef) -> Iterable[str]:
    for value in (d.code, d.alias_of):
        if value is not None and not CODE_RE.fullmatch(value):
            yield f"[1] {value!r} does not match {CODE_RE.pattern}"
    if d.module != _file_module(d.source):
        yield f"[2] {d.source} declares module {d.module!r} but belongs to {_file_module(d.source)!r}"
    if d.code.split(".", 1)[0] != d.module:
        yield f"[2] {d.code} is not in the namespace of {d.module}"
    if not _SINCE_RE.fullmatch(d.since):
        yield f"[1] {d.code}: since {d.since!r} is not a CalVer release"


def _lint_status(d: ErrorDef) -> Iterable[str]:
    if d.category not in CATEGORIES:
        yield f"[3] {d.code}: unknown category {d.category!r}"
    second = d.code.split(".")[1] if d.code.count(".") else ""
    if len({second == "internal", d.status == INTERNAL_STATUS, d.category == "internal"}) != 1 or (
        d.status == INTERNAL_STATUS and d.retryable
    ):
        yield f"[3] {d.code}: `internal`, status 500, category internal and retryable false go together"
    if not 400 <= d.status <= 503:  # noqa: PLR2004 — بازهٔ وضعیت‌های خطای HTTP که صادر می‌کنیم
        yield f"[3] {d.code}: status {d.status} is not an error status"


def _lint_texts(d: ErrorDef) -> Iterable[str]:
    for lang, title, detail in (("fa", d.title_fa, d.detail_fa), ("en", d.title_en, d.detail_en)):
        if not title.strip() or not detail.strip() or title != title.strip() or detail != detail.strip():
            yield f"[text] {d.code}: {lang} texts must be non-empty and trimmed"
        if any((lang == "fa") != bool(_PERSIAN_RE.search(text)) for text in (title, detail)):
            yield f"[text] {d.code}: {lang} text is not in its language"
        if lang == "fa" and (words := _LATIN_WORD_RE.findall(PLACEHOLDER_RE.sub("", f"{title} {detail}"))):
            yield f"[text] {d.code}: fa text uses technical names {words}; the reader is not a developer"
        names = set(PLACEHOLDER_RE.findall(title + detail))
        if names - set(d.params):
            yield f"[text] {d.code}: undeclared placeholders {sorted(names - set(d.params))}"
        if names and (d.db_prefixes or d.db_constraints or d.db_sqlstates):
            yield f"[text] {d.code}: a text for a database error cannot use placeholders (their values are not known)"
    for name, kind in d.params.items():
        if kind not in PARAM_TYPES:
            yield f"[params] {d.code}: unknown type {kind!r} for {name}"


def _lint_db(d: ErrorDef) -> Iterable[str]:
    for prefix in d.db_prefixes:
        if not _PREFIX_RE.fullmatch(prefix) or "*" in prefix[:-1]:
            yield f"[5] {d.code}: bad message prefix {prefix!r}"
        foundation = prefix.startswith(FOUNDATION_PREFIXES)
        if foundation and d.source != KERNEL_FILE:
            yield f"[6] {d.code}: {prefix} is a foundation message; only {KERNEL_FILE} maps it"
    if d.db_sqlstates and d.source != KERNEL_FILE:
        yield f"[6] {d.code}: only {KERNEL_FILE} maps a SQLSTATE"
    if d.db_pointer is not None and (d.status != FIELD_STATUS or d.category != "validation"):
        yield f"[3] {d.code}: a field error (db.pointer) has status 422 and category validation"
    for state in d.db_sqlstates:
        if not _SQLSTATE_RE.fullmatch(state):
            yield f"[5] {d.code}: bad SQLSTATE {state!r}"


def _lint_unique(defs: Sequence[ErrorDef]) -> Iterable[str]:
    seen: dict[str, dict[str, list[ErrorDef]]] = {k: defaultdict(list) for k in ("code", "member", "db")}
    for d in defs:
        seen["code"][d.code].append(d)
        if d.alias_of is None:
            seen["member"][member_name(d.code)].append(d)
        for key in (*d.db_prefixes, *d.db_constraints, *d.db_sqlstates):
            seen["db"][key].append(d)
    for what, table in seen.items():
        for key, owners in table.items():
            if len(owners) > 1:
                where = ", ".join(f"{o.source}:{o.code}" for o in owners)
                yield f"[5] {what} {key!r} is defined {len(owners)} times ({where})"
    codes = {d.code for d in defs}
    for code in sorted(codes):
        parent = code.rsplit(".", 1)[0]
        if parent in codes:
            yield f"[1] {code}: {parent} is a code itself, so the message tree would be ambiguous"


def lint(defs: Sequence[ErrorDef]) -> list[str]:
    """همهٔ نقض‌های R-ERR (شمارهٔ بند در کروشه)؛ فهرست تهی یعنی کاتالوگ درست است."""
    problems: list[str] = []
    real = {d.code for d in defs if d.alias_of is None}
    for d in defs:
        problems.extend(_lint_code(d))
        if d.alias_of is not None:
            if d.alias_of not in real:
                problems.append(f"[4] {d.code}: alias_of {d.alias_of} is not a defined, non-alias code")
            continue
        for check in (_lint_status, _lint_texts, _lint_db):
            problems.extend(check(d))
    problems.extend(_lint_unique(defs))
    return problems


def released_violations(defs: Sequence[ErrorDef], released: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """کاتالوگ فقط‌افزودنی است (INV-API-05): کد منتشرشده نه حذف می‌شود و نه وضعیت، دسته یا تکرارپذیری‌اش عوض می‌شود.

    کد منتشرشده می‌تواند `alias_of` شود، چون کلاینت قدیمی دیگر آن را نمی‌بیند ولی معنایش در کاتالوگ می‌ماند.
    """
    current = {d.code: d for d in defs}
    problems: list[str] = []
    for code, old in released.items():
        d = current.get(code)
        if d is None:
            problems.append(f"[append-only] released code {code} was removed; keep it or make it an alias")
        elif d.alias_of is None:
            now = {"status": d.status, "category": d.category, "retryable": d.retryable}
            changed = {k: (old[k], now[k]) for k in now if old[k] != now[k]}
            if changed:
                problems.append(f"[append-only] released code {code} was redefined: {changed}")
    return problems
