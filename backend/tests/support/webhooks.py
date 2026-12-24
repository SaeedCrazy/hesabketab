"""گیرندهٔ webhook ساختگی روی یک سرور واقعی، سنجش امضا مستقل از کد محصول، و میز کار رله و کارگر."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from base64 import b64decode, b64encode
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

import httpx
from tests.support.database import Database
from tests.support.http import EdgeUnderTest
from tests.support.runtime import Bench, rows
from tests.support.tenants import Member, SeedTenant, ctx_for

from hesabketab.contracts.events.core import AttachmentScanned
from hesabketab.core.infra.jobs import TenantReader
from hesabketab.core.jobs.webhooks import fan_out
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.events import DeliveryStore, Relay, SubscriberRegistry

ENDPOINTS = "/api/v1/core/webhooks/endpoints"
DELIVERIES = "/api/v1/core/webhooks/deliveries"
READ, MANAGE = "core.webhook.read", "core.webhook.manage"
SCANNED = AttachmentScanned.EVENT_TYPE  # رویدادی واقعی که ساختنش سند دیگری نمی‌خواهد


@dataclass(frozen=True, slots=True)
class Got:
    path: str
    headers: dict[str, str]
    body: bytes

    @property
    def event(self) -> dict[str, Any]:
        found: dict[str, Any] = json.loads(self.body)
        return found

    def signed_by(self, *secrets: str) -> bool:
        """همان کاری که گیرندهٔ مشتری می‌کند: هر راز باید یکی از امضاها را بسازد و هیچ امضای دیگری نباشد."""
        signed = b".".join([self.headers["webhook-id"].encode(), self.headers["webhook-timestamp"].encode(), self.body])
        expected = {
            "v1," + b64encode(hmac.new(b64decode(s.removeprefix("whsec_")), signed, hashlib.sha256).digest()).decode()
            for s in secrets
        }
        return set(self.headers["webhook-signature"].split(" ")) == expected


@dataclass
class Sink:
    """`answers` پاسخ‌های بعدی به ترتیب است و آخری تکرار می‌شود؛ `None` یعنی اتصال بی‌جواب بسته می‌شود."""

    answers: list[int | None] = field(default_factory=lambda: [200])
    location: str | None = None
    got: list[Got] = field(default_factory=list)
    port: int = 0

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/hook"

    @asynccontextmanager
    async def serving(self) -> AsyncIterator[Sink]:
        server = await asyncio.start_server(self._talk, "127.0.0.1", 0)
        self.port = server.sockets[0].getsockname()[1]
        try:
            yield self
        finally:
            server.close()

    async def _talk(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1").split("\r\n")
        headers = {name.lower(): value.strip() for name, _, value in (line.partition(":") for line in head[1:] if line)}
        body = await reader.readexactly(int(headers.get("content-length", "0")))
        self.got.append(Got(head[0].split(" ")[1], headers, body))
        status = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if status is not None:
            moved = f"Location: {self.location}\r\n" if self.location else ""
            answer = b"the answer of the customer server"
            writer.write(f"HTTP/1.1 {status} X\r\n{moved}Content-Length: {len(answer)}\r\n\r\n".encode() + answer)
            await writer.drain()
        writer.close()


@dataclass
class Hooks:
    edge: EdgeUnderTest
    db: Database
    router: DbRouter
    tenant: SeedTenant
    worker: Bench
    sink: Sink

    async def api(self, member: Member | None = None, **seed: Any) -> httpx.AsyncClient:
        return await self.edge.client(member or self.tenant.owner, **seed)

    async def endpoint(self, *event_types: str, url: str | None = None, **changes: Any) -> dict[str, Any]:
        body = {
            "url": url or self.sink.url,
            "event_types": list(event_types or (SCANNED,)),
            "allow_private_network": True,
        } | changes
        answer = await (await self.api()).post(ENDPOINTS, json=body, headers=key())
        assert answer.status_code == 201, answer.text
        made: dict[str, Any] = answer.json()
        return made

    async def happen(self, times: int = 1, *, tenant: SeedTenant | None = None) -> list[UUID]:
        """رویدادی در یک فرمان؛ شناسهٔ سندش برمی‌گردد."""
        ids = [uuid4() for _ in range(times)]
        async with unit_of_work(ctx_for((tenant or self.tenant).owner), TxMode.WRITE) as uow:
            for id_ in ids:
                event = AttachmentScanned(attachment_id=id_, status="clean")
                uow.record_event(event, aggregate_type="core.attachment", aggregate_id=id_)
        return ids

    async def relay(self) -> None:
        relay = Relay(
            DeliveryStore(self.router.dispatcher, worker="relay-1"),
            SubscriberRegistry({"core.webhooks": {"*": fan_out}}),
            TenantReader(),
            cell_id=self.router.cell_id,
        )
        while await relay.run_once():
            pass

    async def go(self) -> None:
        await self.relay()
        await self.worker.work()

    async def next_round(self) -> None:
        """انتظار تلاش بعدی تمام شده است."""
        with self.db.admin() as conn:
            conn.execute(
                "UPDATE core.webhook_delivery SET next_attempt_at = now() WHERE tenant_id = %s AND status = 'pending'",
                (self.tenant.id,),
            )
            conn.execute(
                "UPDATE core.job SET run_after = now() WHERE tenant_id = %s AND status = 'queued'", (self.tenant.id,)
            )
        await self.worker.work()

    def deliveries(self, *endpoints: str) -> list[dict[str, Any]]:
        sql = (
            "SELECT * FROM core.webhook_delivery WHERE tenant_id = %s"
            " AND (cardinality(%s::uuid[]) = 0 OR endpoint_id = ANY(%s::uuid[])) ORDER BY created_at, id"
        )
        chosen: Sequence[str] = list(endpoints)
        return rows(self.db, sql, self.tenant.id, chosen, chosen)

    def row(self, endpoint: dict[str, Any]) -> dict[str, Any]:
        [found] = rows(self.db, "SELECT * FROM core.webhook_endpoint WHERE id = %s", endpoint["id"])
        return found

    def alter(self, sql: str, *params: Any) -> None:
        with self.db.admin() as conn:
            conn.execute("SET session_replication_role = replica")
            conn.execute(sql, params)


def key() -> dict[str, str]:
    return {"Idempotency-Key": uuid4().hex}
