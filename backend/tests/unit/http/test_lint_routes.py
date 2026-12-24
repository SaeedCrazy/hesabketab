"""`hk lint routes` و `hk lint events` روی نقض‌های ساختگی (INV-ARCH-13، INV-API-01)."""

from __future__ import annotations

from dataclasses import replace
from typing import Annotated, Any, ClassVar
from uuid import UUID

import pytest
from fastapi import APIRouter, Depends, FastAPI, Request, Response, WebSocket
from pydantic import BaseModel
from tests.support.http_sample import LIST, PERMISSION, DepositOut, RowOut, Sample, sample_router

from hesabketab.app import create_app
from hesabketab.cli.lint_routes import catalog_rows, event_problems, renderer_problems, route_problems
from hesabketab.contracts.dto import Dto
from hesabketab.contracts.events import DomainEvent
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.http.etag import IfMatch
from hesabketab.kernel.http.listing import ListRequest
from hesabketab.kernel.http.page import Page
from hesabketab.kernel.http.route import Idem, RateClass, hk_route
from hesabketab.kernel.http.surface import check_surface, surface_problems
from hesabketab.kernel.modules import ModuleSpec, Plane, Role, SubscriptionSpec
from hesabketab.registry import load_specs

MODULES = {"core", "auth"}


def app_with(router: APIRouter) -> FastAPI:
    app = FastAPI(openapi_url=None)
    app.include_router(router, prefix="/api/v1")
    return app


def problems(router: APIRouter) -> list[str]:
    return route_problems(app_with(router), {PERMISSION}, MODULES)


def route(
    path: str, operation: str = "core_thing_do", method: str = "POST", returns: Any = None, **policy: Any
) -> list[str]:
    router = APIRouter()

    async def handler() -> Any: ...

    options = {"permission": PERMISSION, "tx": TxMode.WRITE} | policy
    router.add_api_route(
        path, hk_route(**options)(handler), methods=[method], operation_id=operation, response_model=returns
    )
    return [p.removeprefix(f"{operation}: ") for p in problems(router)]


def test_the_sample_routes_are_clean() -> None:
    assert problems(sample_router(Sample())) == []


@pytest.mark.inv("INV-ARCH-13", "INV-API-01")
@pytest.mark.parametrize(
    ("arguments", "problem"),
    [
        ({"path": "/core/things", "permission": "core.thing.nothing"}, "not in core.permission"),
        ({"path": "/core/Things"}, "is not /api/v1/<kebab-case>"),
        ({"path": "/core/my_things"}, "is not /api/v1/<kebab-case>"),
        ({"path": "/core/things/"}, "is not /api/v1/<kebab-case>"),
        ({"path": "/core/things", "operation": "createThing"}, "must be <module>_<resource>_<action>"),
        ({"path": "/core/things", "operation": "other_thing_do"}, "is not a module"),
        ({"path": "/core/things", "method": "GET"}, "may not open a WRITE transaction"),
        ({"path": "/core/things/bulk", "rate_class": RateClass.BULK}, "Idempotency-Key must be required"),
        ({"path": "/core/things/bulk", "idempotency": Idem.REQUIRED}, "needs rate_class=RateClass.BULK"),
        ({"path": "/pos/sync/push"}, "Idempotency-Key must be required"),
        ({"path": "/uploads/{id}/complete"}, "Idempotency-Key must be required"),
        ({"path": "/core/webhooks/{id}/redeliver"}, "Idempotency-Key must be required"),
        ({"path": "/system/backups"}, "Idempotency-Key must be required"),
        ({"path": "/core/things", "returns_secret": True}, "Idempotency-Key must be required"),
        ({"path": "/core/things", "allow_in_read_only_tenant": True}, "not in deploy/ci/read-only-allowlist.toml"),
        ({"path": "/core/things", "method": "PATCH", "returns": DepositOut}, "without If-Match"),
        ({"path": "/core/things", "method": "PUT", "returns": DepositOut}, "without If-Match"),
        ({"path": "/core/things", "method": "GET", "tx": TxMode.READ, "returns": Page[RowOut]}, "needs KeysetQuery"),
    ],
)
def test_planted_problems(arguments: dict[str, Any], problem: str) -> None:
    found = route(**arguments)
    assert len(found) == 1, found
    assert problem in found[0]


def test_the_allowlisted_route_passes() -> None:
    allowed = {"allow_in_read_only_tenant": True, "idempotency": Idem.REQUIRED}
    router = APIRouter()

    async def push() -> None: ...

    router.add_api_route(
        "/pos/sync/push",
        hk_route(permission=PERMISSION, tx=TxMode.WRITE, **allowed)(push),  # type: ignore[arg-type]
        methods=["POST"],
        operation_id="pos_sync_push",
    )
    assert route_problems(app_with(router), {PERMISSION}, {"pos"}) == []


