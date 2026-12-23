"""برنامهٔ فاز ۱ §۱.۵: هر پیام `HK_*` که SQL پایه، هسته، دفتر کل و قواعد می‌سازد کد کاتالوگ دارد."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

import hesabketab
from hesabketab.kernel.db.sqlfiles import read_files
from hesabketab.kernel.http.db_errors import resolve_message
from hesabketab.kernel.http.error_catalog import load_defs
from hesabketab.kernel.http.error_codes import ErrorCode
from hesabketab.kernel.modules import Plane

PACKAGE = Path(hesabketab.__file__).parent
_LITERAL = re.compile(r"'(HK_[A-Z0-9_]*[A-Z0-9])(?=[':\s])")
_COMMENT = re.compile(r"--[^\n]*")
# برچسب COMMENT ON، نه پیام خطا
LABELS = {"HK_DAG_EXCEPTION", "HK_DEFINER_REVIEWED"}
FILES = {"00_foundation": "", "10_core": "", "20_ledger": "", "50_compliance": "HK_RULES"}


def messages() -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for item in read_files(Plane.DATA):
        prefix = FILES.get(item.name)
        if prefix is not None:
            names = set(_LITERAL.findall(_COMMENT.sub("", item.text)))
            found[item.name] = {n for n in names if n.startswith(prefix)} - LABELS
    return found


@pytest.mark.inv("INV-API-14")
def test_every_database_message_has_a_catalogue_code() -> None:
    found = messages()
    assert set(found) == set(FILES)
    assert {name: len(names) > 5 for name, names in found.items()} == dict.fromkeys(FILES, True)
    unmapped = {n for names in found.values() for n in names if resolve_message(n) is None}
    assert unmapped == set(), "add them to kernel/errors.yaml or <module>/api/errors/<area>.yaml (db.message_prefix)"


@pytest.mark.inv("INV-API-14")
@pytest.mark.parametrize(
    ("message", "status", "code"),
    [
        ("HK_CORE_IMMUTABLE_FIELD", 409, ErrorCode.RECORD_IMMUTABLE),
        ("HK_NUM_BAD_TEMPLATE", 500, ErrorCode.INTERNAL_INVARIANT),
        ("HK_NUM_VOID_REASON", 409, ErrorCode.NUMBERING_VOID_REASON_REQUIRED),
        ("HK_NUM_SERIES_NOT_FOUND", 409, ErrorCode.NUMBERING_SERIES_NOT_FOUND),
        ("HK_IDEMPOTENCY_INCOMPLETE", 500, ErrorCode.INTERNAL_INVARIANT),
        ("HK_IDEMPOTENCY_SECRET", 500, ErrorCode.INTERNAL_INVARIANT),
        ("HK_NTF_SECRET_PARAM", 500, ErrorCode.INTERNAL_INVARIANT),
        ("HK_NTF_SECURITY_HELD", 500, ErrorCode.INTERNAL_INVARIANT),
        ("HK_APPROVAL_NOT_FOUND", 409, ErrorCode.APPROVAL_NOT_FOUND),
        ("HK_APPROVAL_REQUIRED", 409, ErrorCode.APPROVAL_REQUIRED),
        ("HK_CORE_LAST_OWNER", 409, ErrorCode.MEMBER_LAST_OWNER),
        ("HK_CORE_INVALID_TRANSITION", 409, ErrorCode.STATE_INVALID_TRANSITION),
        ("HK_CORE_ENTITLEMENT_LIMIT", 402, ErrorCode.ENTITLEMENT_LIMIT_REACHED),
        ("HK_SOD_VIOLATION", 403, ErrorCode.SOD_VIOLATION),
        ("HK_EXPORT_BLOCKED", 409, ErrorCode.EXPORT_BLOCKED),
        ("HK_TENANT_READ_ONLY", 423, ErrorCode.TENANT_READ_ONLY),
    ],
)
def test_the_mapping_is_the_documented_one(message: str, status: int, code: ErrorCode) -> None:
    """۰۲ §۶: کد و وضعیتی که سند نوشته است؛ کدهای «باگ برنامه» همه `core.internal.invariant` هستند."""
    found = resolve_message(message)
    assert found == code
    assert next(d for d in load_defs(PACKAGE) if d.code == code.value).status == status


@pytest.mark.inv("INV-API-14")
def test_numbering_and_approval_messages_are_conflicts() -> None:
    """۰۲ §۶: `HK_NUM_*` و `HK_APPROVAL_*` ← ۴۰۹، مگر آنچه باگ برنامه است (۵۰۰)."""
    status = {d.code: d.status for d in load_defs(PACKAGE)}
    names = {n for group in messages().values() for n in group if n.startswith(("HK_NUM_", "HK_APPROVAL_"))}
    assert len(names) > 20
    codes = {name: resolve_message(name) for name in names}
    wrong = {n: c for n, c in codes.items() if c is None or status[c.value] not in (409, 500)}
    assert wrong == {}
    bugs = {n for n, c in codes.items() if c == ErrorCode.INTERNAL_INVARIANT}
    assert bugs == {"HK_NUM_BAD_PERIOD", "HK_NUM_BAD_TEMPLATE", "HK_NUM_COUNTER"} & names
