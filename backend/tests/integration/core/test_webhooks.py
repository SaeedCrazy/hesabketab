"""Webhook: یک تحویل برای هر مقصد و رویداد، امضا، تکرار، خاموشی خودکار و نشانی خصوصی (INV-OBX-03، INV-API-10)."""

from __future__ import annotations

import asyncio
import ipaddress
import json
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from tests.support.attachments import file_settings
from tests.support.authz import StandingRole, assign, membership_of
from tests.support.concurrency import race
from tests.support.database import Database
from tests.support.http import serving
from tests.support.notifications import serving_with, using_services
from tests.support.runtime import bench, expire_lease, rows
from tests.support.tenants import Member, SeedTenant, add_member, ctx_for, open_support_session, set_status
from tests.support.webhooks import DELIVERIES, ENDPOINTS, SCANNED, Hooks, Sink, key

from hesabketab.contracts.events import EventEnvelope
from hesabketab.core.api import webhooks
from hesabketab.core.domain.webhooks import MAX_ATTEMPTS, ROUND
from hesabketab.core.infra.notifications_runtime import service_runtime
from hesabketab.core.jobs.webhooks import WEBHOOK_DELIVER, fan_out
from hesabketab.kernel.context import TenantStatus, TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.jobs import JobContext
from hesabketab.kernel.outbound.client import OutboundHttpClient
from hesabketab.kernel.outbound.policy import IpAddress
from hesabketab.kernel.settings import Settings
from hesabketab.kernel.time.clock import SystemClock

pytestmark = pytest.mark.db


@pytest.fixture
async def hooks(
    app_settings: Settings, db: Database, db_router: DbRouter, tenant_a: SeedTenant, tmp_path: Path
) -> AsyncIterator[Hooks]:
    settings = file_settings(app_settings, tmp_path)
    async with serving(settings) as edge, Sink().serving() as sink:
        with using_services(serving_with(settings)):
            yield Hooks(edge, db, db_router, tenant_a, bench(db, db_router, WEBHOOK_DELIVER), sink)


# ---------------------------------------------------------------- ارسال


@pytest.mark.inv("INV-API-10")
async def test_an_event_arrives_signed_and_thin(hooks: Hooks) -> None:
    endpoint = await hooks.endpoint()
    [document] = await hooks.happen()
    before = SystemClock().now()
    await hooks.go()
    [got] = hooks.sink.got
    [delivery] = hooks.deliveries()
    assert got.path == "/hook"
    assert got.headers["content-type"] == "application/json"
    assert got.headers["webhook-id"] == got.event["id"] == str(delivery["event_id"])
    assert abs(int(got.headers["webhook-timestamp"]) - before.timestamp()) < 30
    assert got.signed_by(endpoint["secret"])
    [event] = rows(hooks.db, "SELECT * FROM core.outbox_event WHERE id = %s", delivery["event_id"])
    assert got.event == {
        "id": str(event["id"]),
        "type": SCANNED,
        "api_version": endpoint["api_version"],
        "created_at": event["occurred_at"].astimezone(UTC).isoformat().replace("+00:00", "Z"),
        "tenant_id": str(hooks.tenant.id),
        "company_id": None,
        "data": {"attachment_id": str(document), "status": "clean"},
    }
    assert (delivery["status"], delivery["attempts"], delivery["last_response_status"]) == ("succeeded", 1, 200)
    assert delivery["last_response_ms"] is not None
    assert delivery["lease_owner"] is None
    assert hooks.row(endpoint)["row_version"] == 1  # موفقیت عادی هیچ نوشتنی روی مقصد ندارد


@pytest.mark.inv("INV-OBX-03")
async def test_one_delivery_for_each_endpoint_and_event(hooks: Hooks, tenant_b: SeedTenant) -> None:
    """رویداد دوباره‌رسیده تحویل دوم نمی‌سازد؛ مقصدِ رویداد دیگر، مقصد خاموش و کسب‌وکار دیگر هیچ نمی‌گیرند."""
    first, second = await hooks.endpoint(), await hooks.endpoint(SCANNED, "core.member.joined")
    other = await hooks.endpoint("core.member.joined")
    paused = await hooks.endpoint()
    api = await hooks.api()
    await api.patch(f"{ENDPOINTS}/{paused['id']}", json={"status": "paused"}, headers={"If-Match": '"1"'})
    await hooks.happen(3)
    await hooks.happen(tenant=tenant_b)
    await hooks.relay()
    made = hooks.deliveries()
    assert len(made) == 6
    assert not hooks.deliveries(other["id"], paused["id"])
    assert len({(d["endpoint_id"], d["event_id"]) for d in made}) == 6

    async def again(n: int) -> None:
        async with unit_of_work(ctx_for(hooks.tenant.owner), TxMode.WRITE) as uow:
            [event] = rows(hooks.db, "SELECT * FROM core.outbox_event WHERE id = %s", made[0]["event_id"])
            envelope = {name: event[name] for name in ("id", "tenant_id", "company_id", "aggregate_type",
                                                       "aggregate_id", "occurred_at", "payload")}  # fmt: skip
            await fan_out(uow, _envelope(envelope | {"type": event["event_type"]}))

    assert await race(4, again) == [None] * 4
    assert len(hooks.deliveries()) == 6
    with hooks.db.admin() as conn, pytest.raises(psycopg.errors.UniqueViolation):
        conn.execute(
            "INSERT INTO core.webhook_delivery (tenant_id, endpoint_id, event_id) VALUES (%s, %s, %s)",
            (hooks.tenant.id, made[0]["endpoint_id"], made[0]["event_id"]),
        )
    await hooks.worker.work()
    assert len(hooks.sink.got) == 6
    assert len(hooks.deliveries(first["id"], second["id"])) == 6


