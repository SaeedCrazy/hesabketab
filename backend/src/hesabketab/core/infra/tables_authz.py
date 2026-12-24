"""ستون‌های نقش، مجوز و تفکیک وظیفه که کد می‌خواند یا می‌نویسد؛ DDL در `docs/design/sql/10_core.sql` است."""

from __future__ import annotations

from sqlalchemy import ARRAY, Boolean, DateTime, Integer, Text, Uuid, column, table

__all__ = [
    "BRANCH_OF",
    "COMPANY_OF",
    "FIELD_GUARD",
    "PERMISSION",
    "ROLE",
    "ROLE_ASSIGNMENT",
    "ROLE_ASSIGNMENT_SCOPE",
    "ROLE_PERMISSION",
    "ROLE_TEMPLATE_PERMISSION",
    "SOD_RULE",
]

_TIME = DateTime(timezone=True)

PERMISSION = table(
    "permission",
    column("code", Text),
    column("module", Text),
    column("scope_dimensions", ARRAY(Text)),
    column("risk", Text),
    column("allow_service_account", Boolean),
    column("allow_impersonation_write", Boolean),
    column("description_key", Text),
    column("deprecated_at", _TIME),
    schema="core",
)

FIELD_GUARD = table(
    "field_guard",
    column("resource", Text),
    column("field", Text),
    column("read_permission", Text),
    column("write_permission", Text),
    column("mask_style", Text),
    column("is_secret", Boolean),
    schema="core",
)

ROLE_TEMPLATE_PERMISSION = table(
    "role_template_permission", column("template_code", Text), column("permission_code", Text), schema="core"
)

ROLE = table(
    "role",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("code", Text),
    column("name", Text),
    column("description", Text),
    column("template_code", Text),
    column("is_system", Boolean),
    column("grants_all", Boolean),
    column("is_active", Boolean),
    column("created_at", _TIME),
    column("updated_at", _TIME),
    column("row_version", Integer),
    schema="core",
)

ROLE_PERMISSION = table(
    "role_permission",
    column("tenant_id", Uuid),
    column("role_id", Uuid),
    column("permission_code", Text),
    schema="core",
)

ROLE_ASSIGNMENT = table(
    "role_assignment",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("membership_id", Uuid),
    column("role_id", Uuid),
    column("valid_from", _TIME),
    column("valid_to", _TIME),
    column("granted_by", Uuid),
    column("revoked_at", _TIME),
    column("revoked_by", Uuid),
    schema="core",
)

ROLE_ASSIGNMENT_SCOPE = table(
    "role_assignment_scope",
    column("tenant_id", Uuid),
    column("assignment_id", Uuid),
    column("dimension", Text),
    column("company_id", Uuid),
    column("branch_id", Uuid),
    column("warehouse_id", Uuid),
    column("cash_box_id", Uuid),
    column("pos_terminal_id", Uuid),
    column("cost_center_id", Uuid),
    column("project_id", Uuid),
    schema="core",
)

SOD_RULE = table(
    "sod_rule",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("code", Text),
    column("name", Text),
    column("kind", Text),
    column("permission_a", Text),
    column("permission_b", Text),
    column("subject_type", Text),
    column("action_a", Text),
    column("action_b", Text),
    column("enforcement", Text),
    column("exempt_owner", Boolean),
    column("company_id", Uuid),
    column("is_active", Boolean),
    column("created_at", _TIME),
    column("updated_at", _TIME),
    column("row_version", Integer),
    schema="core",
)

COMPANY_OF = table("company", column("tenant_id", Uuid), column("id", Uuid), schema="core")

BRANCH_OF = table("branch", column("tenant_id", Uuid), column("id", Uuid), column("company_id", Uuid), schema="core")
