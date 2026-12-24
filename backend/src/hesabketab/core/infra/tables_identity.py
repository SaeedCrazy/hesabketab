"""ستون‌های هویت که کد می‌خواند یا می‌نویسد (برنامهٔ فاز ۱ §۱.۴)؛ DDL در `docs/design/sql/10_core.sql` است."""

from __future__ import annotations

from sqlalchemy import (
    ARRAY,
    BigInteger,
    Boolean,
    DateTime,
    Integer,
    LargeBinary,
    SmallInteger,
    Text,
    Uuid,
    column,
    table,
)
from sqlalchemy.dialects.postgresql import CIDR, INET, JSONB

__all__ = [
    "API_KEY",
    "APP_USER",
    "AUTH_EVENT",
    "DEVICE",
    "DEVICE_TOKEN",
    "HOST_TENANT",
    "INVITATION",
    "LOGIN_IDENTIFIER",
    "MEMBERSHIP",
    "MEMBER_PIN",
    "OTP_CHALLENGE",
    "PERMISSION",
    "RECOVERY_CODE",
    "ROLE",
    "ROLE_ASSIGNMENT",
    "ROLE_PERMISSION",
    "USER_CREDENTIAL",
    "USER_SESSION",
]

_TIME = DateTime(timezone=True)

APP_USER = table(
    "app_user",
    column("id", Uuid),
    column("kind", Text),
    column("home_tenant_id", Uuid),
    column("display_name", Text),
    column("status", Text),
    column("locale", Text),
    column("security_epoch", Integer),
    column("mfa_required", Boolean),
    column("created_via", Text),
    column("created_at", _TIME),
    column("row_version", Integer),
    schema="core",
)

LOGIN_IDENTIFIER = table(
    "user_login_identifier",
    column("id", Uuid),
    column("user_id", Uuid),
    column("kind", Text),
    column("value", Text),
    column("verified_at", _TIME),
    column("is_primary", Boolean),
    column("created_at", _TIME),
    schema="core",
)

USER_CREDENTIAL = table(
    "user_credential",
    column("user_id", Uuid),
    column("password_hash", Text),
    column("password_changed_at", _TIME),
    column("must_change_password", Boolean),
    column("failed_count", Integer),
    column("locked_until", _TIME),
    column("totp_secret_enc", LargeBinary),
    column("totp_key_ref", Text),
    column("totp_enabled_at", _TIME),
    column("totp_last_step", BigInteger),
    schema="core",
)

RECOVERY_CODE = table(
    "user_recovery_code",
    column("id", Uuid),
    column("user_id", Uuid),
    column("generation", Integer),
    column("code_hash", LargeBinary),
    column("used_at", _TIME),
    schema="core",
)

USER_SESSION = table(
    "user_session",
    column("id", Uuid),
    column("user_id", Uuid),
    column("token_hash", LargeBinary),
    column("token_rotated_at", _TIME),
    column("active_tenant_id", Uuid),
    column("device_id", Uuid),
    column("client_kind", Text),
    column("amr", ARRAY(Text)),
    column("auth_time", _TIME),
    column("mfa_at", _TIME),
    column("ip", INET),
    column("user_agent", Text),
    column("created_at", _TIME),
    column("last_seen_at", _TIME),
    column("idle_timeout_seconds", Integer),
    column("absolute_expires_at", _TIME),
    column("revoked_at", _TIME),
    column("revoke_reason", Text),
    column("security_epoch", Integer),
    schema="core",
)

OTP_CHALLENGE = table(
    "otp_challenge",
    column("id", Uuid),
    column("user_id", Uuid),
    column("purpose", Text),
    column("channel", Text),
    column("destination", Text),
    column("code_hash", LargeBinary),
    column("attempts", SmallInteger),
    column("max_attempts", SmallInteger),
    column("created_at", _TIME),
    column("expires_at", _TIME),
    column("consumed_at", _TIME),
    column("ip", INET),
    schema="core",
)

AUTH_EVENT = table(
    "auth_event",
    column("id", Uuid),
    column("occurred_at", _TIME),
    column("user_id", Uuid),
    column("context_tenant_id", Uuid),
    column("event", Text),
    column("session_id", Uuid),
    column("device_id", Uuid),
    column("login_hint_hash", LargeBinary),
    column("ip", INET),
    column("user_agent", Text),
    column("details", JSONB),
    schema="core",
)

MEMBERSHIP = table(
    "tenant_membership",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("user_id", Uuid),
    column("status", Text),
    column("is_owner", Boolean),
    column("title", Text),
    column("default_company_id", Uuid),
    column("mfa_required", Boolean),
    column("invited_by", Uuid),
    column("joined_at", _TIME),
    column("status_changed_at", _TIME),
    column("created_at", _TIME),
    column("row_version", Integer),
    schema="core",
)

INVITATION = table(
    "membership_invitation",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("membership_id", Uuid),
    column("channel", Text),
    column("destination", Text),
    column("token_hash", LargeBinary),
    column("role_ids", ARRAY(Uuid)),
    column("created_by", Uuid),
    column("created_at", _TIME),
    column("expires_at", _TIME),
    column("accepted_at", _TIME),
    column("revoked_at", _TIME),
    schema="core",
)

DEVICE = table(
    "device",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("company_id", Uuid),
    column("branch_id", Uuid),
    column("kind", Text),
    column("name", Text),
    column("key_alg", Text),
    column("public_key", LargeBinary),
    column("status", Text),
    column("enrollment_code_hash", LargeBinary),
    column("enrollment_expires_at", _TIME),
    column("registered_by", Uuid),
    column("activated_at", _TIME),
    column("last_seen_at", _TIME),
    column("app_version", Text),
    column("revoked_at", _TIME),
    column("revoke_reason", Text),
    column("created_at", _TIME),
    column("row_version", Integer),
    schema="core",
)

DEVICE_TOKEN = table(
    "device_token",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("device_id", Uuid),
    column("token_hash", LargeBinary),
    column("expires_at", _TIME),
    column("revoked_at", _TIME),
    schema="core",
)

MEMBER_PIN = table(
    "member_pin",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("membership_id", Uuid),
    column("pin_hash", Text),
    column("failed_count", Integer),
    column("locked_until", _TIME),
    schema="core",
)

API_KEY = table(
    "api_key",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("user_id", Uuid),
    column("name", Text),
    column("prefix", Text),
    column("secret_hash", LargeBinary),
    column("permissions", ARRAY(Text)),
    column("allowed_cidrs", ARRAY(CIDR)),
    column("expires_at", _TIME),
    column("created_by", Uuid),
    column("created_at", _TIME),
    column("last_used_at", _TIME),
    column("revoked_at", _TIME),
    column("revoked_by", Uuid),
    schema="core",
)

ROLE = table(
    "role",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("code", Text),
    column("name", Text),
    column("grants_all", Boolean),
    column("is_active", Boolean),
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

ROLE_PERMISSION = table(
    "role_permission",
    column("tenant_id", Uuid),
    column("role_id", Uuid),
    column("permission_code", Text),
    schema="core",
)

PERMISSION = table(
    "permission",
    column("code", Text),
    column("risk", Text),
    column("allow_service_account", Boolean),
    column("deprecated_at", _TIME),
    schema="core",
)

HOST_TENANT = table(
    "tenant",
    column("id", Uuid),
    column("slug", Text),
    column("display_name", Text),
    column("status", Text),
    schema="core",
)