def _envelope(values: dict[str, Any]) -> Any:
    return EventEnvelope(version=1, actor_user_id=None, request_id=None, **values)


@pytest.mark.inv("INV-API-10")
async def test_retry_keeps_same_id(hooks: Hooks) -> None:
    """همان شناسه و همان بدنه، امضای تازه؛ تا پیش از سررسید چیزی فرستاده نمی‌شود."""
    endpoint = await hooks.endpoint()
    hooks.sink.answers = [500, None, 302, 204]
    hooks.sink.location = "http://127.0.0.1:1/elsewhere"
    await hooks.happen()
    seen = []
    await hooks.go()
    for _ in range(3):
        [delivery] = hooks.deliveries()
        seen.append((delivery["status"], delivery["attempts"], delivery["last_error"]))
        await hooks.worker.work()  # هنوز نوبتش نیست
        assert len(hooks.sink.got) == delivery["attempts"]
        await hooks.next_round()
    assert seen == [("pending", 1, "http_500"), ("pending", 2, "unreachable"), ("pending", 3, "http_302")]
    [delivery] = hooks.deliveries()
    assert (delivery["status"], delivery["attempts"], delivery["last_error"]) == ("succeeded", 4, None)
    assert len({got.headers["webhook-id"] for got in hooks.sink.got}) == 1
    assert len({got.body for got in hooks.sink.got}) == 1
    assert {got.path for got in hooks.sink.got} == {"/hook"}  # هیچ redirectی دنبال نشد
    assert all(got.signed_by(endpoint["secret"]) for got in hooks.sink.got)
    assert (hooks.row(endpoint)["failure_streak"], hooks.row(endpoint)["first_failure_at"]) == (0, None)
    stored = rows(
        hooks.db, "SELECT row_to_json(d)::text AS t FROM core.webhook_delivery d WHERE id = %s", delivery["id"]
    )
    assert "customer server" not in stored[0]["t"]  # متن پاسخ گیرنده هیچ‌جا نمی‌ماند


async def test_seven_days_of_failure_switch_an_endpoint_off(hooks: Hooks) -> None:
    endpoint, healthy = await hooks.endpoint(), await hooks.endpoint(url=hooks.sink.url + "/other")
    hooks.sink.answers = [500]
    await hooks.happen(2)
    await hooks.go()
    row = hooks.row(endpoint)
    assert (row["status"], row["failure_streak"]) == ("active", 2)
    hooks.alter("UPDATE core.webhook_endpoint SET first_failure_at = now() - interval '7 days 1 minute' WHERE id = %s",
                endpoint["id"])  # fmt: skip
    await hooks.next_round()
    row = hooks.row(endpoint)
    assert (row["status"], row["disabled_reason"], row["failure_streak"]) == ("disabled", "failing_7d", 3)
    assert {d["status"] for d in hooks.deliveries(endpoint["id"])} == {"dead"}
    assert {d["status"] for d in hooks.deliveries(healthy["id"])} == {"pending"}
    [event] = rows(hooks.db, "SELECT payload FROM core.outbox_event WHERE event_type = 'core.webhook_endpoint.disabled'"
                             " AND aggregate_id = %s", endpoint["id"])  # fmt: skip
    assert event["payload"] == {"endpoint_id": endpoint["id"], "reason": "failing_7d"}
    [notice] = _notices(hooks)
    assert notice["recipient_user_id"] == hooks.tenant.owner.user_id
    heard = len(hooks.sink.got)
    await hooks.happen()
    await hooks.go()
    assert not [g for g in hooks.sink.got[heard:] if g.path == "/hook"]
    api = await hooks.api()
    back = await api.patch(f"{ENDPOINTS}/{endpoint['id']}", json={"status": "active"},
                           headers={"If-Match": f'"{row["row_version"]}"'})  # fmt: skip
    assert (back.status_code, back.json()["status"], back.json()["failure_streak"]) == (200, "active", 0)
    assert back.json()["disabled_reason"] is None


async def test_a_message_is_given_up_after_its_last_attempt(hooks: Hooks) -> None:
    endpoint = await hooks.endpoint()
    hooks.sink.answers = [503]
    await hooks.happen()
    await hooks.go()
    hooks.alter(
        "UPDATE core.webhook_delivery SET attempts = %s WHERE tenant_id = %s", MAX_ATTEMPTS - 1, hooks.tenant.id
    )
    await hooks.next_round()
    [delivery] = hooks.deliveries()
    assert (delivery["status"], delivery["attempts"], delivery["last_error"]) == ("dead", MAX_ATTEMPTS, "http_503")
    queued = rows(hooks.db, "SELECT 1 FROM core.job WHERE tenant_id = %s AND status = 'queued'", hooks.tenant.id)
    assert queued == []
    hooks.sink.answers = [200]
    api, same = await hooks.api(), key()
    answers = [await api.post(f"{DELIVERIES}/{delivery['id']}/redeliver", headers=same) for _ in range(2)]
    assert [a.status_code for a in answers] == [202, 202]
    assert answers[0].json() == answers[1].json()
    assert (answers[0].json()["status"], answers[0].json()["attempts"]) == ("pending", 0)
    heard = len(hooks.sink.got)
    await hooks.worker.work()
    assert len(hooks.sink.got) == heard + 1
    assert hooks.sink.got[-1].headers["webhook-id"] == hooks.sink.got[0].headers["webhook-id"]
    assert hooks.deliveries(endpoint["id"])[0]["status"] == "succeeded"


