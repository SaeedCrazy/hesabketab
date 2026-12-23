"""UnitOfWork بی پایگاه داده برای آزمون واحد: هر دستور ضبط می‌شود و پاسخ‌ها از پیش داده می‌شوند.

`FakeSession` جای `AsyncSession` می‌نشیند. رفتار پایگاه داده (RLS، تریگر، قفل) را شبیه نمی‌سازد؛ آن‌ها آزمون integration
دارند. `fake_uow(ctx)` یک `UnitOfWork` آمادهٔ آزمون سرویس است.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from types import SimpleNamespace, TracebackType
from typing import Any, Self, cast
from uuid import UUID

import psycopg
from psycopg.pq import TransactionStatus
from sqlalchemy.ext.asyncio import AsyncSession

from hesabketab.kernel.context import Principal, RequestContext, TenantRef, TenantStatus, TxMode, WriteScope
from hesabketab.kernel.db.engine import LOCAL_CELL
from hesabketab.kernel.db.uow import UnitOfWork

TENANT = TenantRef(UUID(int=0xA), "tenant-a", LOCAL_CELL, TenantStatus.ACTIVE)
USER = UUID(int=0xB)


def context(**overrides: Any) -> RequestContext:
    values: dict[str, Any] = {
        "request_id": "req-0001",
        "tenant": TENANT,
        "principal": Principal(kind="user", user_id=USER),
    }
    return RequestContext(**(values | overrides))


def db_error(sqlstate: str, message: str = "", *, constraint: str | None = None) -> psycopg.Error:
    """خطای psycopg با همان SQLSTATE و پیام، بی سرور."""

    class Diagnostic:
        message_primary = message
        constraint_name = constraint

    base = psycopg.errors.lookup(sqlstate) if sqlstate else psycopg.OperationalError
    fake = cast("type[psycopg.Error]", type(base.__name__, (base,), {"diag": Diagnostic()}))
    error = fake(message)
    error.sqlstate = sqlstate or None
    return error


@dataclass(frozen=True, slots=True)
class Statement:
    sql: str
    params: Mapping[str, Any]


class FakeResult:
    def __init__(self, rows: Sequence[Mapping[str, Any]]) -> None:
        self._rows = list(rows)

    def __iter__(self) -> Any:
        return iter([tuple(r.values()) for r in self._rows])

    def mappings(self) -> FakeMappings:
        return FakeMappings(self._rows)


class FakeMappings(list[Mapping[str, Any]]):
    def one_or_none(self) -> Mapping[str, Any] | None:
        return self[0] if self else None


class FakeSession:
    """`answers`: پاسخ یا خطای دستوری که متنش تکهٔ کلید را دارد؛ اولین کلید جور به کار می‌رود.

    مثل PostgreSQL، خطای یک دستور تراکنش را تا برگشت savepoint یا خود تراکنش باطل نگه می‌دارد.
    """

    def __init__(self, answers: Mapping[str, Iterable[Mapping[str, Any]] | Exception] | None = None) -> None:
        self.answers = dict(answers or {})
        self.log: list[str] = []
        self.statements: list[Statement] = []
        self.info: dict[str, object] = {}
        self.on_commit: Callable[[], None] = lambda: None
        self.status = TransactionStatus.INTRANS

    async def execute(self, statement: Any, params: Mapping[str, Any] | None = None) -> FakeResult:
        sql = " ".join(str(statement).split())
        self.statements.append(Statement(sql, dict(params or {})))
        self.log.append(sql)
        for key, answer in self.answers.items():
            if key in sql:
                if isinstance(answer, Exception):
                    self.status = TransactionStatus.INERROR
                    raise answer
                return FakeResult(list(answer))
        return FakeResult([])

    async def scalar(self, statement: Any, params: Mapping[str, Any] | None = None) -> Any:
        rows = list(await self.execute(statement, params))
        return rows[0][0] if rows else None

    async def connection(self) -> FakeSession:
        return self

    async def get_raw_connection(self) -> Any:
        return SimpleNamespace(driver_connection=SimpleNamespace(info=SimpleNamespace(transaction_status=self.status)))

    def find(self, part: str) -> list[Statement]:
        return [s for s in self.statements if part in s.sql]

    @asynccontextmanager
    async def _block(self, begin: str, commit: str, rollback: str) -> AsyncIterator[None]:
        self.log.append(begin)
        try:
            yield
        except BaseException:
            self.log.append(rollback)
            self.status = TransactionStatus.INTRANS
            raise
        if commit == "COMMIT":
            self.on_commit()
        self.log.append(commit)

    def begin(self) -> Any:
        return self._block("BEGIN", "COMMIT", "ROLLBACK")

    def begin_nested(self) -> Any:
        return self._block("SAVEPOINT", "RELEASE", "ROLLBACK TO")

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self, kind: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
    ) -> None:
        self.log.append("CLOSE")


def fake_uow(
    ctx: RequestContext | None = None,
    session: FakeSession | None = None,
    *,
    mode: TxMode = TxMode.WRITE,
    writable: bool = True,
    write_scope: WriteScope | None = None,
) -> UnitOfWork:
    chosen = cast("AsyncSession", session or FakeSession())
    return UnitOfWork(ctx or context(), chosen, mode, writable=writable, write_scope=write_scope)
