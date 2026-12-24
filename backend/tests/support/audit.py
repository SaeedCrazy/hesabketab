"""زنجیرهٔ ممیزی آزمون: خواندن خام، دست‌کاری با ابرکاربر و راستی‌آزمایی SQL با نقش برنامه."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, fields
from typing import Any
from uuid import UUID

import psycopg
from psycopg import sql
from tests.support.tenants import Member, SeedTenant, ctx_for

from hesabketab.core.domain.audit import AuditRow, ChainHead, ChainProblem, verify_chain
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.uow import AuditEntry, unit_of_work

type Conn = psycopg.Connection[Any]
_COLUMNS = sql.SQL(", ").join(sql.Identifier(f.name) for f in fields(AuditRow))


async def act(who: SeedTenant | Member, *actions: str, **values: Any) -> None:
    """هر کار یک ردیف ممیزی در یک تراکنش مشترک، از همان راه محصول."""
    member = who.owner if isinstance(who, SeedTenant) else who
    async with unit_of_work(ctx_for(member), TxMode.WRITE) as uow:
        for action in actions:
            uow.record_audit(AuditEntry(action=action, **values))


@dataclass(frozen=True, slots=True)
class StoredChain:
    """همان چیزی که در پایگاه داده است، بی هیچ تابع ممیزی."""

    tenant_id: UUID
    rows: tuple[AuditRow, ...]
    head: ChainHead
    checkpoints: tuple[tuple[int, bytes], ...]

    def problems(self, from_seq: int = 1, to_seq: int | None = None) -> list[ChainProblem]:
        """راستی‌آزمای پایتون روی همین بازه."""
        before = next((r.row_hash for r in self.rows if r.seq == from_seq - 1), None)
        inside = [r for r in self.rows if r.seq >= from_seq and (to_seq is None or r.seq <= to_seq)]
        return verify_chain(
            inside,
            self.tenant_id,
            from_seq=from_seq,
            to_seq=to_seq,
            prev_hash=before,
            checkpoints=self.checkpoints,
            head=self.head,
        )


def read_chain(conn: Conn, tenant_id: UUID) -> StoredChain:
    stmt = sql.SQL("SELECT {} FROM core.audit_log WHERE tenant_id = %s ORDER BY seq").format(_COLUMNS)
    found = tuple(AuditRow(*values) for values in conn.execute(stmt, (tenant_id,)))
    head = conn.execute(
        "SELECT last_seq, last_hash FROM core.audit_chain_head WHERE tenant_id = %s", (tenant_id,)
    ).fetchone()
    marks = conn.execute(
        "SELECT seq, row_hash FROM core.audit_checkpoint WHERE tenant_id = %s ORDER BY seq", (tenant_id,)
    ).fetchall()
    return StoredChain(tenant_id, found, ChainHead(0, None) if head is None else ChainHead(*head), tuple(marks))


def sql_problems(conn: Conn, tenant_id: UUID, from_seq: int = 1, to_seq: int | None = None) -> list[ChainProblem]:
    """`core.audit_verify` با نقش و زمینهٔ برنامه، درون همان تراکنش."""
    with as_app(conn, tenant_id):
        found = conn.execute("SELECT * FROM core.audit_verify(0::smallint, %s, %s)", (from_seq, to_seq)).fetchall()
    return sorted(ChainProblem(*row) for row in found)


@contextmanager
def as_app(conn: Conn, tenant_id: UUID) -> Iterator[None]:
    conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_id),))
    conn.execute("SET LOCAL ROLE hk_app")
    yield
    conn.execute("RESET ROLE")


def tamper(conn: Conn, statement: str, *params: Any) -> int:
    """کسی که به خود پایگاه داده دسترسی دارد: بی trigger و بی کلید خارجی."""
    conn.execute("SET LOCAL session_replication_role = replica")
    changed = conn.execute(statement, params).rowcount
    conn.execute("SET LOCAL session_replication_role = origin")
    return int(changed)