async def test_a_receiver_that_never_answered_its_only_event_is_switched_off(hooks: Hooks) -> None:
    """همهٔ تلاش‌های یک پیام کمی پیش از هفت روز تمام می‌شود و تلاش دیگری نیست که پایان هفت روز را ببیند."""
    endpoint = await hooks.endpoint()
    hooks.sink.answers = [500]
    await hooks.happen()
    await hooks.go()
    hooks.alter(
        "UPDATE core.webhook_delivery SET attempts = %s WHERE tenant_id = %s", MAX_ATTEMPTS - 1, hooks.tenant.id
    )
    hooks.alter("UPDATE core.webhook_endpoint SET first_failure_at = now() - %s WHERE id = %s", ROUND, endpoint["id"])
    await hooks.next_round()
    [delivery] = hooks.deliveries()
    assert (delivery["status"], delivery["attempts"]) == ("dead", MAX_ATTEMPTS)
    row = hooks.row(endpoint)
    assert (row["status"], row["disabled_reason"]) == ("disabled", "failing_7d")
    [notice] = _notices(hooks)
    assert "نشانی ۱۲۷.۰.۰.۱ پشت سر هم" in notice["rendered_body"]
    assert "/hook" not in notice["rendered_body"]  # مسیر نشانی شاید کلید گیرنده را در خود داشته باشد
    assert (notice["resource_type"], str(notice["resource_id"])) == ("core.webhook_endpoint", endpoint["id"])


async def test_one_failure_a_month_later_is_a_new_beginning(hooks: Hooks) -> None:
    """پیامی مُرد، پیام دیگری در راه نبود و یک ماه بعد یک خطا آمد: این هفت روز شکست پیوسته نیست."""
    endpoint = await hooks.endpoint()
    hooks.sink.answers = [500]
    await hooks.happen()
    await hooks.go()
    hooks.alter(
        "UPDATE core.webhook_delivery SET attempts = %s WHERE tenant_id = %s", MAX_ATTEMPTS - 1, hooks.tenant.id
    )
    # موفقیتی در میان بود، پس مرگ این پیام به‌تنهایی مقصد را خاموش نمی‌کند
    hooks.alter("UPDATE core.webhook_endpoint SET first_failure_at = now() - interval '3 days' WHERE id = %s",
                endpoint["id"])  # fmt: skip
    await hooks.next_round()
    row = hooks.row(endpoint)
    assert (hooks.deliveries()[0]["status"], row["status"], row["failure_streak"]) == ("dead", "active", 2)
    later = "UPDATE core.webhook_endpoint SET first_failure_at = first_failure_at - interval '30 days' WHERE id = %s"
    hooks.alter(later, endpoint["id"])
    await hooks.happen()
    await hooks.go()
    row = hooks.row(endpoint)
    assert (row["status"], row["failure_streak"]) == ("active", 3)
    assert SystemClock().now() - row["first_failure_at"] < timedelta(minutes=5)
    assert _notices(hooks) == []


async def test_a_dead_message_does_not_restart_the_clock_of_the_others(hooks: Hooks) -> None:
    endpoint = await hooks.endpoint()
    hooks.sink.answers = [500]
    await hooks.happen(2)
    await hooks.go()
    first, _ = hooks.deliveries()
    hooks.alter("UPDATE core.webhook_delivery SET attempts = %s WHERE id = %s", MAX_ATTEMPTS - 1, first["id"])
    hooks.alter("UPDATE core.webhook_endpoint SET first_failure_at = now() - interval '3 days' WHERE id = %s",
                endpoint["id"])  # fmt: skip
    await hooks.next_round()
    assert sorted(d["status"] for d in hooks.deliveries()) == ["dead", "pending"]
    assert SystemClock().now() - hooks.row(endpoint)["first_failure_at"] > timedelta(days=2, hours=23)


async def test_a_fault_of_ours_is_tried_again_and_is_not_theirs(hooks: Hooks, monkeypatch: pytest.MonkeyPatch) -> None:
    """خطای پیش‌بینی‌نشده پیام را در «running» جا نمی‌گذارد؛ مثل هر تلاش دیگر دوباره می‌رود."""
    endpoint = await hooks.endpoint()

    async def broken(*args: object, **options: object) -> None:
        raise ValueError("nobody expected this")

    await hooks.happen()
    with monkeypatch.context() as patch:
        patch.setattr(OutboundHttpClient, "request", broken)
        await hooks.go()
    [delivery] = hooks.deliveries()
    assert (delivery["status"], delivery["last_error"]) == ("pending", "internal")
    assert hooks.row(endpoint)["failure_streak"] == 0
    await hooks.next_round()
    assert hooks.deliveries()[0]["status"] == "succeeded"


def _notices(hooks: Hooks) -> list[dict[str, Any]]:
    sql = "SELECT * FROM core.notification WHERE tenant_id = %s AND template_code = 'core.webhook_disabled'"
    return rows(hooks.db, sql, hooks.tenant.id)