@pytest.mark.inv("INV-ARCH-13")
def test_one_definition_for_each_resource() -> None:
    router = APIRouter()

    async def read(item_id: UUID) -> None: ...

    policy = hk_route(permission=PERMISSION, tx=TxMode.READ)
    router.add_api_route("/core/things/{item_id}", policy(read), operation_id="core_thing_get")
    router.add_api_route("/core/things/{item_id}/", policy(read), operation_id="core_thing_get")

    async def read_again(thing_id: UUID) -> None: ...

    router.add_api_route("/core/things/{thing_id}", policy(read_again), operation_id="core_thing_show")
    found = problems(router)
    assert "GET /api/v1/core/things/{} is defined 2 times" in found
    assert "operationId core_thing_get is defined 2 times" in found


def test_a_route_without_a_policy() -> None:
    router = APIRouter()

    @router.get("/core/things", operation_id="core_thing_list")
    async def bare() -> None: ...

    assert problems(router) == ["core_thing_list: the route is not declared with hk_route"]


@pytest.mark.inv("INV-ARCH-13")
def test_no_door_stays_outside_the_policy() -> None:
    """مسیر پنهان از OpenAPI، مسیر خام Starlette، Mount و WebSocket هم درِ ورود هستند."""
    app = app_with(sample_router(Sample()))
    assert list(surface_problems(app, Plane.DATA)) == []

    async def raw(request: Request) -> Response:
        raise NotImplementedError

    async def hidden() -> None: ...

    async def socket(websocket: WebSocket) -> None: ...

    async def anything(scope: Any, receive: Any, send: Any) -> None: ...

    app.add_api_route("/api/v1/core/hidden", hidden, include_in_schema=False)
    app.add_route("/raw", raw)
    app.mount("/files", anything)
    app.add_api_websocket_route("/ws", socket)
    expected = {
        "APIRoute /api/v1/core/hidden: the route is not declared with hk_route",
        "Route /raw: the route is not declared with hk_route",
        "Mount /files: the route is not declared with hk_route",
        "APIWebSocketRoute /ws: the route is not declared with hk_route",
    }
    assert set(surface_problems(app, Plane.DATA)) == expected
    assert expected <= set(route_problems(app, {PERMISSION}, MODULES))
    with pytest.raises(RuntimeError, match=r"does not start.*Mount /files"):
        check_surface(app, Plane.DATA)


@pytest.mark.inv("INV-ARCH-13")
def test_the_application_is_not_built_with_an_undeclared_route(monkeypatch: pytest.MonkeyPatch) -> None:
    """lint فقط پیش از ادغام اجرا می‌شود؛ خود `create_app` آخرین سد است."""
    router = APIRouter()

    async def leak(request: Request) -> Response:
        raise NotImplementedError

    router.add_route("/core/leak", leak)
    monkeypatch.setattr("hesabketab.app._load_router", lambda dotted: router)
    with pytest.raises(RuntimeError, match=r"does not start: .*Route /api/v1/core/leak: .*not declared with hk_route"):
        create_app(Plane.DATA, Role.API)


def test_a_hidden_route_is_linted_like_the_others() -> None:
    router = APIRouter()

    async def hidden() -> None: ...

    policy = hk_route(permission="core.thing.nothing", tx=TxMode.WRITE)
    router.add_api_route("/core/Thing", policy(hidden), methods=["POST"], include_in_schema=False)
    found = problems(router)
    assert any("not in core.permission" in p for p in found)
    assert any("is not /api/v1/<kebab-case>" in p for p in found)


@pytest.mark.inv("INV-API-01")
def test_the_control_plane_cannot_require_a_key_it_cannot_store() -> None:
    app = app_with(sample_router(Sample()))
    found = list(surface_problems(app, Plane.CONTROL))
    assert "core_deposit_create: the control plane has no idempotency store, so a key cannot be required" in found
    with pytest.raises(RuntimeError, match="no idempotency store"):
        check_surface(app, Plane.CONTROL)


def test_a_version_on_one_method_binds_the_others() -> None:
    """حذف منبع نسخه‌دار بی If-Match تغییر همکار را بی‌خبر از بین می‌برد؛ پاسخ خودش نسخه ندارد، نشانی‌اش دارد."""
    router = APIRouter()
    write, read = hk_route(permission=PERMISSION, tx=TxMode.WRITE), hk_route(permission=PERMISSION, tx=TxMode.READ)

    async def get(thing_id: UUID) -> DepositOut:
        raise NotImplementedError

    async def delete(id: UUID) -> None: ...

    async def rename(thing_id: UUID) -> dict[str, bool]:
        raise NotImplementedError

    router.add_api_route("/core/things/{thing_id}", read(get), operation_id="core_thing_get")
    router.add_api_route("/core/things/{id}", write(delete), methods=["DELETE"], operation_id="core_thing_delete")
    router.add_api_route("/core/things/{thing_id}", write(rename), methods=["PATCH"], operation_id="core_thing_rename")
    assert sorted(problems(router)) == [
        "core_thing_delete: a versioned resource is changed without If-Match",
        "core_thing_rename: a versioned resource is changed without If-Match",
    ]


