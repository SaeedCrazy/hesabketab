"""خواندن وضعیت همهٔ مستأجرها با نقش مالک اسکیما، بیرون از RLS."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import Engine, text

__all__ = ["TenantRow", "tenant_overview"]

_OVERVIEW = text(
    """SELECT t.slug::text AS slug, t.status::text AS status, s.version AS state_version, p.status AS provisioning,
              p.error->>'module' AS failed_step, p.error->>'code' AS failed_code
         FROM core.tenant t
         LEFT JOIN core.tenant_desired_state s ON s.tenant_id = t.id
         LEFT JOIN core.tenant_provisioning p ON p.tenant_id = t.id
        WHERE CAST(:slug AS text) IS NULL OR t.slug = CAST(:slug AS text)
        ORDER BY t.slug"""
)


@dataclass(frozen=True, slots=True)
class TenantRow:
    slug: str
    status: str
    state_version: int | None
    provisioning: str | None
    failed_step: str | None
    failed_code: str | None


def tenant_overview(engine: Engine, slug: str | None = None) -> list[TenantRow]:
    with engine.connect() as conn:
        return [TenantRow(**row._mapping) for row in conn.execute(_OVERVIEW, {"slug": slug})]
