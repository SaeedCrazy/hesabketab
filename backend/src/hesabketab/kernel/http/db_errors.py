"""نگاشت خطای پایگاه داده به کد کاتالوگ (۰۱ §۵-۵؛ منبع یکتای نگاشت SQLSTATE در کل محصول، R-ERR).

ترتیب: پیام دقیق `HK_*`، طولانی‌ترین الگوی `HK_X_*`، قید ثبت‌شده، جدول SQLSTATE و سرانجام `core.internal.unexpected`.
متن پیام پایگاه داده و مقدار ستون‌ها هرگز به کلاینت نمی‌رسد؛ فقط نام قید، نام جدول ثبت‌نهایی و وضعیت مستأجر در params
می‌آید. پیام `HK_*` ناشناخته یک باگ است: ۵۰۰ و لاگ خطا، نه ۴۰۰ گمراه‌کننده.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

import psycopg
import structlog
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from hesabketab.kernel.http.errors import CATALOG, ErrorCode, FieldError, ProblemError

__all__ = ["RETRYABLE_SQLSTATES", "database_error", "map_db_error", "resolve_message"]

RETRYABLE_SQLSTATES = frozenset({"40001", "40P01"})
_BUSY_SQLSTATES = frozenset({"53300", "53400"})
_LOCK_NOT_AVAILABLE = "55P03"
_DOWN_SQLSTATES = frozenset({"57P01", "57P02", "57P03"})
_LOCK_RETRY_AFTER_S = "2"
_VALUE_CLASS = "22"  # data exception: مقدار با نوع ستون نمی‌خواند
_ASSISTANT_GUARD = "HK_CORE_ACTOR_VIA"
_HK_RE = re.compile(r"HK_[A-Z0-9_]*[A-Z0-9]")
_TABLE_RE = re.compile(r"\b([a-z_]+\.[a-z_0-9]+)\b")
_TENANT_STATUS_RE = re.compile(r"\btenant is ([a-z_]+)\b")
log = structlog.get_logger("hesabketab.db")

_EXACT: dict[str, ErrorCode] = {}
_WILDCARD: list[tuple[str, ErrorCode]] = []
_CONSTRAINT: dict[str, ErrorCode] = {}
_SQLSTATE: dict[str, ErrorCode] = {}
for _code, _definition in CATALOG.items():
    for _prefix in _definition.db_prefixes:
        if _prefix.endswith("*"):
            _WILDCARD.append((_prefix[:-1], _code))
        else:
            _EXACT[_prefix] = _code
    _CONSTRAINT.update(dict.fromkeys(_definition.db_constraints, _code))
    _SQLSTATE.update(dict.fromkeys(_definition.db_sqlstates, _code))
_WILDCARD.sort(key=lambda item: len(item[0]), reverse=True)


def resolve_message(name: str) -> ErrorCode | None:
    """کد کاتالوگ برای نام پیام `HK_*`؛ None یعنی هیچ کاتالوگی آن را نمی‌شناسد."""
    exact = _EXACT.get(name)
    if exact is not None:
        return exact
    return next((code for prefix, code in _WILDCARD if name.startswith(prefix)), None)


def database_error(exc: BaseException) -> psycopg.Error | None:
    """خطای psycopg درون استثنای SQLAlchemy (یا خودش)."""
    source = exc.orig if isinstance(exc, DBAPIError) else exc
    return source if isinstance(source, psycopg.Error) else None


def _invariant_code(name: str) -> ErrorCode:
    module = name.removeprefix("HK_").split("_", 1)[0].lower()
    value = f"{module}.internal.invariant"
    return ErrorCode(value) if value in {c.value for c in CATALOG} else ErrorCode.INTERNAL_INVARIANT


def _params(code: ErrorCode, message: str, constraint: str | None) -> dict[str, Any]:
    declared = CATALOG[code].params
    params: dict[str, Any] = {}
    if "constraint" in declared and constraint:
        params["constraint"] = constraint
    if "table" in declared and (table := _TABLE_RE.search(message)):
        params["table"] = table[1]
    if "status" in declared and (status := _TENANT_STATUS_RE.search(message)):
        params["status"] = status[1]
    return params


def _problem(code: ErrorCode, params: Mapping[str, Any], headers: Mapping[str, str]) -> ProblemError:
    pointer = CATALOG[code].db_pointer
    if pointer is None:
        return ProblemError(code, params=params, headers=headers)
    return ProblemError(ErrorCode.VALIDATION_FAILED, errors=[FieldError(pointer=pointer, code=code)], headers=headers)


def _resolve(name: str | None, sqlstate: str, constraint: str | None) -> ErrorCode | None:
    if name is not None:
        code = resolve_message(name)
        if code is None:
            code = _invariant_code(name)
            log.error("db_message_unmapped", message_name=name, sqlstate=sqlstate, code=code.value)
        return code
    if constraint is not None and constraint in _CONSTRAINT:
        return _CONSTRAINT[constraint]
    code = _SQLSTATE.get(sqlstate)
    if code is ErrorCode.VALIDATION_FAILED and sqlstate.startswith(_VALUE_CLASS):
        # DTO باید این مقدار را پیش‌تر و با نشانی فیلد رد می‌کرد؛ لاگ جای خالی را نشان می‌دهد
        log.warning("db_value_refused", sqlstate=sqlstate)
    if code is ErrorCode.CONFLICT_DUPLICATE:
        log.warning("db_constraint_unmapped", constraint=constraint, sqlstate=sqlstate)
    return code


def _is_unencodable_text(exc: BaseException) -> bool:
    """جانشین تنها (U+D800 تا U+DFFF) در متنی که درایور به UTF-8 می‌فرستد؛ هر UnicodeEncodeError دیگر باگ است."""
    return isinstance(exc, UnicodeEncodeError) and "\ud800" <= exc.object[exc.start] <= "\udfff"


def map_db_error(exc: BaseException) -> ProblemError:  # noqa: PLR0911 — یک شاخه برای هر دستهٔ خطا
    """هر استثنای لایهٔ داده به `ProblemError`؛ استثنایی که خطای پایگاه داده نیست `core.internal.unexpected` می‌شود."""
    if isinstance(exc, ProblemError):
        return exc
    if isinstance(exc, PoolTimeoutError):
        return ProblemError(ErrorCode.DB_BUSY, headers={"Retry-After": _LOCK_RETRY_AFTER_S})
    error = database_error(exc)
    unsent = isinstance(error, psycopg.DataError) and not error.sqlstate  # درایور خودش مقدار را نفرستاد (U+0000)
    if unsent or _is_unencodable_text(exc):
        log.warning("db_value_refused", sqlstate=None)
        return ProblemError(ErrorCode.VALIDATION_FAILED)
    if error is None:
        return ProblemError(ErrorCode.INTERNAL_UNEXPECTED)
    sqlstate = error.sqlstate or ""
    if sqlstate in _BUSY_SQLSTATES:
        return ProblemError(ErrorCode.DB_BUSY, headers={"Retry-After": _LOCK_RETRY_AFTER_S})
    if sqlstate in _DOWN_SQLSTATES or sqlstate.startswith("08") or (
        not sqlstate and isinstance(error, psycopg.OperationalError)
    ):  # fmt: skip
        return ProblemError(ErrorCode.DB_UNAVAILABLE)
    message = error.diag.message_primary or ""
    constraint = error.diag.constraint_name
    match = _HK_RE.match(message)
    code = _resolve(match[0] if match else None, sqlstate, constraint)
    if code is None:
        log.error("db_error_unmapped", sqlstate=sqlstate, constraint=constraint)
        return ProblemError(ErrorCode.INTERNAL_UNEXPECTED)
    if code is ErrorCode.INTERNAL_TENANT_ISOLATION:
        # Sev-1: در کد درست هرگز رخ نمی‌دهد؛ هشدار روی همین نام رویداد بسته می‌شود
        log.critical("tenant_isolation_violation", sqlstate=sqlstate, message_name=match[0] if match else None)
    if match is not None and match[0] == _ASSISTANT_GUARD:
        # لایهٔ ۱ (رجیستری ابزار دستیار) باید پیش‌تر رد می‌کرد؛ رسیدن به پایگاه داده Sev-2 است (R-AI)
        log.error("assistant_guard_layer2_hit", code=code.value)
    headers = {"Retry-After": _LOCK_RETRY_AFTER_S} if sqlstate == _LOCK_NOT_AVAILABLE else {}
    return _problem(code, _params(code, message, constraint), headers)