@pytest.mark.fresh_db  # claim همهٔ صف را برمی‌دارد
async def test_a_worker_that_dies_sends_the_same_message_again(hooks: Hooks) -> None:
    await hooks.endpoint()
    await hooks.happen()
    await hooks.relay()
    [job] = await hooks.worker.claim()
    async with unit_of_work(ctx_for(hooks.tenant.owner), TxMode.WRITE) as uow:
        context = _context(job.id, hooks.tenant.id)
        payload = WEBHOOK_DELIVER.payload_model.model_validate(job.payload)
        prepared = await WEBHOOK_DELIVER.handler.prepare(uow, payload, context)  # type: ignore[union-attr]
    await WEBHOOK_DELIVER.handler.call(prepared, context)  # type: ignore[union-attr]  # رسید، ولی نتیجه ثبت نشد
    assert [d["status"] for d in hooks.deliveries()] == ["running"]
    expire_lease(hooks.db, job.id)
    await hooks.worker.store.reap()
    await hooks.next_round()
    [delivery] = hooks.deliveries()
    assert (delivery["status"], delivery["attempts"]) == ("succeeded", 2)
    first, second = hooks.sink.got
    assert first.headers["webhook-id"] == second.headers["webhook-id"]
    assert first.body == second.body


def _context(job_id: UUID, tenant_id: UUID) -> Any:
    return JobContext(job_id, tenant_id, 1, 10, None, None)


async def test_two_jobs_never_send_one_message_together(hooks: Hooks) -> None:
    """کار مانده و «دوباره بفرست» هم‌زمان: یک تماس."""
    await hooks.endpoint()
    await hooks.happen()
    await hooks.relay()
    [delivery] = hooks.deliveries()
    [job] = rows(hooks.db, "SELECT id FROM core.job WHERE tenant_id = %s AND kind = 'core.webhook.deliver'",
                 hooks.tenant.id)  # fmt: skip
    payload = WEBHOOK_DELIVER.payload_model.model_validate({"delivery_id": str(delivery["id"])})

    async def prepare(n: int) -> bool:
        context = _context(job["id"] if n == 0 else uuid4(), hooks.tenant.id)
        async with unit_of_work(ctx_for(hooks.tenant.owner), TxMode.WRITE) as uow:
            return await WEBHOOK_DELIVER.handler.prepare(uow, payload, context) is not None  # type: ignore[union-attr]

    assert sorted(map(str, await race(5, prepare))) == ["False"] * 4 + ["True"]


# ---------------------------------------------------------------- نشانی


@pytest.mark.inv("INV-OBX-03")
@pytest.mark.parametrize(
    "url",
    [
        "https://10.0.0.1/x", "https://localhost/x", "https://127.0.0.1/x", "https://2130706433/", "http://example.com/x",
        "https://[::1]/x", "https://169.254.169.254/latest/meta-data", "https://user:secret@example.com/x",
    ],
)  # fmt: skip
async def test_a_private_or_plain_address_is_refused_when_registered(hooks: Hooks, url: str) -> None:
    api = await hooks.api()
    live = service_runtime().settings.model_copy(update={"deployment": "saas"})
    with using_services(serving_with(live)):
        refused = await api.post(ENDPOINTS, json={"url": url, "event_types": [SCANNED]}, headers=key())
        assert (refused.status_code, refused.json()["errors"][0]["pointer"]) == (422, "/url")
        assert refused.json()["errors"][0]["code"] == "core.webhook.url_not_allowed"
        assert "secret@" not in refused.text
        private = await api.post(
            ENDPOINTS,
            json={"url": "https://example.com/", "event_types": [SCANNED], "allow_private_network": True},
            headers=key(),
        )
        assert private.json()["errors"][0]["code"] == "core.webhook.private_network_unavailable"
        good = await api.post(ENDPOINTS, json={"url": "https://example.com/x", "event_types": [SCANNED]}, headers=key())
        assert good.status_code == 201, good.text
        made = good.json()
        moved = await api.patch(f"{ENDPOINTS}/{made['id']}", json={"url": url}, headers={"If-Match": '"1"'})
        assert (moved.status_code, moved.json()["errors"][0]["pointer"]) == (422, "/url")
    with hooks.db.admin() as conn, pytest.raises(psycopg.errors.CheckViolation):  # حتی از کنار سرویس
        conn.execute("UPDATE core.webhook_endpoint SET url = 'http://example.com/' WHERE id = %s", (made["id"],))


async def test_a_name_that_moves_to_a_private_address_is_not_called(hooks: Hooks) -> None:
    """نام هنگام ثبت عمومی بود؛ DNS بعداً به شبکهٔ داخلی یا به همین سرور اشاره می‌کند."""
    answers: list[Sequence[IpAddress]] = [
        [ipaddress.ip_address("10.0.0.7")],
        [ipaddress.ip_address("93.184.216.34"), ipaddress.ip_address("127.0.0.1")],  # یک نشانی خصوصی میان عمومی‌ها
        [ipaddress.ip_address("169.254.169.254")],
    ]
    asked: list[str] = []

    async def resolve(host: str, port: int) -> Sequence[IpAddress]:
        asked.append(host)
        return answers.pop(0)

    settings = service_runtime().settings.model_copy(update={"deployment": "saas"})
    with using_services(serving_with(settings, resolver=resolve)):
        await hooks.endpoint(url=f"https://hooks.example.com:{hooks.sink.port}/x", allow_private_network=False)
        await hooks.happen()
        await hooks.go()
        for attempts in (1, 2, 3):
            [delivery] = hooks.deliveries()
            assert (delivery["attempts"], delivery["last_error"]) == (attempts, "address_refused")
            assert delivery["last_response_status"] is None
            if attempts < 3:
                await hooks.next_round()
    assert asked == ["hooks.example.com"] * 3
    assert hooks.sink.got == []


