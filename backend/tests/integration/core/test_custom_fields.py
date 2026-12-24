"""تعریف فیلد سفارشی، مجوز فیلد، جست‌وجو و مسیرهای HTTP (INV-CF-01، INV-CF-02)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from sqlalchemy import Uuid, column, select, table
from sqlalchemy.dialects.postgresql import JSONB
from tests.support.authz import StandingRole
from tests.support.custom_fields import PARTY, add_field, add_party, field_def, scoped
from tests.support.database import Database
from tests.support.http import EdgeUnderTest, serving
from tests.support.problems import raises_problem
from tests.support.runtime import rows
from tests.support.settings import replacing
from tests.support.tenants import Member, SeedTenant, ctx_for, just_now

from hesabketab.core.api.custom_fields import CustomFieldFilter, CustomFieldService
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import UnitOfWork, unit_of_work
from hesabketab.kernel.http.authorizer import ScopeRef
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.http.listing import Op
from hesabketab.kernel.settings import Settings

pytestmark = pytest.mark.db
FIELDS = "/api/v1/core/custom-fields"
MANAGER = {"core.custom_field.manage", "core.custom_field.read"}
SERVICE = CustomFieldService()
Allow = Callable[..., Any]
_PARTY = table("party", column("id", Uuid), column("custom", JSONB), schema="parties")


@pytest.fixture
async def edge(app_settings: Settings) -> AsyncIterator[EdgeUnderTest]:
    async with serving(app_settings) as served:
        yield served


@pytest.fixture
async def api(edge: EdgeUnderTest, tenant_a: SeedTenant, members_can: Allow, worker: Member) -> httpx.AsyncClient:
    members_can(MANAGER)
    return await edge.client(worker)


def problem(response: httpx.Response) -> tuple[int, list[tuple[str, str]]]:
    body = response.json()
    return response.status_code, [(e["pointer"], e["code"]) for e in body.get("errors") or []] or [("", body["code"])]


def body(**values: Any) -> dict[str, Any]:
    return {"entity_type": PARTY, "code": "size", "label_fa": "اندازه", "data_type": "text"} | values


COLOURS = [{"code": "red", "label_fa": "قرمز"}, {"code": "blue", "label_fa": "آبی"}]


async def created(api: httpx.AsyncClient, **values: Any) -> dict[str, Any]:
    response = await api.post(FIELDS, json=body(**values))
    assert response.status_code == 201, response.text
    found: dict[str, Any] = response.json()
    return found


# ---------------------------------------------------------------- تعریف


@pytest.mark.inv("INV-CF-02")
async def test_a_field_is_created_read_listed_and_changed(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant
) -> None:
    headers = {"Idempotency-Key": "custom-field-test-1"}
    wanted = body(
        code="colour", label_fa="رنگ  كالا", data_type="enum", options=COLOURS, is_required=True, default_value="red"
    )
    response = await api.post(FIELDS, json=wanted, headers=headers)
    assert response.status_code == 201, response.text
    field = response.json()
    assert (field["label_fa"], field["status"], field["row_version"]) == ("رنگ کالا", "active", 1)
    assert response.headers["Location"] == f"{FIELDS}/{field['id']}"
    replay = await api.post(FIELDS, json=wanted, headers=headers)
    assert (replay.json(), replay.headers["Idempotent-Replayed"]) == (field, "true")
    assert (await api.get(f"{FIELDS}/{field['id']}")).json() == field
    await created(api, code="memo", data_type="long_text")
    listed = (await api.get(FIELDS, params={"entity_type": PARTY, "data_type": "enum"})).json()["data"]
    assert [f["code"] for f in listed] == ["colour"]

    path, version = f"{FIELDS}/{field['id']}", field["row_version"]
    more = [*COLOURS, {"code": "green", "label_fa": "سبز", "is_active": False}]
    changed = await api.patch(path, json={"options": more, "default_value": "blue"}, headers=replacing(version))
    assert changed.status_code == 200, changed.text
    assert (len(changed.json()["options"]), changed.json()["default_value"], changed.json()["row_version"]) == (
        3,
        "blue",
        2,
    )
    removed = await api.patch(path, json={"options": COLOURS}, headers=replacing(2))
    assert problem(removed) == (422, [("/options", "core.custom_field.definition_fixed")])
    stale = await api.patch(path, json={"position": 3}, headers=replacing(1))
    assert problem(stale) == (412, [("", "core.concurrency.stale")])
    unversioned = await api.patch(path, json={"position": 3})
    assert problem(unversioned) == (428, [("", "core.concurrency.precondition_required")])
    no_default = await api.patch(path, json={"default_value": None}, headers=replacing(2))
    assert problem(no_default) == (422, [("/default_value", "core.custom_field.invalid_value")])
    for fixed in ("data_type", "code", "entity_type", "ref_entity", "row_version"):  # در قرارداد تغییر نیستند
        assert (await api.patch(path, json={fixed: "text"}, headers=replacing(2))).status_code == 422
    same = await api.patch(path, json={"position": 0}, headers=replacing(2))
    assert (same.status_code, same.json()["row_version"]) == (200, 2)
    actions = rows(
        db, "SELECT action, details FROM core.audit_log WHERE resource_id = %s ORDER BY seq", UUID(field["id"])
    )
    assert [a["action"] for a in actions] == ["core.custom_field.create", "core.custom_field.update"]
    assert '"default_value":["red","blue"]' in actions[1]["details"]


@pytest.mark.inv("INV-CF-02")
def test_the_table_keeps_the_shape_of_a_field(db: Database, tenant_a: SeedTenant) -> None:
    field = field_def("colour", "enum", is_required=True, default_value="a")
    with scoped(db, tenant_a.id) as conn:
        add_field(conn, tenant_a.id, field)
    for change, message in (
        ("code = 'other'", "HK_CF_IMMUTABLE"),
        ("entity_type = 'catalog.item'", "HK_CF_IMMUTABLE"),
        ("data_type = 'text', options = NULL", "HK_CF_IMMUTABLE"),
        ("""options = '[{"code": "a", "label_fa": "x"}]'""", "HK_CF_OPTION_REMOVED"),
        ("default_value = NULL", "check constraint"),
        ("default_value = '\"zz\"'", "HK_CF_INVALID_VALUE"),
    ):
        with scoped(db, tenant_a.id) as conn, pytest.raises(psycopg.Error, match=message):
            conn.execute(f"UPDATE core.custom_field_def SET {change} WHERE id = %s", (field.id,))


@pytest.mark.parametrize(
    ("values", "pointer"),
    [
        ({"data_type": "enum"}, "/options"),
        ({"data_type": "enum", "options": [COLOURS[0], COLOURS[0]]}, "/options"),
        ({"options": COLOURS}, "/options"),
        ({"data_type": "ref"}, "/ref_entity"),
        ({"data_type": "ref", "ref_entity": "no.such"}, "/ref_entity"),
        ({"is_required": True}, "/default_value"),
        ({"data_type": "int", "default_value": "۵"}, "/default_value"),
        ({"max_length": 2, "default_value": "بزرگ"}, "/default_value"),
        ({"data_type": "int", "max_length": 5}, "/max_length"),
        ({"min_value": "1"}, "/min_value"),
        ({"data_type": "int", "min_value": "5", "max_value": "4"}, "/max_value"),
        ({"data_type": "int", "min_value": "0.2", "max_value": "0.8"}, "/max_value"),
        ({"data_type": "long_text", "is_indexed": True}, "/is_indexed"),
        ({"entity_type": "no.such"}, "/entity_type"),
        ({"code": "Size"}, "/code"),
        ({"label_fa": " \u200c "}, "/label_fa"),
        ({"read_permission": "no.such.permission"}, "/read_permission"),
        ({"write_permission": "no.such.permission"}, "/write_permission"),
    ],
)
async def test_a_wrong_definition_names_the_field(api: httpx.AsyncClient, values: dict[str, Any], pointer: str) -> None:
    status, errors = problem(await api.post(FIELDS, json=body(**values)))
    assert status == 422
    assert pointer in [p for p, _ in errors]


async def test_the_limit_counts_active_fields_even_when_two_are_added_at_once(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant
) -> None:
    with scoped(db, tenant_a.id) as conn:
        for n in range(49):
            add_field(conn, tenant_a.id, field_def(f"f{n}", "bool"))
        add_field(conn, tenant_a.id, field_def("retired", "bool", status="deprecated"))
    found = await asyncio.gather(*(api.post(FIELDS, json=body(code=f"new{n}")) for n in range(3)))
    assert sorted(r.status_code for r in found) == [201, 409, 409]
    refused = next(r for r in found if r.status_code == 409)
    assert (refused.json()["code"], refused.json()["params"]) == ("core.custom_field.limit_reached", {"max": 50})
    [retired] = (await api.get(FIELDS, params={"status": "deprecated"})).json()["data"]
    back = await api.patch(f"{FIELDS}/{retired['id']}", json={"status": "active"}, headers=replacing(1))
    assert problem(back) == (409, [("", "core.custom_field.limit_reached")])
    twice = await api.post(FIELDS, json=body(code="f1"))
    assert problem(twice)[0] == 409


async def test_the_code_of_a_field_is_used_once_per_record_type(api: httpx.AsyncClient) -> None:
    await created(api)
    assert problem(await api.post(FIELDS, json=body())) == (409, [("", "core.custom_field.code_taken")])
    await created(api, entity_type="catalog.item")


async def test_permission_and_tenant_of_every_route(
    edge: EdgeUnderTest,
    api: httpx.AsyncClient,
    tenant_b: SeedTenant,
    tenant_a: SeedTenant,
    members_can: Allow,
    worker: Member,
) -> None:
    field = await created(api)
    path, change, version = f"{FIELDS}/{field['id']}", {"position": 2}, replacing(1)
    foreigner = await edge.client(tenant_b.owner)
    for response in (await foreigner.get(path), await foreigner.patch(path, json=change, headers=version)):
        assert problem(response) == (404, [("", "core.resource.not_found")])
    assert (await foreigner.get(FIELDS)).json()["data"] == []
    assert (await foreigner.get(f"{FIELDS}/schema", params={"entity_type": PARTY})).json()["json_schema"][
        "properties"
    ] == {}
    members_can({"core.setting.read"})
    nobody = await edge.client(worker)
    denied = [
        await nobody.get(FIELDS),
        await nobody.post(FIELDS, json=body()),
        await nobody.get(path),
        await nobody.patch(path, json=change, headers=version),
        await nobody.get(f"{FIELDS}/schema", params={"entity_type": PARTY}),
    ]
    assert {problem(r)[0] for r in denied} == {403}
    members_can({"core.custom_field.read"})
    clerk = await edge.client(worker)
    assert (await clerk.get(f"{FIELDS}/schema", params={"entity_type": PARTY})).status_code == 200
    assert (await clerk.get(path)).status_code == 403


# ---------------------------------------------------------------- طرح و مجوز فیلد


async def test_the_schema_shows_only_what_this_user_may_see(
    api: httpx.AsyncClient, edge: EdgeUnderTest, tenant_a: SeedTenant, members_can: Allow, worker: Member
) -> None:
    await created(
        api,
        code="colour",
        data_type="enum",
        options=[*COLOURS, {"code": "old", "label_fa": "قدیمی", "is_active": False}],
    )
    await created(
        api, code="weight", data_type="decimal", min_value="0.5", is_required=True, default_value="1", position=1
    )
    await created(api, code="margin", data_type="decimal", read_permission="core.audit.read")
    await created(api, code="grade", data_type="int", write_permission="core.audit.read", max_value="5")
    retired = await created(api, code="gone")
    await api.patch(f"{FIELDS}/{retired['id']}", json={"status": "deprecated"}, headers=replacing(1))
    schema = (await api.get(f"{FIELDS}/schema", params={"entity_type": PARTY})).json()["json_schema"]
    assert (list(schema["properties"]), schema["required"]) == (["colour", "grade", "weight"], ["weight"])
    assert schema["additionalProperties"] is False
    assert schema["properties"]["colour"]["enum"] == ["red", "blue"]
    assert schema["properties"]["grade"] | {"title": ""} == {
        "type": "integer", "maximum": 5, "title": "", "x-hk-type": "int", "x-hk-label-en": None, "readOnly": True,
    }  # fmt: skip
    assert schema["properties"]["weight"]["x-hk-minimum"] == "0.5"
    members_can(MANAGER | {"core.audit.read"})
    auditor = await edge.client(worker)
    seen = (await auditor.get(f"{FIELDS}/schema", params={"entity_type": PARTY})).json()["json_schema"]["properties"]
    assert set(seen) == {"colour", "grade", "weight", "margin"}
    assert "readOnly" not in seen["grade"]
    assert (await api.get(f"{FIELDS}/schema", params={"entity_type": "no.such"})).status_code == 404


@pytest.mark.inv("INV-CF-01")
async def test_a_hidden_value_survives_an_edit_and_cannot_be_guessed(
    db_router: DbRouter, members_can: Allow, worker: Member
) -> None:
    defs = [
        field_def("size", "text"),
        field_def("margin", "decimal", read_permission="core.audit.read"),
        field_def("grade", "int", write_permission="core.audit.read"),
        field_def("kind", "enum", is_required=True, default_value="a"),
    ]
    stored = {"size": "M", "margin": "12.5", "grade": 3, "kind": "b"}
    members_can({"core.custom_field.read"})
    async with unit_of_work(ctx_for(worker), TxMode.WRITE) as uow:

        async def merge(incoming: dict[str, Any], current: dict[str, Any] | None = stored) -> dict[str, Any]:
            return await SERVICE.merge(uow, defs, incoming, current=current)

        assert await SERVICE.visible(uow, defs, stored) == {"size": "M", "grade": 3, "kind": "b"}
        assert await merge({"size": "L"}) == stored | {"size": "L"}
        assert await merge({"size": None, "kind": None}) == {"margin": "12.5", "grade": 3, "kind": "a"}
        assert await merge({"grade": 3, "size": "ك"}) == stored | {"size": "ک"}  # همان نمره، تغییر نیست
        for forbidden in ({"margin": "12.5"}, {"margin": "1"}, {"margin": None}, {"grade": 4}, {"grade": None}):
            with pytest.raises(ProblemError) as denied:
                await merge(forbidden)
            assert (denied.value.code, denied.value.params) == (
                ErrorCode.FIELD_WRITE_DENIED,
                {"field": next(iter(forbidden))},
            )
        assert await merge({"size": "S"}, current=None) == {"size": "S", "kind": "a"}
        with pytest.raises(ProblemError) as caught:
            await merge({"nope": 1, "size": "x" * 201, "kind": 5})
        assert {(e.pointer, e.code) for e in caught.value.errors or []} == {
            ("/custom/nope", "core.custom_field.unknown"),
            ("/custom/size", "core.custom_field.invalid_value"),
            ("/custom/kind", "core.custom_field.invalid_value"),
        }


@pytest.mark.inv("INV-AUTHZ-07")
async def test_inv_authz_07_a_custom_field_needs_all_that_its_permission_needs(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, members_can: Allow, worker: Member
) -> None:
    """حقوق در یک فیلد سفارشی همان حقوق است: دیدن و نوشتنش عامل دوم تازه می‌خواهد و رد شدنش در ممیزی می‌ماند."""
    salary = "payroll.salary.read"
    company = ScopeRef(company_id=tenant_a.company_id)
    defs = [field_def("size", "text"), field_def("pay", "decimal", read_permission=salary, write_permission=salary)]
    stored = {"size": "M", "pay": "900"}
    members_can({"core.custom_field.read"})
    for scope in (None, company):
        for change, mfa_at, code in (
            ({"pay": "1"}, None, ErrorCode.AUTH_MFA_STEP_UP_REQUIRED),
            ({"pay": "900"}, None, ErrorCode.AUTH_MFA_STEP_UP_REQUIRED),
            ({"pay": "1"}, just_now(), None),
            ({"size": "L"}, None, None),
        ):
            try:
                async with unit_of_work(ctx_for(tenant_a.owner, mfa_at=mfa_at), TxMode.WRITE) as uow:
                    await SERVICE.merge(uow, defs, change, current=stored, scope=scope)
                got = None
            except ProblemError as exc:
                got = exc.code
            assert got is code, (scope, change, mfa_at)
        async with unit_of_work(ctx_for(tenant_a.owner, mfa_at=None), TxMode.READ) as uow:
            assert await SERVICE.visible(uow, defs, stored, scope=scope) == {"size": "M"}
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.READ) as uow:
            assert await SERVICE.visible(uow, defs, stored, scope=scope) == stored
        with raises_problem(ErrorCode.FIELD_WRITE_DENIED) as caught:
            async with unit_of_work(ctx_for(worker), TxMode.WRITE) as uow:
                await SERVICE.merge(uow, defs, {"pay": "1"}, current=stored, scope=scope)
        assert caught.value.params == {"field": "pay"}
    refused = "SELECT action FROM core.audit_log WHERE tenant_id = %s AND outcome = 'denied'"
    assert [row["action"] for row in rows(db, refused, tenant_a.id)] == [salary, salary]


@pytest.mark.inv("INV-CF-01")
async def test_a_read_only_value_of_another_type_is_a_change(
    db_router: DbRouter, members_can: Allow, worker: Member
) -> None:
    """در پایتون 1 == True است؛ فیلد فقط‌خواندنی نباید با آن از نوع خودش بیرون برود."""
    locked = "core.audit.read"
    defs = [
        field_def("grade", "int", write_permission=locked),
        field_def("vip", "bool", write_permission=locked),
        field_def("tags", "multi_enum", write_permission=locked),
    ]
    stored = {"grade": 1, "vip": True, "tags": ["a"]}
    members_can({"core.custom_field.read"})
    async with unit_of_work(ctx_for(worker), TxMode.WRITE) as uow:
        assert await SERVICE.merge(uow, defs, dict(stored), current=stored) == stored
        for change in ({"grade": True}, {"grade": 1.0}, {"vip": 1}, {"tags": "a"}, {"tags": ["a", "b"]}):
            with raises_problem(ErrorCode.FIELD_WRITE_DENIED):
                await SERVICE.merge(uow, defs, change, current=stored)


@pytest.mark.inv("INV-CF-01")
async def test_a_field_opens_only_by_someone_who_may_see_it(
    api: httpx.AsyncClient, edge: EdgeUnderTest, tenant_a: SeedTenant, members_can: Allow, worker: Member
) -> None:
    """مدیر فیلدها که حقوق را نمی‌بیند نمی‌تواند مجوز خواندنش را بردارد و خودش آن را ببیند."""
    wanted = {"read_permission": "core.audit.read", "write_permission": "core.audit.verify"}
    field = await created(api, code="salary", data_type="decimal", **wanted)
    path = f"{FIELDS}/{field['id']}"
    for name in wanted:
        for value in (None, "core.custom_field.read"):
            refused = await api.patch(path, json={name: value}, headers=replacing(1))
            assert problem(refused) == (403, [("", "core.auth.forbidden")]), (name, value)
    same = await api.patch(path, json=wanted | {"position": 5}, headers=replacing(1))
    assert (same.status_code, same.json()["row_version"]) == (200, 2)  # همان مجوزها، تغییر نیست
    members_can(MANAGER | set(wanted.values()))
    auditor = await edge.client(worker)
    opened = await auditor.patch(path, json=dict.fromkeys(wanted), headers=replacing(2))
    assert opened.status_code == 200, opened.text
    assert (opened.json()["read_permission"], opened.json()["write_permission"]) == (None, None)
    # محدودتر کردن فیلد آزاد مجوز دیگری نمی‌خواهد
    members_can(MANAGER)
    closed = await (await edge.client(worker)).patch(path, json=wanted, headers=replacing(3))
    assert closed.status_code == 200, closed.text


async def test_an_old_value_outside_a_new_range_is_named_only_when_the_record_changes(
    db_router: DbRouter, tenant_a: SeedTenant, members_can: Allow
) -> None:
    defs = [field_def("size", "text"), field_def("grade", "int", max_value=Decimal(5))]
    members_can({"core.custom_field.read"})
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        stored = {"size": "M", "grade": 9}
        assert await SERVICE.merge(uow, defs, {"size": "M"}, current=stored) == stored
        with pytest.raises(ProblemError) as caught:
            await SERVICE.merge(uow, defs, {"size": "L"}, current=stored)
        assert [e.pointer for e in caught.value.errors or []] == ["/custom/grade"]
        assert await SERVICE.merge(uow, defs, {"size": "L", "grade": 5}, current=stored) == {"size": "L", "grade": 5}


# ---------------------------------------------------------------- جست‌وجو

STOCK: list[dict[str, Any]] = [
    {
        "text": "علی رضایی",
        "int": 5,
        "decimal": "10.50",
        "bool": True,
        "date": "2026-03-20",
        "enum": "a",
        "multi_enum": ["a", "b"],
    },
    {
        "text": "علی 100% پنبه",
        "int": 50,
        "decimal": "10.5",
        "bool": False,
        "date": "2026-03-21",
        "enum": "b",
        "multi_enum": ["b"],
    },
    {"text": "ALI", "int": -1, "decimal": "9", "date": "2027-01-01", "enum": "c", "multi_enum": []},
    {},
]
CASES: list[tuple[str, Op, Any, set[int]]] = [
    ("text", Op.EQ, "علي رضايي", {0}),
    ("text", Op.CONTAINS, "علي", {0, 1}),
    ("text", Op.CONTAINS, "0%", {1}),
    ("text", Op.CONTAINS, "_", set()),
    ("text", Op.STARTSWITH, "al", {2}),
    ("text", Op.IN, ["ali", "علی رضایی"], {0, 2}),
    ("int", Op.EQ, 5, {0}),
    ("int", Op.GTE, 5, {0, 1}),
    ("int", Op.LT, 0, {2}),
    ("int", Op.BETWEEN, [-1, 5], {0, 2}),
    ("decimal", Op.EQ, "10.500", {0, 1}),
    ("decimal", Op.GT, "9", {0, 1}),
    ("date", Op.BETWEEN, ["2026-03-21", "2026-12-31"], {1}),
    ("date", Op.LTE, "2026-03-20", {0}),
    ("bool", Op.EQ, False, {1}),
    ("enum", Op.IN, ["a", "c"], {0, 2}),
    ("multi_enum", Op.EQ, "b", {0, 1}),
    ("multi_enum", Op.IN, ["a", "c"], {0}),
    ("enum", Op.ISNULL, True, {3}),
    ("bool", Op.ISNULL, False, {0, 1}),
]


async def _search(uow: Any, field: Any, op: Op, value: Any) -> set[UUID]:
    asked = CustomFieldFilter(field, op, value, _PARTY.c.id, _PARTY.c.custom)
    clause = await SERVICE.filter_clause(uow, PARTY, asked)
    return set((await uow.session.scalars(select(_PARTY.c.id).where(clause))).all())


async def test_lists_filter_by_a_custom_field(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    indexed = {
        k: field_def(k, k, is_indexed=True) for k in ("text", "int", "decimal", "bool", "date", "enum", "multi_enum")
    }
    with scoped(db, tenant_a.id) as conn:
        for field in indexed.values():
            add_field(conn, tenant_a.id, field)
        parties = [add_party(conn, tenant_a, document) for document in STOCK]
    with scoped(db, tenant_b.id) as conn:
        add_field(conn, tenant_b.id, field_def("text", "text", is_indexed=True))
        add_party(conn, tenant_b, {"text": "علی رضایی"})
    plain = {k: field_def(k, k, id=f.id) for k, f in indexed.items()}
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.READ) as uow:
        for kind, op, value, expected in CASES:
            found = await _search(uow, indexed[kind], op, value)
            assert found == {parties[n] for n in expected}, (kind, op, value)
        # بی نمایه فقط برابری دقیق، از ایندکس GIN
        assert await _search(uow, plain["enum"], Op.IN, ["a", "c"]) == {parties[0], parties[2]}
        assert await _search(uow, plain["multi_enum"], Op.EQ, "b") == {parties[0], parties[1]}
        assert await _search(uow, plain["text"], Op.EQ, "علي رضايي") == {parties[0]}
        for asked in ("10.5", "10.500", "010.50"):  # عدد همان عدد است، با نمایه یا بی آن
            for field in (indexed["decimal"], plain["decimal"]):
                assert await _search(uow, field, Op.EQ, asked) == {parties[0], parties[1]}, (asked, field.is_indexed)


@pytest.mark.parametrize(
    ("kind", "is_indexed", "op", "value", "code"),
    [
        ("int", False, Op.GT, 5, "core.custom_field.not_filterable"),
        ("text", False, Op.CONTAINS, "x", "core.custom_field.not_filterable"),
        ("bool", True, Op.GT, True, "core.custom_field.not_filterable"),
        ("enum", True, Op.CONTAINS, "a", "core.custom_field.not_filterable"),
        ("int", True, Op.EQ, "5", "core.validation.invalid"),
        ("int", True, Op.BETWEEN, [1], "core.validation.invalid"),
        ("date", True, Op.EQ, "1405-01-01x", "core.validation.invalid"),
        ("enum", True, Op.EQ, "zz", "core.validation.invalid"),
        ("text", True, Op.CONTAINS, " ", "core.validation.invalid"),
        ("text", True, Op.IN, [], "core.validation.invalid"),
        ("text", True, Op.IN, ["x"] * 101, "core.validation.invalid"),
    ],
)
async def test_a_filter_that_cannot_work_is_refused(
    uow: UnitOfWork, kind: str, is_indexed: bool, op: Op, value: Any, code: str
) -> None:
    field = field_def("f0", kind, is_indexed=is_indexed)
    with pytest.raises(ProblemError) as caught:
        await _search(uow, field, op, value)
    assert [(e.pointer, str(e.code)) for e in caught.value.errors or []] == [("/query/custom.f0", code)]


async def test_a_filter_of_another_record_type_is_a_bug(uow: UnitOfWork) -> None:
    with pytest.raises(ValueError, match="not a field"):
        await _search(uow, field_def("f0", "int", entity_type="catalog.item"), Op.EQ, 1)


@pytest.mark.inv("INV-CF-01")
async def test_a_hidden_field_cannot_be_searched(
    db_router: DbRouter, tenant_a: SeedTenant, members_can: StandingRole, worker: Member
) -> None:
    """فهرستی که با «حقوق ≥ ۵۰» کوتاه می‌شود خود مقدار را با چند پرسش لو می‌دهد؛ «خالی است» هم همین‌طور."""
    hidden = field_def("salary", "int", is_indexed=True, read_permission="core.audit.read")
    members_can(MANAGER)
    async with unit_of_work(ctx_for(worker), TxMode.READ) as uow:
        for op, value in ((Op.GTE, 50), (Op.EQ, 50), (Op.ISNULL, True), (Op.ISNULL, False)):
            with raises_problem(ErrorCode.AUTH_FORBIDDEN):
                await _search(uow, hidden, op, value)
    members_can.within({"core.audit.read": tenant_a.company_id})
    asked = CustomFieldFilter(hidden, Op.GTE, 50, _PARTY.c.id, _PARTY.c.custom)
    async with unit_of_work(ctx_for(worker), TxMode.READ) as uow:
        await SERVICE.filter_clause(uow, PARTY, asked)  # طرف حساب مال همهٔ کسب‌وکار است
        await SERVICE.filter_clause(uow, PARTY, asked, scope=ScopeRef(company_id=tenant_a.company_id))
        with raises_problem(ErrorCode.AUTH_FORBIDDEN):
            await SERVICE.filter_clause(uow, PARTY, asked, scope=ScopeRef(company_id=uuid4()))


async def test_turning_the_index_on_makes_old_rows_searchable(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant
) -> None:
    field = await created(api, code="text")
    with scoped(db, tenant_a.id) as conn:
        party = add_party(conn, tenant_a, {"text": "قدیمی"})
    on = await api.patch(f"{FIELDS}/{field['id']}", json={"is_indexed": True}, headers=replacing(1))
    assert on.status_code == 200, on.text
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.READ) as uow:
        [definition] = await SERVICE.fields(uow, PARTY)
        assert await _search(uow, definition, Op.CONTAINS, "قديم") == {party}
