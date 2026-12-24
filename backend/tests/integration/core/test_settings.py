"""رجیستر تنظیمات: نوع، سطح، سقف، تاریخچه و مسیرهای HTTP (INV-SET-01 تا 03)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from datetime import date, time, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from tests.support.concurrency import failures, race
from tests.support.database import Database
from tests.support.http import EdgeUnderTest, serving
from tests.support.problems import raises_problem
from tests.support.runtime import rows
from tests.support.scopes import allow_scopes
from tests.support.settings import FIRST, define, entitle, history, replacing, scoped, store
from tests.support.tenants import SeedTenant, add_member, ctx_for

from hesabketab.core.api.audit import BUSINESS_HOURS, BusinessHours
from hesabketab.core.api.settings import Level, SettingKey, SettingScope, SettingsService
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import UnitOfWork, unit_of_work
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.settings import Settings

pytestmark = pytest.mark.db
SETTINGS = "/api/v1/core/settings"
MINE = "/api/v1/me/settings"
MANAGER = {"core.setting.read", "core.setting.manage", "core.setting.self", "core.numbering.manage"}
LOCALE = SettingKey.text("core.locale")
WINDOW = SettingKey.integer("core.numbering.device_window")
SERVICE = SettingsService()
Allow = Callable[..., Any]


@pytest.fixture
async def edge(app_settings: Settings) -> AsyncIterator[EdgeUnderTest]:
    async with serving(app_settings) as served:
        yield served


@pytest.fixture
async def api(edge: EdgeUnderTest, tenant_a: SeedTenant, allow_permissions: Allow) -> httpx.AsyncClient:
    allow_permissions(MANAGER)
    return await edge.client(tenant_a.owner)


def code_of(response: httpx.Response) -> tuple[int, str]:
    """وضعیت و دقیق‌ترین کد: کد فیلد اگر باشد، وگرنه کد خود پاسخ."""
    body = response.json()
    return response.status_code, body["errors"][0]["code"] if body.get("errors") else body["code"]


def by_key(response: httpx.Response) -> dict[str, dict[str, Any]]:
    assert response.status_code == 200, response.text
    return {row["key"]: row for row in response.json()["data"]}


# ---------------------------------------------------------------- پایگاه داده


@pytest.mark.inv("INV-SET-01")
def test_the_table_refuses_a_wrong_value_by_itself(db: Database, tenant_a: SeedTenant) -> None:
    """اسکریپت مهاجرت یا کد فراموشکار هم از همین در رد نمی‌شود."""
    company, branch = tenant_a.company_id, tenant_a.branch_id
    tenant = SettingScope(Level.TENANT)
    retired = define(db, "int", 1, deprecated_at="2026-01-01")
    refused: list[tuple[str, SettingScope, Any, str]] = [
        ("core.locale", tenant, "fr-FR", "HK_SETTING_TYPE"),
        ("core.locale", SettingScope(Level.COMPANY, company), "en-US", "HK_SETTING_LEVEL"),
        ("core.numbering.device_window", tenant, 99, "HK_SETTING_TYPE"),
        ("core.numbering.device_window", tenant, "۲۰۰", "HK_SETTING_TYPE"),
        ("core.numbering.device_window", tenant, 200.5, "HK_SETTING_TYPE"),
        (retired, tenant, 2, "HK_SETTING_DEPRECATED"),
        ("core.numbering.device_window", SettingScope(Level.BRANCH, None, branch), 200, "check constraint"),
        ("core.numbering.device_window", SettingScope(Level.TENANT, company), 200, "check constraint"),
        ("core.numbering.device_window", SettingScope(Level.COMPANY, uuid4()), 200, "foreign key"),
        ("core.unknown", tenant, 1, "case not found|foreign key"),
    ]
    for key, scope, value, message in refused:
        with scoped(db, tenant_a.id) as conn, pytest.raises(psycopg.Error, match=message):
            store(conn, tenant_a.id, key, scope, value)
    with scoped(db, tenant_a.id) as conn:
        store(conn, tenant_a.id, "core.numbering.device_window", tenant, 200)
        with pytest.raises(psycopg.errors.UniqueViolation):
            store(conn, tenant_a.id, "core.numbering.device_window", tenant, 300)


@pytest.mark.inv("INV-SET-02")
async def test_every_change_leaves_one_row_of_history(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, allow_permissions: Allow
) -> None:
    allow_permissions(MANAGER)

    async def write(value: int | None, version: int | None) -> int | None:
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            if value is None:
                assert version is not None
                await SERVICE.reset(uow, WINDOW, level=Level.TENANT, expected_version=version)
                return None
            return await SERVICE.set(uow, WINDOW, value, level=Level.TENANT, expected_version=version)

    assert await write(200, None) == 1
    assert await write(300, 1) == 2
    assert await write(300, 2) == 2  # همان مقدار: نه نسخه، نه تاریخچه، نه رویداد
    assert await write(None, 2) is None
    assert await write(400, None) == 4  # ردیف تازه با شناسهٔ تازه؛ نسخه ادامه می‌یابد
    found = history(db, tenant_a.id, WINDOW.name)
    assert [(r["op"], r["old_value"], r["new_value"], r["version"]) for r in found] == [
        ("insert", None, 200, 1),
        ("update", 200, 300, 2),
        ("delete", 300, None, 3),
        ("insert", None, 400, 4),
    ]
    assert len({r["setting_id"] for r in found}) == 2
    assert {r["changed_by"] for r in found} == {tenant_a.owner.user_id}
    for statement in ("UPDATE core.setting_history SET new_value = '1'", "DELETE FROM core.setting_history"):
        with db.admin() as conn, pytest.raises(psycopg.Error, match="HK_IMMUTABLE"):
            conn.execute(statement + " WHERE tenant_id = %s", (tenant_a.id,))
    audited = "SELECT action FROM core.audit_log WHERE tenant_id = %s ORDER BY seq"
    actions = [r["action"] for r in rows(db, audited, tenant_a.id)]
    assert actions == ["core.setting.update", "core.setting.update", "core.setting.reset", "core.setting.update"]
    events = rows(db, "SELECT payload FROM core.outbox_event WHERE tenant_id = %s ORDER BY id", tenant_a.id)
    assert [e["payload"]["version"] for e in events] == [1, 2, 3, 4]


@pytest.mark.inv("INV-SET-02")
async def test_a_version_read_before_a_reset_does_not_overwrite_what_came_after(
    api: httpx.AsyncClient, edge: EdgeUnderTest, db: Database, tenant_a: SeedTenant
) -> None:
    """مدیر الف نسخهٔ ۱ را می‌خواند؛ مدیر ب مقدار را برمی‌دارد و مقدار دیگری می‌گذارد؛ ذخیرهٔ الف باید رد شود."""
    path = f"{SETTINGS}/{WINDOW.name}"
    other = await edge.client(add_member(db, tenant_a, "peer"))
    at = {"level": "tenant"}
    seen = (await api.put(path, json=at | {"value": 500}, headers=FIRST)).json()["row_version"]
    assert (await other.delete(path, params=at, headers=replacing(seen))).status_code == 204
    again = await other.put(path, json=at | {"value": 900}, headers=FIRST)
    assert (again.status_code, again.json()["row_version"]) == (200, 3)
    for late in (
        await api.put(path, json=at | {"value": 600}, headers=replacing(seen)),
        await api.delete(path, params=at, headers=replacing(seen)),
    ):
        assert code_of(late) == (412, "core.concurrency.stale")
    assert by_key(await api.get(SETTINGS))[WINDOW.name]["value"] == 900
    # شخص دیگر در سطح خودش شمارش خودش را دارد
    mine = await api.put(f"{MINE}/{LOCALE.name}", json={"value": "en-US"}, headers=FIRST)
    assert mine.json()["row_version"] == 1


@pytest.mark.inv("INV-SET-02")
def test_the_history_never_has_one_version_twice(db: Database, tenant_a: SeedTenant) -> None:
    """خود جدول هم تکرار را رد می‌کند، حتی در سطح مستأجر که شرکت و شعبه و کاربر خالی‌اند."""
    with scoped(db, tenant_a.id) as conn:
        store(conn, tenant_a.id, WINDOW.name, SettingScope(Level.TENANT), 500)
        with pytest.raises(psycopg.errors.UniqueViolation, match="setting_history_version_uniq"):
            conn.execute(
                "INSERT INTO core.setting_history (tenant_id, setting_id, setting_key, level, op, new_value, version)"
                " VALUES (%s, %s, %s, 'tenant', 'insert', '1', 1)",
                (tenant_a.id, uuid4(), WINDOW.name),
            )
        conn.rollback()


async def test_a_write_says_which_version_it_replaces(api: httpx.AsyncClient) -> None:
    """نسخه در سرآیند است، نه در بدنه؛ نبودش ۴۲۸ و ناهمخوانی‌اش ۴۱۲ است."""
    shared, mine = f"{SETTINGS}/{LOCALE.name}", f"{MINE}/{LOCALE.name}"
    for path, body in ((shared, {"level": "tenant", "value": "en-US"}), (mine, {"value": "en-US"})):
        assert code_of(await api.put(path, json=body)) == (428, "core.concurrency.precondition_required")
        for wrong in ({"If-Match": '"1"'}, {"If-Match": "*"}, {"If-None-Match": '"1"'}, FIRST | replacing(1)):
            assert code_of(await api.put(path, json=body, headers=wrong)) == (412, "core.concurrency.stale"), wrong
        in_body = await api.put(path, json=body | {"row_version": 1}, headers=FIRST)
        assert in_body.status_code == 422
        assert (await api.put(path, json=body, headers=FIRST)).json()["row_version"] == 1
        assert code_of(await api.put(path, json=body, headers=FIRST)) == (412, "core.concurrency.stale")
        changed = await api.put(path, json=body | {"value": "fa-IR"}, headers=replacing(1))
        assert (changed.status_code, changed.json()["row_version"]) == (200, 2)


@pytest.mark.inv("INV-SET-02")
async def test_two_managers_at_once_do_not_overwrite_each_other(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, allow_permissions: Allow
) -> None:
    allow_permissions(MANAGER)

    async def write(index: int, version: int | None) -> int:
        value = 1000 + index + 100 * (version or 0)
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            return await SERVICE.set(uow, WINDOW, value, level=Level.TENANT, expected_version=version)

    for version in (None, 1):
        found = await race(6, lambda index, v=version: write(index, v))  # type: ignore[misc]
        lost = failures(found)
        assert len(lost) == 5
        assert {e.code for e in lost if isinstance(e, ProblemError)} == {ErrorCode.CONCURRENCY_STALE}
    assert [r["version"] for r in history(db, tenant_a.id, WINDOW.name)] == [1, 2]


# ---------------------------------------------------------------- سقف پلتفرم


@pytest.mark.inv("INV-SET-01", "INV-SET-03")
async def test_a_lowered_platform_cap_cuts_the_value_a_tenant_stored_before(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant
) -> None:
    key = define(db, "int", 72, min_value=1, max_value=168, platform_cap_key="test.offline_hours")
    limits = {"level": "tenant", "value": 100}

    async def shown() -> tuple[Any, str, int | None]:
        row = by_key(await api.get(SETTINGS))[key]
        return row["value"], row["source"], row["platform_cap"]

    def cap(limit: int | None, *, enabled: bool = True) -> None:
        with db.admin() as conn:
            entitle(conn, tenant_a.id, "test.offline_hours", limit, enabled=enabled)

    assert await shown() == (72, "default", None)
    cap(120)
    assert await shown() == (120, "platform", 120)  # عدد صاحب پلتفرم پیش‌فرض همه است
    above = await api.put(f"{SETTINGS}/{key}", json={"level": "tenant", "value": 121}, headers=FIRST)
    assert code_of(above) == (422, "core.setting.above_platform_cap")
    assert above.json()["errors"][0]["pointer"] == "/value"
    assert (await api.put(f"{SETTINGS}/{key}", json=limits, headers=FIRST)).status_code == 200
    assert await shown() == (100, "tenant", 120)
    cap(48)  # صاحب پلتفرم پایین می‌آورد: بی هیچ نوشتنی اثر دارد
    assert await shown() == (48, "platform", 48)
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.READ) as uow:
        assert await SERVICE.get(uow, SettingKey.integer(key)) == 48
    cap(48, enabled=False)
    assert await shown() == (100, "tenant", None)
    assert [r["new_value"] for r in history(db, tenant_a.id, key)] == [100]


# ---------------------------------------------------------------- کلید نوع‌دار


class Colour(StrEnum):
    RED = "red"
    BLUE = "blue"


async def test_typed_keys_round_trip_through_the_service(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, allow_permissions: Allow
) -> None:
    allow_permissions(MANAGER)
    samples: list[tuple[SettingKey[Any], Any, Any]] = [
        (SettingKey.boolean(define(db, "bool", default=False)), False, True),
        (SettingKey.decimal(define(db, "decimal", "0")), Decimal(0), Decimal("12.5000")),
        (SettingKey.date(define(db, "date", "2026-03-21")), date(2026, 3, 21), date(2028, 2, 29)),
        (SettingKey.duration(define(db, "duration_s", 60)), timedelta(minutes=1), timedelta(days=2)),
        (SettingKey.enum(define(db, "enum", "red", enum_values=["red", "blue"]), Colour), Colour.RED, Colour.BLUE),
        (SettingKey.text(define(db, "text", "", max_length=20)), "", "متن ۱۲۳"),
        (BUSINESS_HOURS, BusinessHours(start=time(8), end=time(20), weekend=[5]),
         BusinessHours(start=time(9, 30), end=time(9, 30), weekend=[])),
    ]  # fmt: skip
    for key, default, changed in samples:
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            assert await SERVICE.get(uow, key) == default, key.name
            await SERVICE.set(uow, key, changed, level=Level.TENANT)
            assert await SERVICE.get(uow, key) == changed, key.name  # کش همین تراکنش تازه شده است
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.READ) as uow:
            found = await SERVICE.get(uow, key)
            assert (found, type(found)) == (changed, type(changed))


async def test_a_value_is_read_once_in_a_transaction(
    db: Database, uow: UnitOfWork, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []
    service = SettingsService()
    original = service._settings.effective

    async def counting(uow: UnitOfWork, key: str, **place: Any) -> Any:
        asked.append(key)
        return await original(uow, key, **place)

    monkeypatch.setattr(service._settings, "effective", counting)
    for _ in range(3):
        assert await service.get(uow, WINDOW) == 10_000
        assert await service.get(uow, WINDOW, company_id=uuid4()) == 10_000
    assert len(asked) == 4  # یک بار بی شرکت؛ و سه شرکت متفاوت
    with pytest.raises(LookupError, match=r"core\.no_such"):
        await service.get(uow, SettingKey.integer("core.no_such"))


@pytest.mark.inv("INV-SET-03")
async def test_a_value_read_before_a_write_is_not_answered_after_it(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, allow_permissions: Allow
) -> None:
    """کش مال تراکنش است، نه مال یک نمونهٔ سرویس؛ و نوشتنی که با savepoint برگشت در آن نمی‌ماند."""
    allow_permissions(MANAGER)
    reader, writer = SettingsService(), SettingsService()
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        assert await reader.get(uow, WINDOW) == 10_000
        await writer.set(uow, WINDOW, 500, level=Level.TENANT)
        assert await reader.get(uow, WINDOW) == 500
        with raises_problem(ErrorCode.CONCURRENCY_STALE):
            async with uow.savepoint():
                await writer.set(uow, WINDOW, 700, level=Level.TENANT, expected_version=1)
                assert await reader.get(uow, WINDOW) == 700
                await writer.set(uow, WINDOW, 800, level=Level.TENANT, expected_version=1)
        assert await reader.get(uow, WINDOW) == 500
        await writer.reset(uow, WINDOW, level=Level.TENANT, expected_version=1)
        assert await reader.get(uow, WINDOW) == 10_000


async def test_nobody_writes_the_choice_of_another_person(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, allow_permissions: Allow
) -> None:
    allow_permissions(MANAGER)
    peer = add_member(db, tenant_a, "peer")
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        with raises_problem(ErrorCode.AUTH_FORBIDDEN):
            await SERVICE.set(uow, LOCALE, "en-US", level=Level.USER, user_id=peer.user_id)
        await SERVICE.set(uow, LOCALE, "en-US", level=Level.USER, user_id=tenant_a.owner.user_id)
        assert await SERVICE.get(uow, LOCALE, user_id=peer.user_id) == "fa-IR"
        assert await SERVICE.get(uow, LOCALE, user_id=tenant_a.owner.user_id) == "en-US"
        await SERVICE.set(uow, WINDOW, 500, level=Level.TENANT)
    recorded = "SELECT details FROM core.audit_log WHERE tenant_id = %s AND action = 'core.setting.update' ORDER BY seq"
    assert [json.loads(row["details"]) for row in rows(db, recorded, tenant_a.id)] == [
        {"key": LOCALE.name, "level": "user"},  # خواندن ممیزی سلیقهٔ شخص دیگر را فاش نمی‌کند
        {"key": WINDOW.name, "level": "tenant", "changes": {"value": [None, 500]}},
    ]


# ---------------------------------------------------------------- HTTP


async def test_a_value_is_inherited_overridden_and_removed(api: httpx.AsyncClient, tenant_a: SeedTenant) -> None:
    path = f"{SETTINGS}/{WINDOW.name}"
    company = {"company_id": str(tenant_a.company_id)}
    branch = company | {"branch_id": str(tenant_a.branch_id)}

    async def shown(params: dict[str, str]) -> tuple[Any, str, list[str]]:
        row = by_key(await api.get(SETTINGS, params=params))[WINDOW.name]
        return row["value"], row["source"], [s["level"] for s in row["stored"]]

    assert await shown(branch) == (10_000, "default", [])
    created = await api.put(path, json={"level": "tenant", "value": 500}, headers=FIRST)
    assert (created.status_code, created.json()["row_version"]) == (200, 1), created.text
    at_company = await api.put(path, json={"level": "company", "value": 600} | company, headers=FIRST)
    assert at_company.status_code == 200
    assert await shown(branch) == (600, "company", ["tenant", "company"])
    at_branch = await api.put(path, json={"level": "branch", "value": 700} | branch, headers=FIRST)
    assert at_branch.status_code == 200
    assert await shown(branch) == (700, "branch", ["tenant", "company", "branch"])
    assert await shown(company) == (600, "company", ["tenant", "company"])
    assert await shown({}) == (500, "tenant", ["tenant"])

    stale = await api.put(path, json={"level": "tenant", "value": 501}, headers=FIRST)  # خیال کرد مقداری نیست
    assert code_of(stale) == (412, "core.concurrency.stale")
    where = {"level": "branch"} | branch
    assert (await api.delete(path, params=where)).status_code == 428
    assert (await api.delete(path, params=where, headers={"If-Match": '"9"'})).status_code == 412
    assert (await api.delete(path, params=where, headers={"If-Match": '"1"'})).status_code == 204
    assert (await api.delete(path, params=where, headers={"If-Match": '"1"'})).status_code == 404
    assert await shown(branch) == (600, "company", ["tenant", "company"])

    log = (await api.get(f"{path}/history")).json()["data"]
    assert [(r["level"], r["op"], r["old_value"], r["new_value"]) for r in log] == [
        ("branch", "delete", 700, None),
        ("branch", "insert", None, 700),
        ("company", "insert", None, 600),
        ("tenant", "insert", None, 500),
    ]
    assert {r["changed_by"] for r in log} == {str(tenant_a.owner.user_id)}


async def test_a_put_replayed_with_its_key_is_answered_from_memory(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant
) -> None:
    path, headers = f"{SETTINGS}/{WINDOW.name}", FIRST | {"Idempotency-Key": "settings-test-replay"}
    first = await api.put(path, json={"level": "tenant", "value": 500}, headers=headers)
    second = await api.put(path, json={"level": "tenant", "value": 500}, headers=headers)
    assert first.status_code == second.status_code == 200
    assert (second.json(), second.headers["Idempotent-Replayed"]) == (first.json(), "true")
    assert len(history(db, tenant_a.id, WINDOW.name)) == 1


@pytest.mark.parametrize(
    ("key", "body", "expected", "pointer"),
    [
        ("core.locale", {"level": "tenant", "value": "fr-FR"}, "core.setting.invalid_value", "/value"),
        ("core.locale", {"level": "company", "value": "en-US"}, "core.setting.level_not_allowed", "/level"),
        ("core.numbering.device_window", {"level": "tenant", "value": "۲۰۰"}, "core.setting.invalid_value", "/value"),
        ("core.numbering.device_window", {"level": "tenant", "value": True}, "core.setting.invalid_value", "/value"),
        ("core.numbering.device_window", {"level": "tenant", "value": 10**30}, "core.setting.invalid_value", "/value"),
        ("core.numbering.device_window", {"level": "branch", "value": 200}, "core.setting.level_not_allowed", "/level"),
        ("core.audit.business_hours", {"level": "tenant", "value": {"start": "8", "end": "20:00", "weekend": [8]}},
         "core.setting.invalid_value", "/value/start"),
        ("core.audit.business_hours", {"level": "tenant", "value": {"start": "08:00"}},
         "core.setting.invalid_value", "/value/end"),
    ],
)  # fmt: skip
async def test_a_refused_value_names_the_field(
    api: httpx.AsyncClient, tenant_a: SeedTenant, key: str, body: dict[str, Any], expected: str, pointer: str
) -> None:
    if body["level"] == "company" and key == "core.locale":
        body = body | {"company_id": str(tenant_a.company_id)}
    response = await api.put(f"{SETTINGS}/{key}", json=body, headers=FIRST)
    assert response.status_code == 422, response.text
    assert (expected, pointer) in [(e["code"], e["pointer"]) for e in response.json()["errors"]]


async def test_text_that_postgres_cannot_keep_is_a_refused_value(api: httpx.AsyncClient, db: Database) -> None:
    key = define(db, "text", "")
    headers = FIRST | {"Content-Type": "application/json"}
    for body in (b'{"level": "tenant", "value": "a\\u0000b"}', b'{"level": "tenant", "value": "\\ud800"}'):
        response = await api.put(f"{SETTINGS}/{key}", content=body, headers=headers)
        assert response.status_code == 422, response.text


async def test_a_secret_is_never_shown(api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant) -> None:
    key = define(db, "secret_ref", "secret://none")
    path, reference = f"{SETTINGS}/{key}", "secret://sms/account-7"
    answers = [
        await api.put(path, json={"level": "tenant", "value": reference}, headers=FIRST),
        await api.get(SETTINGS),
        await api.get(f"{path}/history"),
    ]
    assert [r.status_code for r in answers] == [200, 200, 200]
    assert not any("account-7" in r.text for r in answers)
    assert answers[0].json()["value"] == by_key(answers[1])[key]["value"] == "***"
    [audited] = rows(db, "SELECT details FROM core.audit_log WHERE tenant_id = %s", tenant_a.id)
    [event] = rows(db, "SELECT payload FROM core.outbox_event WHERE tenant_id = %s", tenant_a.id)
    assert "account-7" not in audited["details"] + str(event["payload"])


async def test_a_setting_with_its_own_read_permission_is_seen_only_by_its_holder(
    api: httpx.AsyncClient, db: Database, allow_permissions: Allow
) -> None:
    key = define(db, "int", 1, read_permission="core.audit.read", write_permission="core.audit.export")
    assert key not in by_key(await api.get(SETTINGS))
    assert code_of(await api.get(f"{SETTINGS}/{key}/history")) == (403, "core.auth.forbidden")
    denied = await api.put(f"{SETTINGS}/{key}", json={"level": "tenant", "value": 2}, headers=FIRST)
    assert code_of(denied) == (403, "core.auth.forbidden")
    allow_permissions(MANAGER | {"core.audit.read", "core.audit.export"})
    assert by_key(await api.get(SETTINGS))[key]["value"] == 1
    allowed = await api.put(f"{SETTINGS}/{key}", json={"level": "tenant", "value": 2}, headers=FIRST)
    assert allowed.status_code == 200
    assert (await api.get(f"{SETTINGS}/{key}/history")).json()["data"][0]["new_value"] == 2


async def test_definitions_tell_a_form_everything_it_needs(api: httpx.AsyncClient) -> None:
    found = by_key(await api.get(f"{SETTINGS}/definitions"))
    window = found["core.numbering.device_window"]
    assert (window["min_value"], window["max_value"], window["default_value"]) == ("100", "1000000", 10_000)
    assert (window["allowed_levels"], window["write_permission"]) == (
        ["tenant", "company", "branch"],
        "core.numbering.manage",
    )
    assert found["core.locale"]["enum_values"] == ["fa-IR", "en-US"]
    assert found["core.audit.business_hours"]["json_schema"]["required"] == ["start", "end", "weekend"]


async def test_personal_settings(
    api: httpx.AsyncClient, edge: EdgeUnderTest, db: Database, tenant_a: SeedTenant
) -> None:
    path = f"{MINE}/core.amount_display_unit"
    company = {"company_id": str(tenant_a.company_id)}
    assert (await api.get(path)).json() | {"stored": None} == {
        "key": "core.amount_display_unit", "value": "IRR", "source": "default", "default_value": "IRR",
        "platform_cap": None, "stored": None,
    }  # fmt: skip
    body = {"level": "company", "value": "IRT"} | company
    shared = await api.put(f"{SETTINGS}/core.amount_display_unit", json=body, headers=FIRST)
    assert shared.status_code == 200
    seen = (await api.get(path, params=company)).json()
    assert (seen["value"], seen["source"]) == ("IRT", "company")
    mine = await api.put(path, json={"value": "IRR"}, headers=FIRST)
    assert (mine.status_code, mine.json()["row_version"], mine.json()["level"]) == (200, 1, "user"), mine.text
    seen = (await api.get(path, params=company)).json()
    assert (seen["value"], seen["source"]) == ("IRR", "user")
    # کسی دیگر آن را نه می‌بیند نه از آن اثر می‌گیرد؛ در تاریخچهٔ مدیر هم نیست
    peer = await edge.client(add_member(db, tenant_a, "peer"))
    other = (await peer.get(path, params=company)).json()
    assert (other["value"], other["source"], other["stored"]) == ("IRT", "company", [])
    assert [s["level"] for s in seen["stored"]] == ["user"]  # مقدار ذخیره‌شدهٔ شرکت کار صفحهٔ تنظیمات است
    listed = by_key(await api.get(SETTINGS, params=company))["core.amount_display_unit"]
    assert [s["level"] for s in listed["stored"]] == ["company"]
    log = (await api.get(f"{SETTINGS}/core.amount_display_unit/history")).json()["data"]
    assert [r["level"] for r in log] == ["company"]
    assert (await api.delete(path, headers={"If-Match": '"1"'})).status_code == 204
    assert (await api.get(path, params=company)).json()["source"] == "company"
    refused = await api.put(f"{MINE}/core.numbering.device_window", json={"value": 200}, headers=FIRST)
    assert code_of(refused) == (422, "core.setting.level_not_allowed")
    assert code_of(await api.get(f"{MINE}/core.unknown")) == (404, "core.resource.not_found")


async def test_permission_scope_and_tenant_of_every_route(
    edge: EdgeUnderTest, api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant,
    allow_permissions: Allow,
) -> None:  # fmt: skip
    path = f"{SETTINGS}/{WINDOW.name}"
    company, branch = str(tenant_a.company_id), str(tenant_a.branch_id)
    at_company = {"level": "company", "company_id": company}
    assert (await api.put(path, json=at_company | {"value": 600}, headers=FIRST)).status_code == 200

    async def every(client: httpx.AsyncClient) -> list[tuple[int, str]]:
        return [
            code_of(await client.get(SETTINGS, params={"company_id": company})),
            code_of(await client.get(SETTINGS, params={"company_id": company, "branch_id": branch})),
            code_of(await client.put(path, json=at_company | {"value": 700}, headers=replacing(1))),
            code_of(await client.delete(path, params=at_company, headers={"If-Match": '"1"'})),
        ]

    foreigner = await edge.client(tenant_b.owner)
    assert set(await every(foreigner)) == {(404, "core.resource.not_found")}
    assert (await foreigner.get(f"{path}/history")).json()["data"] == []
    mixed = {"company_id": str(tenant_b.company_id), "branch_id": branch}  # شرکت خودش و شعبهٔ دیگری
    assert code_of(await foreigner.get(SETTINGS, params=mixed))[0] == 404
    assert code_of(await foreigner.get(SETTINGS, params={"branch_id": branch}))[0] == 422

    allow_permissions(MANAGER, scopes={"company_id": [uuid4()]})
    outside = await every(await edge.client(tenant_a.owner))
    assert [status for status, _ in outside] == [404, 404, 403, 403]
    assert (await api.get(SETTINGS)).status_code == 403  # کاربر محدود باید شرکتش را نام ببرد
    assert (await api.get(f"{path}/history")).json()["data"] == []

    allow_permissions({"core.numbering.read"})
    nobody = await edge.client(tenant_a.owner)
    me = f"{MINE}/core.locale"
    denied = [*await every(nobody)] + [
        code_of(r)
        for r in (
            await nobody.get(f"{SETTINGS}/definitions"),
            await nobody.get(f"{path}/history"),
            await nobody.get(me),
            await nobody.put(me, json={"value": "en-US"}, headers=FIRST),
            await nobody.delete(me, headers={"If-Match": '"1"'}),
        )
    ]
    assert set(denied) == {(403, "core.auth.forbidden")}
    [stored] = rows(db, "SELECT value, row_version FROM core.setting_value WHERE tenant_id = %s", tenant_a.id)
    assert stored == {"value": 600, "row_version": 1}


async def test_personal_settings_show_no_value_of_a_company_the_user_cannot_see(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant, allow_permissions: Allow,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """`core.setting.self` را همهٔ اعضا دارند؛ نباید راه خواندن تنظیم شرکت دیگر یا تنظیم محرمانه شود."""
    path, company = f"{MINE}/core.amount_display_unit", {"company_id": str(tenant_a.company_id)}
    in_company = {"level": "company", "value": "IRT"} | company
    assert (await api.put(f"{SETTINGS}/core.amount_display_unit", json=in_company, headers=FIRST)).status_code == 200
    allow_scopes(allow_permissions, monkeypatch, {"core.setting.self": None, "core.setting.read": uuid4()})
    assert code_of(await api.get(path, params=company)) == (404, "core.resource.not_found")
    assert (await api.get(path)).json()["value"] == "IRR"
    allow_scopes(allow_permissions, monkeypatch, {"core.setting.self": None})  # عضو ساده بی مجوز دیدن تنظیمات هیچ شرکتی
    assert code_of(await api.get(path, params=company)) == (403, "core.auth.forbidden")
    allow_scopes(allow_permissions, monkeypatch, {"core.setting.self": None, "core.setting.read": tenant_a.company_id})
    assert (await api.get(path, params=company)).json()["value"] == "IRT"

    hidden = define(db, "int", 7, read_permission="core.audit.read")
    with scoped(db, tenant_a.id) as conn:
        store(conn, tenant_a.id, hidden, SettingScope(Level.TENANT), 8)
    refused = await api.get(f"{MINE}/{hidden}")
    assert code_of(refused) == (403, "core.auth.forbidden")
    allow_scopes(allow_permissions, monkeypatch, {"core.setting.self": None, "core.audit.read": None})
    assert (await api.get(f"{MINE}/{hidden}")).json()["value"] == 8


async def test_the_history_keeps_to_the_scope_of_both_permissions(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant, allow_permissions: Allow,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """کسی که تنظیمات همهٔ شرکت‌ها و ممیزی فقط یک شرکت را می‌بیند، تاریخچهٔ تنظیم ممیزی را فقط در همان شرکت می‌بیند."""
    key = define(db, "int", 1, read_permission="core.audit.read")
    with scoped(db, tenant_a.id) as conn:
        store(conn, tenant_a.id, key, SettingScope(Level.TENANT), 2)
        store(conn, tenant_a.id, key, SettingScope(Level.COMPANY, tenant_a.company_id), 3)
        store(conn, tenant_a.id, key, SettingScope(Level.BRANCH, tenant_a.company_id, tenant_a.branch_id), 4)

    async def seen(read: UUID | None, audit: UUID | None) -> list[Any]:
        allow_scopes(allow_permissions, monkeypatch, {"core.setting.read": read, "core.audit.read": audit})
        return sorted(r["new_value"] for r in (await api.get(f"{SETTINGS}/{key}/history")).json()["data"])

    assert await seen(None, None) == [2, 3, 4]
    assert await seen(None, tenant_a.company_id) == [3, 4]
    assert await seen(tenant_a.company_id, None) == [3, 4]
    assert await seen(tenant_a.company_id, uuid4()) == await seen(None, uuid4()) == []


@pytest.mark.inv("INV-API-08")
async def test_a_page_mark_of_one_setting_is_refused_by_another(api: httpx.AsyncClient) -> None:
    path = f"{SETTINGS}/{WINDOW.name}"
    for version, value in enumerate((500, 600, 700)):
        headers = FIRST if version == 0 else replacing(version)
        assert (await api.put(path, json={"level": "tenant", "value": value}, headers=headers)).status_code == 200
    page = (await api.get(f"{path}/history", params={"limit": 1})).json()["page"]
    rest = await api.get(f"{path}/history", params={"cursor": page["next_cursor"]})
    assert [r["new_value"] for r in rest.json()["data"]] == [600, 500]
    other = await api.get(f"{SETTINGS}/{LOCALE.name}/history", params={"cursor": page["next_cursor"]})
    assert code_of(other) == (400, "core.pagination.cursor_mismatch")


async def test_an_unknown_setting_is_not_found(api: httpx.AsyncClient) -> None:
    body = {"level": "tenant", "value": 1}
    for response in (
        await api.put(f"{SETTINGS}/core.unknown", json=body, headers=FIRST),
        await api.get(f"{SETTINGS}/core.unknown/history"),
        await api.delete(f"{SETTINGS}/core.unknown", params={"level": "tenant"}, headers={"If-Match": '"1"'}),
    ):
        assert code_of(response) == (404, "core.resource.not_found")


# ---------------------------------------------------------------- مدت نگهداری کلید تکرارناپذیری


async def test_the_retention_setting_only_lengthens_the_life_of_a_key(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant
) -> None:
    """`core.idempotency.retention_s` مستأجر کمینهٔ ۲۴ ساعت مسیر را کوتاه نمی‌کند، فقط بلندتر."""

    async def life(key: str) -> timedelta:
        body = {"level": "tenant", "value": 1000 + len(rows(db, _KEYS, tenant_a.id))}
        response = await api.put(f"{SETTINGS}/{WINDOW.name}", json=body, headers=before | {"Idempotency-Key": key})
        assert response.status_code == 200, response.text
        [row] = rows(db, _KEYS + " AND idem_key = %s", tenant_a.id, key)
        lifetime: timedelta = row["life"]
        return lifetime

    before = FIRST
    assert await life("retention-default-1") == timedelta(hours=24)
    before = replacing(1)
    retention = f"{SETTINGS}/core.idempotency.retention_s"
    week = await api.put(retention, json={"level": "tenant", "value": 7 * 86400}, headers=FIRST)
    assert week.status_code == 200, week.text
    assert await life("retention-week-0001") == timedelta(days=7)
    shorter = await api.put(retention, json={"level": "tenant", "value": 3600}, headers=replacing(1))
    assert code_of(shorter) == (422, "core.setting.invalid_value")


_KEYS = "SELECT expires_at - created_at AS life FROM core.idempotency_key WHERE tenant_id = %s"