def test_a_raw_body_is_not_also_parsed() -> None:
    router = APIRouter()

    async def upload(body: Change) -> None: ...

    policy = hk_route(permission=PERMISSION, tx=TxMode.WRITE, raw_body=10)
    router.add_api_route("/core/parts", policy(upload), methods=["POST"], operation_id="core_part_upload")
    (found,) = problems(router)
    assert "cannot also take a parsed body" in found


def test_a_replay_renderer_belongs_to_a_route() -> None:
    """نام نمای بازپخش باید همان نام منبع مسیر باشد؛ نام چندواژه‌ای پیش‌تر با هیچ مسیری نمی‌خواند."""
    operations = ["core_api_key_create", "core_export_request"]
    assert renderer_problems(["core.api_key", "core.export"], operations) == []
    assert renderer_problems(["core.api"], operations) == ["the replay renderer of core.api belongs to no route"]


class Change(BaseModel):
    row_version: int


def test_a_version_belongs_in_the_header_not_in_the_body() -> None:
    router = APIRouter()
    policy = hk_route(permission=PERMISSION, tx=TxMode.WRITE)

    async def by_header(version: IfMatch) -> DepositOut:
        raise NotImplementedError

    async def by_body(body: Change) -> DepositOut:
        raise NotImplementedError

    async def rows(req: Annotated[ListRequest, Depends(LIST.request)]) -> Page[RowOut]:
        raise NotImplementedError

    router.add_api_route("/core/a", policy(by_header), methods=["PATCH"], operation_id="core_a_update")
    router.add_api_route("/core/b", policy(by_body), methods=["PUT"], operation_id="core_b_update")
    read = hk_route(permission=PERMISSION, tx=TxMode.READ)
    router.add_api_route("/core/c", read(rows), operation_id="core_c_list")
    assert problems(router) == ["core_b_update: a versioned resource is changed without If-Match"]


# ---------------------------------------------------------------- رویدادها


class Thing(DomainEvent):
    EVENT_TYPE: ClassVar[str] = "core.thing.done"
    thing_id: UUID


class Nested(Dto):
    mobile: str
    weight: float


class Leaky(DomainEvent):
    EVENT_TYPE: ClassVar[str] = "core.thing.leaked"
    api_token: str
    lines: list[Nested]


CORE = next(s for s in load_specs() if s.name == "core")
SUBSCRIPTION = SubscriptionSpec(
    subscriber="core.demo", event_types=frozenset({"core.thing.done"}), handler="x:y", ordered=True
)


@pytest.fixture
def spec() -> ModuleSpec:
    return replace(CORE, publishes=frozenset({"core.thing.done"}), event_subscriptions=(SUBSCRIPTION,))


def test_a_matching_catalogue(spec: ModuleSpec) -> None:
    catalog = {("core.thing.done", "core.demo"), ("other.event", "other")}
    assert event_problems([spec], {"core.thing.done": Thing}, {"core.demo": True}, catalog) == []


@pytest.mark.parametrize(
    ("subscribers", "catalog", "problem"),
    [
        ({}, set(), "core.demo is not in core.event_subscriber"),
        ({"core.demo": False}, {("core.thing.done", "core.demo")}, "differs from the catalogue in `ordered`"),
        ({"core.demo": True}, set(), "differs from core.event_subscription: ['core.thing.done']"),
        ({"core.demo": True}, {("core.thing.done", "core.demo"), ("a.b.c", "core.demo")}, "['a.b.c']"),
    ],
)
def test_a_subscription_that_differs(
    spec: ModuleSpec, subscribers: dict[str, bool], catalog: set[tuple[str, str]], problem: str
) -> None:
    (found,) = event_problems([spec], {}, subscribers, catalog)
    assert problem in found


def test_payloads_carry_no_secret_no_personal_data_and_no_float(spec: ModuleSpec) -> None:
    found = event_problems(
        [spec], {"core.thing.leaked": Leaky}, {"core.demo": True}, {("core.thing.done", "core.demo")}
    )
    assert sorted(found) == [
        "event core.thing.leaked has a schema but no ModuleSpec publishes it",
        "event core.thing.leaked: a payload has no floating point numbers; send amounts as strings",
        "event core.thing.leaked: field 'api_token' may not be in an event payload",
        "event core.thing.leaked: field 'mobile' may not be in an event payload",
    ]


def test_the_catalogue_is_read_from_the_design_sql() -> None:
    permissions = dict(catalog_rows("core.permission"))
    assert permissions["core.webhook.read"] == "core"
    assert len(permissions) == len(catalog_rows("core.permission")) > 200
