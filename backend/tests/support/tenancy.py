"""صفحهٔ کنترل ساختگی: سندهای امضاشدهٔ واقعی با کلیدهایی که فقط در حافظهٔ همین آزمون‌اند."""

from __future__ import annotations

import json
from base64 import b64encode, urlsafe_b64encode
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any, override
from uuid import UUID

from tests.support.signing import Authority
from tests.support.tenants import SeedTenant, fake_mobile

from hesabketab.app import modules_for
from hesabketab.contracts.control import SignedDoc, TenantDesiredState, TenantExportCommand, TenantProvisionCommand
from hesabketab.contracts.control.v1 import ControlBody, PlacementView, RouteEntry, RoutingSnapshot
from hesabketab.core.domain.hkx import DRAINED
from hesabketab.core.infra.tenancy_documents import ControlDocuments
from hesabketab.kernel.canonical import jcs
from hesabketab.kernel.http.authorizer import configure_authorizer, current_authorizer
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.installed import configure_modules
from hesabketab.kernel.modules import Plane, Role
from hesabketab.kernel.ports import PORTS
from hesabketab.kernel.security.signing import Keyring, KeyringStore, SigningPurpose
from hesabketab.kernel.time.clock import Clock
from hesabketab.registry import wire

__all__ = ["ControlDesk", "MemoryKeyrings", "wired"]

PLACEMENT = PlacementView(cell_id="local", mode="shared")


@contextmanager
def wired(role: Role = Role.WORKER) -> Iterator[None]:
    """سیم‌کشی واقعی یک فرایند (ماژول‌ها، درگاه‌ها، مجوزسنج) و برگرداندن حالت پیشین؛ `create_app` خودش این کار را می‌کند."""
    ports = {port.name: dict(port._bound) for port in PORTS.values()}
    authorizer, modules = current_authorizer(), configure_modules(None)
    wire(modules_for(Plane.DATA, role))
    try:
        yield
    finally:
        configure_modules(modules)
        configure_authorizer(authorizer)
        for port in PORTS.values():
            port._bound.clear()
            port._bound.update(ports.get(port.name, {}))  # درگاهی که همین سیم‌کشی import کرده است


class MemoryKeyrings(KeyringStore):
    def __init__(self, keyring: Keyring | None) -> None:
        self.current = keyring

    @override
    def load(self) -> Keyring | None:
        return self.current

    @override
    def accept(self, document: bytes, signatures: bytes) -> Keyring:
        assert self.current is not None
        self.current = self.current.successor(document, signatures)
        return self.current


def _base64url(raw: bytes) -> str:
    return urlsafe_b64encode(raw).decode().rstrip("=")


@dataclass
class ControlDesk:
    authority: Authority = field(default_factory=Authority)

    def documents(self, clock: Clock | None = None) -> ControlDocuments:
        return ControlDocuments(MemoryKeyrings(self.authority.keyring()), clock)

    def sign(
        self, body: ControlBody | dict[str, Any], *, purpose: SigningPurpose = SigningPurpose.CONTROL
    ) -> SignedDoc:
        """`body` می‌تواند dict باشد تا سندی که سازندهٔ محصول نمی‌سازد هم امضا شود."""
        raw = jcs(body)
        content = body if isinstance(body, dict) else body.model_dump(mode="json")
        key = self.authority.online[purpose]
        return SignedDoc(
            format=content["format"],
            version=content["version"],
            body=raw.decode(),
            sha256=sha256(raw).hexdigest(),
            signature=b64encode(key.pair.sign(raw)).decode(),
            kid=key.kid,
        )

    def assertion(
        self,
        tenant: SeedTenant,
        grant_id: UUID | str,
        *,
        purpose: SigningPurpose = SigningPurpose.CONTROL,
        header: dict[str, Any] | None = None,
        **changes: Any,
    ) -> str:
        """ادعای ورود پشتیبانی، همان شکلی که صفحهٔ کنترل می‌سازد: JWS فشردهٔ EdDSA."""
        now = int(datetime.now(UTC).timestamp())  # noqa: TID251 — زمان صدور ادعا
        claims: dict[str, Any] = {
            "iss": "hk-platform",
            "aud": "local",
            "jti": str(uuid7()),
            "iat": now,
            "exp": now + 60,
            "tenant_id": str(tenant.id),
            "grant_id": str(grant_id),
            "grantee_kind": "platform_support",
            "staff_id": str(uuid7()),
            "staff_name": "کارمند نمونه",
            "staff_mfa_at": now - 60,
            "reason": "بررسی خطای تراز آزمایشی",
            "ticket_ref": "T-1234",
            "mode": "read_only",
            "target_user_id": None,
            "write_approver_staff_id": None,
            "max_minutes": 30,
        }
        key = self.authority.online[purpose]
        head = {"alg": "EdDSA", "kid": key.kid, "typ": "hk-support+jwt"} | (header or {})
        signed = ".".join(_base64url(json.dumps(part).encode()) for part in (head, claims | changes))
        return f"{signed}.{_base64url(key.pair.sign(signed.encode()))}"

    @staticmethod
    def command(**changes: Any) -> TenantProvisionCommand:
        now = datetime.now(UTC)  # noqa: TID251 — زمان صدور سند، نه منطق محصول
        tenant_id: UUID = changes.pop("tenant_id", uuid7())
        values: dict[str, Any] = {
            "command_id": uuid7(),
            "tenant_id": tenant_id,
            "cell_id": "local",
            "issued_at": now,
            "expires_at": now + timedelta(days=1),
            "slug": f"c-{tenant_id.hex[-12:]}",
            "display_name": "کافهٔ نمونه",
            "owner_mobile": fake_mobile(),
            "owner_name": "مالک نمونه",
            "company_code": "main",
            "company_name": "شرکت نمونه",
        }
        return TenantProvisionCommand(**(values | changes))

    @staticmethod
    def export_command(tenant_id: UUID, purpose: str = "backup", **changes: Any) -> TenantExportCommand:
        now = datetime.now(UTC)  # noqa: TID251 — زمان صدور سند
        values: dict[str, Any] = {
            "command_id": uuid7(),
            "tenant_id": tenant_id,
            "cell_id": "local",
            "issued_at": now,
            "expires_at": now + timedelta(days=1),
            "purpose": purpose,
            "drain": purpose in DRAINED,
            "requested_by_staff_id": uuid7(),
        }
        return TenantExportCommand(**(values | changes))

    @staticmethod
    def state(tenant_id: UUID, slug: str, version: int = 1, **changes: Any) -> TenantDesiredState:
        now = datetime.now(UTC)  # noqa: TID251 — زمان صدور سند
        values: dict[str, Any] = {
            "version": version,
            "tenant_id": tenant_id,
            "slug": slug,
            "status": "active",
            "placement": PLACEMENT,
            "issued_at": now,
            "effective_at": now,
        }
        return TenantDesiredState(**(values | changes))

    def state_of(self, tenant: SeedTenant, version: int = 1, **changes: Any) -> SignedDoc:
        return self.sign(self.state(tenant.id, tenant.ref.slug, version, **changes))

    @staticmethod
    def routing(tenants: dict[str, UUID], version: int = 1, **changes: Any) -> RoutingSnapshot:
        now = datetime.now(UTC)  # noqa: TID251 — زمان ساخت سند
        cell = changes.pop("cell_id", "local")
        status = changes.pop("status", "active")
        listed = {slug: RouteEntry(tenant_id=t, cell_id=cell, status=status) for slug, t in tenants.items()}
        return RoutingSnapshot.model_validate({"version": version, "generated_at": now, "entries": listed} | changes)
