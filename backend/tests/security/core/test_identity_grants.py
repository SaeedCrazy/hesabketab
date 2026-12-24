"""نقش‌های خواندنی و کارگر هیچ راز هویتی را نمی‌خوانند و هیچ جدول هویتی را نمی‌نویسند (INV-IAM-11)."""

from __future__ import annotations

import pytest
from psycopg import errors, sql
from tests.support.database import Database
from tests.support.identity import person
from tests.support.tenants import SeedTenant

pytestmark = [pytest.mark.db, pytest.mark.inv("INV-IAM-11")]

SECRETS = {
    "user_credential": ("password_hash", "totp_secret_enc"),
    "user_recovery_code": ("code_hash",),
    "user_session": ("token_hash",),
    "otp_challenge": ("code_hash", "destination"),
    "membership_invitation": ("token_hash", "destination"),
    "member_pin": ("pin_hash",),
    "api_key": ("secret_hash",),
    "device": ("enrollment_code_hash",),
    "device_token": ("token_hash",),
}
PLAIN = ("app_user", "user_login_identifier", "tenant_membership", "auth_event")
READERS = ("hk_readonly", "hk_reports", "hk_dispatcher")
PURGED = {"otp_challenge", "auth_event", "device_token"}  # کارگر نگهداری فقط ردیف کهنهٔ این سه را پاک می‌کند


@pytest.mark.parametrize("role", READERS)
def test_inv_iam_11_no_reader_reaches_a_secret(db: Database, tenant_a: SeedTenant, role: str) -> None:
    person(db, tenant_a)
    for table, columns in SECRETS.items():
        for column in (*columns, "*"):
            shown = sql.SQL("*") if column == "*" else sql.Identifier(column)
            query = sql.SQL("SELECT {} FROM core.{}").format(shown, sql.Identifier(table))
            with db.connect(role) as conn, pytest.raises(errors.InsufficientPrivilege):
                conn.execute(query)


@pytest.mark.parametrize("role", READERS)
def test_inv_iam_11_no_reader_writes_identity(db: Database, role: str) -> None:
    for table in (*SECRETS, *PLAIN):
        name = sql.Identifier(table)
        statements = [
            sql.SQL("TRUNCATE core.{} CASCADE").format(name),
            sql.SQL("INSERT INTO core.{} DEFAULT VALUES").format(name),
        ]
        if role != "hk_dispatcher" or table not in PURGED:
            statements.append(sql.SQL("DELETE FROM core.{}").format(name))
        for statement in statements:
            with db.connect(role) as conn, pytest.raises((errors.InsufficientPrivilege, errors.ReadOnlySqlTransaction)):
                conn.execute(statement)


def test_inv_iam_11_new_secret_columns_are_not_forgotten(db: Database) -> None:
    """ستون hash یا راز تازه در این جدول‌ها، اگر نقش خواندنی آن را ببیند، این آزمون را می‌شکند."""
    with db.admin() as conn:
        readable = conn.execute(
            "SELECT c.relname || '.' || a.attname FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid"
            " WHERE c.relnamespace = 'core'::regnamespace AND c.relname = ANY (%s) AND a.attnum > 0"
            " AND a.attname ~ '(_hash|_enc|_sealed|secret|token)$'"
            " AND has_column_privilege('hk_readonly', c.oid, a.attnum, 'SELECT') ORDER BY 1",
            ([*SECRETS, *PLAIN],),
        ).fetchall()
    # نشان HMAC شناسه: بی کلید سرور به شماره برنمی‌گردد (آزمون otp نشان می‌دهد شماره در auth_event نیست)
    assert [row[0] for row in readable] == ["auth_event.login_hint_hash"]


def test_inv_iam_11_the_app_role_deletes_nothing(db: Database) -> None:
    for table in ("user_session", "auth_event", "api_key", "otp_challenge", "device", "tenant_membership", "app_user"):
        with db.connect("hk_app") as conn, pytest.raises(errors.InsufficientPrivilege):
            conn.execute(sql.SQL("DELETE FROM core.{}").format(sql.Identifier(table)))
