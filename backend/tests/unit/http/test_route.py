"""`hk_route` بی پایگاه داده: خطای اعلان، امضای مسیر و سیاستی که در OpenAPI می‌آید."""

from __future__ import annotations

import inspect
from typing import Annotated, Any

import pytest
from fastapi import APIRouter, FastAPI, Query, Response
from fastapi.routing import APIRoute
from tests.support.http_probe import RAW_LIMIT, Probe, probe_router
from tests.support.http_sample import Sample, sample_router

from hesabketab.core.http.settings import router as settings_router
from hesabketab.kernel.context import Isolation, TxMode
from hesabketab.kernel.http.openapi import api_routes, install_openapi
from hesabketab.kernel.http.route import (
    Idem,
    RateClass,
    Uow,
    hk_route,
    policy_of,
    resource_type_of,
    route_name,
)


async def handler(name: str, uow: Uow) -> dict[str, str]:
    return {"name": name}


def test_the_defaults() -> None:
    policy = policy_of(hk_route(permission="core.x.read", tx=TxMode.WRITE)(handler))
    assert policy is not None
    assert (policy.idempotency, policy.rate_class, policy.isolation) == (
        Idem.OPTIONAL,
        RateClass.WRITE,
        Isolation.READ_COMMITTED,
    )
    assert (policy.money_moving, policy.public, policy.returns_secret, policy.retry_safe) == (False, False, False, True)
    assert policy_of(handler) is None


@pytest.mark.parametrize(
    ("tx", "given", "used"),
    [
        (TxMode.READ, RateClass.WRITE, RateClass.READ),
        (TxMode.REPORT, RateClass.WRITE, RateClass.REPORT),
        (TxMode.READ, RateClass.SYNC, RateClass.SYNC),
        (TxMode.WRITE, RateClass.WRITE, RateClass.WRITE),
    ],
)
def test_reading_has_its_own_rate_class(tx: TxMode, given: RateClass, used: RateClass) -> None:
    policy = policy_of(hk_route(permission=None, tx=tx, rate_class=given)(handler))
    assert policy is not None
    assert policy.rate_class is used


def test_money_moving_makes_the_key_mandatory() -> None:
    policy = policy_of(hk_route(permission="p", tx=TxMode.WRITE, money_moving=True)(handler))
    assert policy is not None
    assert (policy.idempotency, policy.keyed) == (Idem.REQUIRED, True)


@pytest.mark.parametrize(
    "arguments",
    [
        {"permission": "p", "tx": TxMode.READ, "public": True},
        {"permission": None, "tx": TxMode.WRITE, "public": True, "money_moving": True},
        {"permission": None, "tx": TxMode.WRITE, "public": True, "idempotency": Idem.REQUIRED},
        {"permission": "p", "tx": TxMode.READ, "money_moving": True},
        {"permission": "p", "tx": TxMode.READ, "idempotency": Idem.REQUIRED},
        {"permission": "p", "tx": TxMode.REPORT, "allow_in_read_only_tenant": True},
        {"permission": "p", "tx": TxMode.WRITE, "money_moving": True, "idempotency": Idem.NONE},
        {"permission": "p", "tx": TxMode.WRITE, "replay_fields": ("name",)},
        {"permission": "p", "tx": TxMode.WRITE, "returns_secret": True, "replay_fields": ("name", "client_secret")},
        {"permission": "p", "tx": TxMode.WRITE, "raw_body": 0},
        {"permission": "p", "tx": TxMode.READ, "raw_body": 10},
        {"permission": None, "tx": TxMode.WRITE, "public": True, "raw_body": 10},
        {"permission": "p", "tx": TxMode.READ, "personal": True},
        {"permission": None, "tx": TxMode.READ, "personal": True, "public": True},
        {"permission": None, "tx": TxMode.WRITE, "personal": True},
    ],
)
def test_a_contradictory_policy_fails_at_import(arguments: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=r"public route|personal route|WRITE route|money moving|replay_fields"):
        hk_route(**arguments)


def test_a_handler_is_async() -> None:
    def plain() -> None: ...

    with pytest.raises(TypeError, match="async def"):
        hk_route(permission=None, tx=TxMode.READ)(plain)  # type: ignore[type-var]


def test_the_gate_runs_before_every_other_dependency() -> None:
    wrapped = hk_route(permission=None, tx=TxMode.READ)(handler)
    assert list(inspect.signature(wrapped).parameters) == ["hk_request", "name", "uow"]
    app = FastAPI()
    app.get("/x")(wrapped)
    (route,) = [r for r in app.routes if isinstance(r, APIRoute)]
    assert "gate" in repr(route.dependant.dependencies[0].call)
    assert [p.alias for p in route.dependant.query_params] == ["name"]


