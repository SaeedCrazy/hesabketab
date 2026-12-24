"""ابزار آزمون تنظیمات: تعریف نمونه، سقف پلتفرم، نوشتن مستقیم مقدار و خواندن تاریخچه."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from tests.support.database import Database
from tests.support.runtime import rows

from hesabketab.core.domain.settings import Level, SettingDefinition, SettingScope

FIRST = {"If-None-Match": "*"}  # هنوز در این سطح مقداری نیست
ALL_LEVELS = tuple(level.value for level in Level)


def replacing(version: int) -> dict[str, str]:
    """سرآیند نوشتنی که جای نسخهٔ خوانده‌شده را می‌گیرد."""
    return {"If-Match": f'"{version}"'}


def define(db: Database, value_type: str, default: Any, *, key: str | None = None, **values: Any) -> str:
    """یک ردیف `core.setting_def` در ماژول ساختگی `test`؛ کلید تازه تا دو آزمون به هم نخورند."""
    name = key or f"test.s{uuid4().hex[:16]}"
    base: dict[str, Any] = {
        "module": "test",
        "allowed_levels": list(ALL_LEVELS),
        "write_permission": "core.setting.manage",
        "description_key": f"setting.{name}",
        "introduced_in": "1.0",
    }
    row = base | values | {"key": name, "value_type": value_type, "default_value": Jsonb(default)}
    if isinstance(row.get("json_schema"), dict):
        row["json_schema"] = Jsonb(row["json_schema"])
    with db.admin() as conn:
        conn.execute(
            psycopg.sql.SQL("INSERT INTO core.setting_def ({}) VALUES ({}) ON CONFLICT (key) DO NOTHING").format(
                psycopg.sql.SQL(", ").join(map(psycopg.sql.Identifier, row)),
                psycopg.sql.SQL(", ").join([psycopg.sql.Placeholder()] * len(row)),
            ),
            list(row.values()),
        )
    return name


def definition(value_type: str, **values: Any) -> SettingDefinition:
    """همان تعریف در پایتون، بی پایگاه داده."""
    base: dict[str, Any] = {
        "key": "test.sample", "module": "test", "value_type": value_type, "enum_values": None, "min_value": None,
        "max_value": None, "max_length": None, "json_schema": None, "allowed_levels": frozenset(Level),
        "default_value": None, "read_permission": None, "write_permission": "core.setting.manage",
        "description_key": "setting.test.sample", "is_deprecated": False, "platform_cap_key": None,
    }  # fmt: skip
    return SettingDefinition(**(base | values))


def entitle(
    conn: psycopg.Connection[Any], tenant_id: UUID, key: str, limit: int | None, *, enabled: bool = True
) -> None:
    """سقف پلتفرم؛ در محصول فقط `core.apply_desired_state` آن را می‌نویسد."""
    conn.execute(
        "INSERT INTO core.tenant_entitlement (tenant_id, feature_key, enabled, limit_value, source_version)"
        " VALUES (%s, %s, %s, %s, 1) ON CONFLICT (tenant_id, feature_key)"
        " DO UPDATE SET limit_value = excluded.limit_value, enabled = excluded.enabled",
        (tenant_id, key, enabled, limit),
    )


def store(conn: psycopg.Connection[Any], tenant_id: UUID, key: str, scope: SettingScope, value: Any) -> UUID:
    """مقدار را مستقیم در جدول می‌گذارد؛ تریگرها مثل همیشه کار می‌کنند."""
    row = conn.execute(
        "INSERT INTO core.setting_value (tenant_id, setting_key, level, company_id, branch_id, user_id, value)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (tenant_id, key, scope.level.value, scope.company_id, scope.branch_id, scope.user_id, Jsonb(value)),
    ).fetchone()
    assert row is not None
    identifier: UUID = row["id"] if isinstance(row, dict) else row[0]
    return identifier


def history(db: Database, tenant_id: UUID, key: str) -> list[dict[str, Any]]:
    return rows(
        db,
        "SELECT * FROM core.setting_history WHERE tenant_id = %s AND setting_key = %s ORDER BY setting_id, version",
        tenant_id,
        key,
    )


def scoped(db: Database, tenant_id: UUID) -> psycopg.Connection[dict[str, Any]]:
    """اتصال مدیر با زمینهٔ مستأجر؛ برای دادهٔ آزمون."""
    conn = psycopg.connect(db.admin_dsn, row_factory=dict_row)
    conn.execute("SELECT set_config('app.tenant_id', %s, false)", (str(tenant_id),))
    return conn
