"""ابزار آزمون فیلد سفارشی: تعریف مستقیم در جدول، ردیف واقعی طرف حساب، و نمایه‌ای که باید باشد."""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg.types.json import Jsonb
from tests.support.settings import scoped
from tests.support.tenants import SeedTenant

from hesabketab.core.domain.custom_fields import CustomFieldDef, DataType, FieldOption
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.text.normalize import fa_search_key

__all__ = [
    "PARTY",
    "add_field",
    "add_party",
    "documents",
    "field_def",
    "index_rows",
    "projection",
    "scoped",
    "set_custom",
]

PARTY = "parties.party"  # نوع منبعی که همین حالا جدول واقعی و تریگر دارد


def options(*codes: str) -> tuple[FieldOption, ...]:
    return tuple(FieldOption(code, f"گزینهٔ {code}") for code in codes)


def field_def(code: str, data_type: str, **values: Any) -> CustomFieldDef:
    base: dict[str, Any] = {
        "id": uuid7(), "entity_type": PARTY, "code": code, "label_fa": "فیلد", "label_en": None,
        "data_type": DataType(data_type), "ref_entity": PARTY if data_type == "ref" else None,
        "options": options("a", "b", "c") if data_type in {"enum", "multi_enum"} else (), "is_required": False,
        "default_value": None, "max_length": None, "min_value": None, "max_value": None, "is_indexed": False,
        "read_permission": None, "write_permission": None, "position": 0, "status": "active",
    }  # fmt: skip
    return CustomFieldDef(**(base | values))


def add_field(conn: psycopg.Connection[Any], tenant_id: UUID, field: CustomFieldDef) -> None:
    """تعریف را بی سرویس می‌نویسد؛ تریگر و CHECKها مثل همیشه کار می‌کنند."""
    choices = [{"code": o.code, "label_fa": o.label_fa, "is_active": o.is_active} for o in field.options]
    conn.execute(
        "INSERT INTO core.custom_field_def (tenant_id, id, entity_type, code, label_fa, data_type, ref_entity, options,"
        " is_required, default_value, max_length, min_value, max_value, is_indexed, position, status)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            tenant_id, field.id, field.entity_type, field.code, field.label_fa, field.data_type.value, field.ref_entity,
            Jsonb(choices) if choices else None, field.is_required,
            None if field.default_value is None else Jsonb(field.default_value),
            field.max_length, field.min_value, field.max_value, field.is_indexed, field.position, field.status,
        ),
    )  # fmt: skip


def add_party(conn: psycopg.Connection[Any], tenant: SeedTenant, custom: Any) -> UUID:
    identifier = uuid7()
    conn.execute(
        "INSERT INTO parties.party (tenant_id, id, code, person_type, name, custom)"
        " VALUES (%s, %s, %s, 'natural', 'مشتری', %s)",
        (tenant.id, identifier, f"C{uuid4().hex[:12]}", Jsonb(custom)),
    )
    return identifier


def set_custom(conn: psycopg.Connection[Any], party_id: UUID, custom: Any) -> None:
    conn.execute("UPDATE parties.party SET custom = %s WHERE id = %s", (Jsonb(custom), party_id))


def documents(conn: psycopg.Connection[Any], tenant_id: UUID) -> dict[UUID, dict[str, Any]]:
    found = conn.execute("SELECT id, custom FROM parties.party WHERE tenant_id = %s", (tenant_id,)).fetchall()
    return {row["id"]: row["custom"] for row in found}


type IndexRow = tuple[UUID, UUID, str | None, Decimal | None, str | None, bool | None]


def index_rows(conn: psycopg.Connection[Any], tenant_id: UUID) -> list[IndexRow]:
    """نمایهٔ ذخیره‌شده، مرتب."""
    found = conn.execute(
        "SELECT field_id, entity_id, value_text, value_num, value_date::text, value_bool FROM core.custom_field_index"
        " WHERE tenant_id = %s",
        (tenant_id,),
    ).fetchall()
    return sorted((tuple(row.values()) for row in found), key=str)


def projection(conn: psycopg.Connection[Any], tenant_id: UUID, fields: list[CustomFieldDef]) -> list[IndexRow]:
    """نمایه‌ای که از خود ردیف‌ها و تعریف‌ها در پایتون ساخته می‌شود؛ تنها کلید جست‌وجو از `fa_search_key` است."""
    found: list[IndexRow] = []
    for entity_id, custom in documents(conn, tenant_id).items():
        for field in fields:
            value = custom.get(field.code)
            if not field.is_indexed or value is None:
                continue
            match field.data_type:
                case DataType.MULTI_ENUM:
                    found += [(field.id, entity_id, code, None, None, None) for code in value]
                case DataType.TEXT | DataType.ENUM | DataType.REF:
                    found.append((field.id, entity_id, fa_search_key(value), None, None, None))
                case DataType.INT | DataType.DECIMAL:
                    found.append((field.id, entity_id, None, Decimal(value), None, None))
                case DataType.DATE:
                    found.append((field.id, entity_id, None, None, value, None))
                case DataType.BOOL:
                    found.append((field.id, entity_id, None, None, None, value))
                case _:
                    raise AssertionError(field.data_type)
    return sorted(found, key=str)
