"""کاتالوگ مجوز، قالب‌های نقش و پیش‌فرض مالک برای نقش‌های عادی (INV-AUTHZ-01؛ برنامهٔ فاز ۱ §۴.۳)."""

from __future__ import annotations

import re

import psycopg
import pytest
from tests.support.database import Database
from tests.support.runtime import rows

from hesabketab.registry import specs_by_name

pytestmark = pytest.mark.db
CODE = re.compile(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*){2,3}")
ORDINARY = {
    "accountant", "cashier", "sales_clerk", "purchaser", "warehouse_keeper", "payroll_officer", "member"
}  # fmt: skip


def granted(db: Database, template: str) -> set[str]:
    sql = "SELECT permission_code FROM core.role_template_permission WHERE template_code = %s"
    return {row["permission_code"] for row in rows(db, sql, template)}


@pytest.mark.inv("INV-AUTHZ-01")
def test_inv_authz_01_every_code_has_one_grammar_and_the_name_of_its_module(db: Database) -> None:
    catalog = {row["code"]: row for row in rows(db, "SELECT * FROM core.permission")}
    assert len(catalog) > 200
    for code, row in catalog.items():
        assert CODE.fullmatch(code), code
        assert code.split(".")[0] == row["module"]
        assert row["description_key"] == f"perm.{code}"
        assert row["risk"] in {"normal", "sensitive", "critical"}
    declared = {p.code for spec in specs_by_name().values() for p in spec.permissions}
    assert declared
    assert declared <= catalog.keys()
    # هر جایی که مجوزی نام برده شده: نقش، نقش آماده و محافظ فیلد
    named = rows(
        db,
        "SELECT permission_code AS code FROM core.role_permission"
        " UNION SELECT permission_code FROM core.role_template_permission"
        " UNION SELECT read_permission FROM core.field_guard"
        " UNION SELECT write_permission FROM core.field_guard WHERE write_permission IS NOT NULL",
    )
    assert {row["code"] for row in named} <= catalog.keys()


@pytest.mark.inv("INV-AUTHZ-01")
def test_an_unknown_or_malformed_code_does_not_enter_the_database(db: Database) -> None:
    insert = "INSERT INTO core.permission (code, module, description_key, introduced_in) VALUES (%s, %s, 'k', '1.0')"
    for code, module in (("core.member", "core"), ("Core.member.read", "core"), ("ledger.x.read", "core")):
        with db.admin() as conn, pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(insert, (code, module))
    with db.admin() as conn, pytest.raises(psycopg.errors.ForeignKeyViolation):
        conn.execute(
            "INSERT INTO core.role_template_permission (template_code, permission_code)"
            " VALUES ('member', 'core.no.such')"
        )


def test_the_default_accountant_posts_and_reads_but_does_not_close_the_year(db: Database) -> None:
    """پیش‌فرض برنامه برای پرسش بی‌پاسخ مالک: ثبت سند و گزارش آری؛ بستن سال، قطعی‌کردن و دست بردن در کدینگ نه."""
    accountant = granted(db, "accountant")
    assert accountant >= {
        "ledger.journal.create", "ledger.journal.read", "ledger.journal.post", "ledger.report.read",
        "ledger.report.export", "core.attachment.upload", "core.job.read",
    }  # fmt: skip
    kept_back = {
        "ledger.year.close", "ledger.year.reopen", "ledger.year.lock", "ledger.journal.finalize", "ledger.coa.setup",
        "ledger.account.manage", "ledger.period.reopen", "ledger.fiscal.manage", "core.role.manage", "core.role.assign",
        "core.member.manage", "core.approval.policy.manage", "core.sod.manage",
    }  # fmt: skip
    assert not accountant & kept_back
    assert kept_back <= granted(db, "admin")
    assert rows(db, "SELECT grants_all FROM core.role_template WHERE code = 'owner'") == [{"grants_all": True}]


def test_an_admin_may_give_every_ready_made_role_except_owner(db: Database) -> None:
    """هیچ‌کس بیش از آنچه دارد نمی‌دهد (ADR 0016 §۵). پس مجوزی که یک نقش آماده دارد و `admin` ندارد یعنی مدیر نمی‌تواند آن
    نقش را به کسی بدهد یا برای دارنده‌اش PIN بگذارد، و همهٔ کارکنان را باید خود مالک اضافه کند."""
    templates = rows(db, "SELECT code FROM core.role_template WHERE NOT grants_all AND code <> 'admin'")
    assert len(templates) >= 10
    admin = granted(db, "admin")
    beyond = {row["code"]: granted(db, row["code"]) - admin for row in templates}
    assert {code: missing for code, missing in beyond.items() if missing} == {}


def test_every_ordinary_role_reads_the_settings_of_its_company(db: Database) -> None:
    """`/me/settings/{key}?company_id=` مقدار شرکت را هم نشان می‌دهد و `core.setting.read` می‌خواهد."""
    without = {code for code in ORDINARY if not {"core.setting.read", "core.setting.self"} <= granted(db, code)}
    assert without == set()


def test_no_ordinary_role_administers_access(db: Database) -> None:
    administers = re.compile(r"core\.(role|member|sod|api_key|security|approval\.policy|support_access)\.(?!read)")
    for code in ORDINARY | {"auditor", "integration", "support_readonly"}:
        assert not {p for p in granted(db, code) if administers.match(p)}, code
    exports = {p for p in granted(db, "support_readonly") if p.endswith((".export", ".download"))}
    assert exports == set()  # تصمیم مالک D4-2