def test_route_names() -> None:
    assert route_name("pos_sync_push") == "pos.sync.push"
    assert route_name("core_bank_account_list") == "core.bank.account_list"


@pytest.mark.parametrize(
    ("operation", "resource"),
    [
        ("core_company_create", "core.company"),
        ("core_api_key_create", "core.api_key"),
        ("sales_credit_note_line_add", "sales.credit_note_line"),
        ("core_login", "core.login"),
    ],
)
def test_the_resource_of_an_operation(operation: str, resource: str) -> None:
    assert resource_type_of(operation) == resource


def test_a_raw_body_is_in_the_contract() -> None:
    app = FastAPI()
    app.include_router(probe_router(Probe()), prefix="/api/v1")
    install_openapi(app)
    upload = app.openapi()["paths"]["/api/v1/core/probe/upload/{part}"]["put"]
    assert upload["x-hk-max-body-bytes"] == RAW_LIMIT
    assert list(upload["requestBody"]["content"]) == ["application/octet-stream"]
    pin = app.openapi()["paths"]["/api/v1/core/probe/pin"]["post"]
    assert pin["x-hk-idempotency"] == "none"
    assert "Idempotency-Key" not in [p["name"] for p in pin.get("parameters", [])]


def _document() -> dict[str, Any]:
    app = FastAPI()
    app.include_router(sample_router(Sample()), prefix="/api/v1")
    install_openapi(app)
    assert len(list(api_routes(app))) == 9
    return app.openapi()


@pytest.mark.inv("INV-API-01")
def test_the_document_says_which_operations_need_a_key() -> None:
    paths = _document()["paths"]
    create, update = paths["/api/v1/core/deposits"]["post"], paths["/api/v1/core/deposits/{deposit_id}"]["patch"]
    assert (create["x-hk-idempotency"], create["x-hk-money-moving"]) == ("required", True)
    assert (update["x-hk-idempotency"], update["x-hk-money-moving"]) == ("optional", False)

    def key(operation: dict[str, Any]) -> list[bool]:
        return [p["required"] for p in operation["parameters"] if p["name"] == "Idempotency-Key"]

    assert (key(create), key(update)) == ([True], [False])
    assert "Idempotent-Replayed" in create["responses"]["201"]["headers"]
    assert paths["/api/v1/core/rows"]["get"]["x-hk-idempotency"] == "none"
    report = paths["/api/v1/core/totals"]["get"]
    assert (report["x-hk-rate-class"], list(report["responses"]["200"]["headers"])) == ("report", ["X-HK-Data-As-Of"])


def test_the_document_says_which_version_header_a_write_needs() -> None:
    """نخستین مقدار نسخه‌ای ندارد، پس کلاینت تولیدشده نباید برایش `If-Match` بخواهد."""
    app = FastAPI()
    app.include_router(settings_router, prefix="/api/v1")
    install_openapi(app)
    item = app.openapi()["paths"]["/api/v1/core/settings/{key}"]

    def versions(operation: dict[str, Any]) -> dict[str, bool]:
        return {p["name"]: p["required"] for p in operation["parameters"] if p["name"].startswith("If-")}

    assert versions(item["put"]) == {"If-Match": False, "If-None-Match": False}
    assert versions(item["delete"]) == {"If-Match": True}


def test_every_error_of_the_document_is_a_problem() -> None:
    document = _document()
    for item in document["paths"].values():
        for operation in item.values():
            assert "422" not in operation["responses"]
            assert list(operation["responses"]["default"]["content"]) == ["application/problem+json"]
            assert operation["x-hk-permission"] in {None, "core.company.manage"}
    assert "Problem" in document["components"]["schemas"]
    assert "HTTPValidationError" not in document["components"]["schemas"]
    login = document["paths"]["/api/v1/auth/sample-login"]["post"]
    assert (login["security"], login["x-hk-idempotency"]) == ([], "none")


def test_an_alias_is_the_name_of_the_parameter() -> None:
    """پارامتر ناشناخته با نام بیرونی سنجیده می‌شود، نه نام Python."""
    router = APIRouter()

    @router.get("/x", operation_id="core_x_get")
    @hk_route(permission=None, tx=TxMode.READ)
    async def read(from_: Annotated[int, Query(alias="from")], response: Response) -> dict[str, int]:
        return {"from": from_}

    from hesabketab.kernel.http.route import _query_names

    (route,) = [r for r in router.routes if isinstance(r, APIRoute)]
    assert _query_names(route) == _query_names(route) == {"from"}