@pytest.mark.inv("INV-OBX-03")
@pytest.mark.parametrize("private", [False, True])
async def test_the_local_network_of_a_customer_opens_only_on_request(
    hooks: Hooks, private: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """نصب روی سرور مشتری: نامی که به شبکهٔ داخلی می‌رسد فقط با `allow_private_network` صدا زده می‌شود."""
    inside = ipaddress.ip_address("10.20.30.40")
    called: list[Sequence[IpAddress]] = []
    send = OutboundHttpClient._send

    async def resolve(host: str, port: int) -> Sequence[IpAddress]:
        return [inside]

    async def routed(self: Any, method: str, target: Any, addresses: Sequence[IpAddress], *rest: Any) -> Any:
        called.append(addresses)  # نشانی از سنجش گذشته است؛ شبکهٔ آزمون آن را به گیرندهٔ همین‌جا می‌رساند
        return await send(self, method, target, [ipaddress.ip_address("127.0.0.1")], *rest)

    monkeypatch.setattr(OutboundHttpClient, "_send", routed)
    settings = service_runtime().settings.model_copy(update={"deployment": "onprem"})
    url = f"{'http' if private else 'https'}://accounting.internal:{hooks.sink.port}/x"
    with using_services(serving_with(settings, resolver=resolve)):
        await hooks.endpoint(url=url, allow_private_network=private)
        await hooks.happen()
        await hooks.go()
    [delivery] = hooks.deliveries()
    if private:
        assert (delivery["status"], called, len(hooks.sink.got)) == ("succeeded", [[inside]], 1)
    else:
        assert (delivery["last_error"], called, hooks.sink.got) == ("address_refused", [], [])


# ---------------------------------------------------------------- راز


@pytest.mark.inv("INV-API-10")
async def test_a_rotated_secret_overlaps_for_a_day(hooks: Hooks) -> None:
    endpoint, api = await hooks.endpoint(), await hooks.api()
    same = key()
    turned = await api.post(f"{ENDPOINTS}/{endpoint['id']}/rotate-secret", headers=same)
    assert turned.status_code == 200, turned.text
    fresh = turned.json()["secret"]
    assert fresh != endpoint["secret"]
    again = await api.post(f"{ENDPOINTS}/{endpoint['id']}/rotate-secret", headers=same)
    assert (again.status_code, again.json().get("secret"), again.json()["secret_shown_once"]) == (200, None, True)
    await hooks.happen()
    await hooks.go()
    assert hooks.sink.got[-1].signed_by(endpoint["secret"], fresh)
    hooks.alter("UPDATE core.webhook_endpoint SET secret_prev_expires_at = now() - interval '1 second' WHERE id = %s",
                endpoint["id"])  # fmt: skip
    await hooks.happen()
    await hooks.go()
    assert hooks.sink.got[-1].signed_by(fresh)
    third = (await api.post(f"{ENDPOINTS}/{endpoint['id']}/rotate-secret", headers=key())).json()["secret"]
    await hooks.happen()
    await hooks.go()
    assert hooks.sink.got[-1].signed_by(fresh, third)


async def test_a_secret_is_shown_once_and_never_stored_open(hooks: Hooks) -> None:
    api, same = await hooks.api(), key()
    body = {"url": "https://example.com/x", "event_types": [SCANNED, SCANNED], "description": "فروشگاه"}
    first = await api.post(ENDPOINTS, json=body, headers=same)
    again = await api.post(ENDPOINTS, json=body, headers=same)
    secret = first.json()["secret"]
    assert (first.status_code, again.status_code) == (201, 201)
    assert again.json()["id"] == first.json()["id"]
    assert (again.json().get("secret"), again.json()["secret_shown_once"]) == (None, True)
    assert first.json()["event_types"] == [SCANNED]
    shown = await api.get(f"{ENDPOINTS}/{first.json()['id']}")
    listed = await api.get(ENDPOINTS)
    assert shown.json() == listed.json()["data"][0]
    for text in (shown.text, listed.text):
        assert "secret" not in text.replace("secret_prev_expires_at", "")
    raw = secret.removeprefix("whsec_")
    tables = ("webhook_endpoint", "idempotency_key", "audit_log", "outbox_event", "job")
    for table in tables:
        for row in rows(hooks.db, f"SELECT row_to_json(x)::text AS t FROM core.{table} x WHERE tenant_id = %s",
                        hooks.tenant.id):  # fmt: skip
            assert raw not in row["t"], table


async def test_only_a_manager_reads_the_whole_address(hooks: Hooks, members_can: StandingRole, worker: Member) -> None:
    """بعضی سرویس‌ها کلید را در خود نشانی می‌گذارند؛ بیننده، پشتیبان و پاسخ ذخیره‌شده فقط نام سرور را دارند."""
    whole, shown = "https://hooks.example.com/services/T0K3N?key=K3Y", "https://hooks.example.com/***"
    owner, same = await hooks.api(), key()
    body = {"url": whole, "event_types": [SCANNED]}
    made, again = [await owner.post(ENDPOINTS, json=body, headers=same) for _ in range(2)]
    address = f"{ENDPOINTS}/{made.json()['id']}"
    changed = await owner.patch(address, json={"description": "انبار"}, headers={"If-Match": '"1"'} | key())
    turned = await owner.post(f"{address}/rotate-secret", headers=key())
    assert [a.json()["url"] for a in (made, again, changed, turned)] == [shown] * 4

    async def read(api: httpx.AsyncClient) -> list[str]:
        return [(await api.get(address)).json()["url"], (await api.get(ENDPOINTS)).json()["data"][0]["url"]]

    assert await read(owner) == [whole] * 2
    session = open_support_session(hooks.db, hooks.tenant, "read_write", target=hooks.tenant.owner.user_id)
    assert await read(await hooks.api(impersonation=session)) == [shown] * 2
    members_can({"core.webhook.read"})
    assert await read(await hooks.api(worker)) == [shown] * 2
    for table in ("idempotency_key", "audit_log", "outbox_event", "job"):
        for row in rows(hooks.db, f"SELECT row_to_json(x)::text AS t FROM core.{table} x WHERE tenant_id = %s",
                        hooks.tenant.id):  # fmt: skip
            assert "T0K3N" not in row["t"], table
            assert "K3Y" not in row["t"], table
    # نشانی پوشیدهٔ پاسخ ما جای نشانی واقعی نمی‌نشیند
    back = await owner.patch(address, json={"url": shown}, headers={"If-Match": turned.headers["etag"]})
    assert (back.status_code, back.json()["errors"][0]["pointer"]) == (422, "/url")
    assert hooks.row(made.json())["url"] == whole


async def test_an_unreadable_secret_is_not_the_fault_of_the_receiver(hooks: Hooks) -> None:
    endpoint = await hooks.endpoint()
    await hooks.happen()
    hooks.alter("UPDATE core.webhook_endpoint SET secret_sealed = '\\x00' WHERE id = %s", endpoint["id"])
    await hooks.go()
    [delivery] = hooks.deliveries()
    assert (delivery["status"], delivery["last_error"]) == ("pending", "secret_unreadable")
    assert hooks.row(endpoint)["failure_streak"] == 0
    assert hooks.sink.got == []


# ---------------------------------------------------------------- مدیریت


async def test_pausing_holds_messages_and_turning_on_sends_them(hooks: Hooks) -> None:
    endpoint, api = await hooks.endpoint(), await hooks.api()
    await hooks.happen(2)
    await hooks.relay()
    paused = await api.patch(f"{ENDPOINTS}/{endpoint['id']}", json={"status": "paused"}, headers={"If-Match": '"1"'})
    assert paused.json()["status"] == "paused"
    await hooks.worker.work()
    assert hooks.sink.got == []
    assert [(d["status"], d["attempts"]) for d in hooks.deliveries()] == [("pending", 0)] * 2
    late = await api.post(f"{DELIVERIES}/{hooks.deliveries()[0]['id']}/redeliver", headers=key())
    assert (late.status_code, late.json()["code"]) == (409, "core.webhook.not_active")
    tested = await api.post(f"{ENDPOINTS}/{endpoint['id']}/test", headers=key())
    assert (tested.status_code, tested.json()["code"]) == (409, "core.webhook.not_active")
    old, waiting = hooks.deliveries()
    hooks.alter("UPDATE core.webhook_delivery SET created_at = now() - interval '8 days' WHERE id = %s", old["id"])
    await hooks.next_round()
    state = {d["id"]: (d["status"], d["last_error"]) for d in hooks.deliveries()}
    assert state == {old["id"]: ("dead", "endpoint_paused"), waiting["id"]: ("pending", None)}
    stale = await api.patch(f"{ENDPOINTS}/{endpoint['id']}", json={"status": "active"}, headers={"If-Match": '"1"'})
    assert stale.status_code == 412
    await api.patch(f"{ENDPOINTS}/{endpoint['id']}", json={"status": "active"}, headers={"If-Match": '"2"'})
    await hooks.worker.work()
    assert len(hooks.sink.got) == 1
    assert {d["status"] for d in hooks.deliveries()} == {"dead", "succeeded"}


async def test_a_removed_endpoint_is_gone(hooks: Hooks) -> None:
    endpoint, api = await hooks.endpoint(), await hooks.api()
    await hooks.happen()
    await hooks.relay()
    address = f"{ENDPOINTS}/{endpoint['id']}"
    assert (await api.delete(address)).status_code == 428
    assert (await api.delete(address, headers={"If-Match": '"9"'})).status_code == 412
    assert (await api.delete(address, headers={"If-Match": '"1"'})).status_code == 204
    for answer in (
        await api.get(address),
        await api.patch(address, json={"status": "active"}, headers={"If-Match": '"2"'}),
        await api.post(f"{address}/rotate-secret", headers=key()),
        await api.post(f"{address}/test", headers=key()),
        await api.delete(address, headers={"If-Match": '"2"'}),
    ):
        assert (answer.status_code, answer.json()["code"]) == (404, "core.resource.not_found")
    assert (await api.get(ENDPOINTS)).json()["data"] == []
    row = hooks.row(endpoint)
    assert (row["status"], row["disabled_reason"], bytes(row["secret_sealed"])) == ("disabled", "removed", b"")
    await hooks.worker.work()
    [delivery] = hooks.deliveries()
    assert (delivery["status"], delivery["last_error"]) == ("dead", "endpoint_removed")
    assert hooks.sink.got == []
    seen = (await api.get(DELIVERIES)).json()["data"]
    assert [(d["event_type"], d["status"]) for d in seen] == [(SCANNED, "dead")]


async def test_a_test_message_goes_to_one_endpoint(hooks: Hooks) -> None:
    chosen, other = await hooks.endpoint(), await hooks.endpoint(url=hooks.sink.url + "/other")
    # مقصدی که پیش از این قاعده همین نوع را انتخاب کرده بود
    hooks.alter("UPDATE core.webhook_endpoint SET event_types = event_types || '{core.webhook_endpoint.tested}'"
                " WHERE id = %s", other["id"])  # fmt: skip
    api, same = await hooks.api(), key()
    asked = [await api.post(f"{ENDPOINTS}/{chosen['id']}/test", headers=same) for _ in range(2)]
    assert [a.status_code for a in asked] == [202, 202]
    assert asked[0].json()["id"] == asked[1].json()["id"]
    await hooks.go()
    [got] = hooks.sink.got
    assert (got.path, got.event["type"]) == ("/hook", "core.webhook_endpoint.tested")
    assert got.event["data"] == {"endpoint_id": chosen["id"]}
    assert got.signed_by(chosen["secret"])
    filtered = (await api.get(DELIVERIES, params={"endpoint_id": chosen["id"], "status": "succeeded"})).json()
    assert [d["id"] for d in filtered["data"]] == [asked[0].json()["id"]]
    assert (await api.get(DELIVERIES, params={"status": "dead"})).json()["data"] == []


async def test_changing_an_endpoint(hooks: Hooks) -> None:
    endpoint, api = await hooks.endpoint(), await hooks.api()
    address = f"{ENDPOINTS}/{endpoint['id']}"
    hooks.alter("UPDATE core.webhook_endpoint SET failure_streak = 4, first_failure_at = now() WHERE id = %s",
                endpoint["id"])  # fmt: skip
    described = await api.patch(address, json={"description": "انبار"}, headers={"If-Match": '"1"'})
    assert (described.json()["description"], described.json()["failure_streak"]) == ("انبار", 4)
    same = await api.patch(address, json={"description": "انبار"}, headers={"If-Match": '"2"'})
    assert same.json()["row_version"] == 2
    moved = await api.patch(address, json={"url": hooks.sink.url + "/new", "description": None},
                            headers={"If-Match": '"2"'})  # fmt: skip
    assert (moved.json()["description"], moved.json()["failure_streak"]) == (None, 0)
    for body, pointer in (
        ({"event_types": ["core.webhook_endpoint.tested"]}, "/event_types/0"), ({"description": " "}, "/description"),
        ({"description": "\u200c\u200b"}, "/description"), ({"url": None}, "/url"),
        ({"event_types": ["core.nothing.happened"]}, "/event_types/0"),
        ({"event_types": []}, "/event_types"), ({"status": "disabled"}, "/status"), ({"secret": "x"}, "/secret"),
    ):  # fmt: skip
        wrong = await api.patch(address, json=body, headers={"If-Match": '"3"'})
        assert (wrong.status_code, wrong.json()["errors"][0]["pointer"]) == (422, pointer), body
    audit = rows(hooks.db, "SELECT details::text AS d FROM core.audit_log WHERE resource_id = %s"
                           " AND action = 'core.webhook_endpoint.updated'", endpoint["id"])  # fmt: skip
    assert len(audit) == 2
    assert not any("127.0.0.1" in entry["d"] for entry in audit)


async def test_a_repeated_change_is_one_change(hooks: Hooks) -> None:
    endpoint, api = await hooks.endpoint(), await hooks.api()
    address, once = f"{ENDPOINTS}/{endpoint['id']}", key() | {"If-Match": '"1"'}
    first, again = [await api.patch(address, json={"description": "انبار"}, headers=once) for _ in range(2)]
    assert (first.status_code, again.json(), again.headers["Idempotent-Replayed"]) == (200, first.json(), "true")
    gone = key() | {"If-Match": '"2"'}
    removed = [await api.delete(address, headers=gone) for _ in range(2)]
    assert [r.status_code for r in removed] == [204, 204]
    assert removed[1].headers["Idempotent-Replayed"] == "true"
    sql = "SELECT action FROM core.audit_log WHERE resource_id = %s ORDER BY seq"
    assert [r["action"].rpartition(".")[2] for r in rows(hooks.db, sql, endpoint["id"])] == [
        "created", "updated", "removed"
    ]  # fmt: skip


async def test_there_is_room_for_twenty(hooks: Hooks, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(webhooks, "MAX_ENDPOINTS", 2)
    await hooks.endpoint()
    api = await hooks.api()
    body = {"url": "https://example.com/", "event_types": [SCANNED]}
    answers = await asyncio.gather(*(api.post(ENDPOINTS, json=body, headers=key()) for _ in range(4)))
    assert sorted(a.status_code for a in answers) == [201, 409, 409, 409]
    full = next(a for a in answers if a.status_code == 409)
    assert (full.json()["code"], full.json()["params"]) == ("core.webhook.limit_reached", {"max": 2})


async def test_who_may_manage(hooks: Hooks, tenant_b: SeedTenant, members_can: Any, worker: Any) -> None:
    endpoint = await hooks.endpoint()
    await hooks.happen()
    await hooks.go()
    [delivery] = hooks.deliveries()
    address = f"{ENDPOINTS}/{endpoint['id']}"
    version = {"If-Match": '"1"'}
    writes: list[tuple[str, str, dict[str, Any]]] = [
        ("POST", ENDPOINTS, {"json": {"url": "https://example.com/", "event_types": [SCANNED]}, "headers": key()}),
        ("PATCH", address, {"json": {"description": "x"}, "headers": version}),
        ("DELETE", address, {"headers": version}),
        ("POST", f"{address}/rotate-secret", {"headers": key()}),
        ("POST", f"{address}/test", {"headers": key()}),
        ("POST", f"{DELIVERIES}/{delivery['id']}/redeliver", {"headers": key()}),
    ]
    reads: list[tuple[str, str, dict[str, Any]]] = [("GET", url, {}) for url in (ENDPOINTS, address, DELIVERIES)]
    members_can({"core.webhook.read"})
    api = await hooks.api(worker)
    assert [(await api.request(m, u, **o)).status_code for m, u, o in reads] == [200] * 3
    for method, url, options in writes:
        refused = await api.request(method, url, **options)
        assert (refused.status_code, refused.json()["code"]) == (403, "core.auth.forbidden"), url
    members_can({"core.webhook.manage"})
    for method, url, options in reads:
        assert (await api.request(method, url, **options)).status_code == 403, url
    stale = await hooks.api(mfa_at=None)
    for method, url, options in writes:
        refused = await stale.request(method, url, **options)
        assert (refused.status_code, refused.json()["code"]) == (401, "core.auth.mfa_step_up_required"), url
    foreign = await hooks.edge.client(tenant_b.owner)
    for method, url, options in writes[1:]:
        assert (await foreign.request(method, url, **options)).status_code == 404, url
    assert (await foreign.get(address)).status_code == 404
    assert (await foreign.get(ENDPOINTS)).json()["data"] == []
    assert (await foreign.get(DELIVERIES)).json()["data"] == []
    assert hooks.row(endpoint)["row_version"] == 1
    for method, url, options in writes:
        without = {**options, "headers": {}}
        assert (await (await hooks.api()).request(method, url, **without)).status_code in {400, 422, 428}, url


@pytest.mark.parametrize("scope", ["company", "branch"])
async def test_a_manager_of_one_company_has_no_webhooks(hooks: Hooks, scope: str, real_authorizer: None) -> None:
    """رویداد همهٔ شرکت‌ها به هر مقصد می‌رود؛ مدیر یک شرکت با ساختن مقصد کارهای شرکت دیگر را می‌دید."""
    tenant = hooks.tenant
    boss = add_member(hooks.db, tenant, "مدیر یک شرکت")
    place: dict[str, Any] = {scope: [tenant.company_id if scope == "company" else tenant.branch_id]}
    assign(hooks.db, tenant, membership_of(hooks.db, tenant, boss.user_id), "admin", **place)
    endpoint = await hooks.endpoint()
    await hooks.happen()
    await hooks.go()
    [delivery] = hooks.deliveries()
    address = f"{ENDPOINTS}/{endpoint['id']}"
    body = {"url": hooks.sink.url, "event_types": [SCANNED], "allow_private_network": True}
    api = await hooks.api(boss)
    for refused in (
        await api.get(ENDPOINTS),
        await api.get(address),
        await api.get(DELIVERIES),
        await api.post(ENDPOINTS, json=body, headers=key()),
        await api.patch(address, json={"status": "paused"}, headers={"If-Match": '"1"'}),
        await api.delete(address, headers={"If-Match": '"1"'}),
        await api.post(f"{address}/rotate-secret", headers=key()),
        await api.post(f"{address}/test", headers=key()),
        await api.post(f"{DELIVERIES}/{delivery['id']}/redeliver", headers=key()),
    ):
        assert (refused.status_code, refused.json()["code"]) == (403, "core.auth.forbidden"), refused.request.url
    assert hooks.row(endpoint)["row_version"] == 1
    denied = rows(hooks.db, "SELECT 1 FROM core.audit_log WHERE tenant_id = %s AND actor_user_id = %s"
                            " AND action = 'core.webhook.manage' AND outcome = 'denied'",
                  tenant.id, boss.user_id)  # fmt: skip
    assert len(denied) == 6
    # همان نقش بی محدودیت شرکت
    assign(hooks.db, tenant, membership_of(hooks.db, tenant, boss.user_id), "admin")
    assert (await (await hooks.api(boss)).post(ENDPOINTS, json=body, headers=key())).status_code == 201


async def test_events_before_a_suspension_wait_for_the_business(hooks: Hooks) -> None:
    """رله در مستأجر معلق تحویل را می‌سازد، ولی فرستادن تا فعال شدن دوبارهٔ کسب‌وکار می‌ماند."""
    await hooks.endpoint()
    await hooks.happen()
    set_status(hooks.db, hooks.tenant, TenantStatus.SUSPENDED)
    await hooks.go()
    assert hooks.sink.got == []
    assert [d["status"] for d in hooks.deliveries()] == ["pending"]
    set_status(hooks.db, hooks.tenant, TenantStatus.ACTIVE)
    await hooks.worker.work()
    assert len(hooks.sink.got) == 1


async def test_a_job_row_names_nothing(hooks: Hooks) -> None:
    await hooks.endpoint()
    await hooks.happen()
    await hooks.go()
    for row in rows(hooks.db, "SELECT row_to_json(j)::text AS t FROM core.job j WHERE tenant_id = %s", hooks.tenant.id):
        assert "127.0.0.1" not in row["t"]
        assert set(json.loads(row["t"])["payload"]) == {"delivery_id"}


async def test_an_hour_long_wait_is_kept(hooks: Hooks) -> None:
    """سررسید تلاش بعدی همان زمان کار صف است."""
    await hooks.endpoint()
    hooks.sink.answers = [500]
    await hooks.happen()
    await hooks.go()
    hooks.alter("UPDATE core.webhook_delivery SET attempts = 3 WHERE tenant_id = %s", hooks.tenant.id)
    await hooks.next_round()
    [delivery] = hooks.deliveries()
    [job] = rows(hooks.db, "SELECT run_after FROM core.job WHERE tenant_id = %s AND status = 'queued'", hooks.tenant.id)
    assert delivery["next_attempt_at"] == job["run_after"]
    wait = delivery["next_attempt_at"] - SystemClock().now()
    assert timedelta(hours=1, minutes=58) < wait < timedelta(hours=2, minutes=1)
