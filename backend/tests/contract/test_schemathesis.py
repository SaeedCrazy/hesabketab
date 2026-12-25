"""قرارداد OpenAPI در برابر رفتار واقعی، با درخواست‌های تولیدشده از خود سند (job «api-contract»؛ ۰۱ §۵-۲۲، INV-API-04).

هر عملیات صفحهٔ داده و مسیرهای نمونه (`tests/support/http_sample.py`، برای شکل‌هایی که هنوز ماژولی ندارد: پول، گروهی،
راز) روی برنامه و PostgreSQL واقعی: پاسخ همان است که سند می‌گوید، خطا problem+json با کد کاتالوگ است، در JSON عدد اعشاری
نیست، سقف نرخ اعلام می‌شود، دادهٔ نادرست پذیرفته نمی‌شود و بی گواهی، بی مجوز یا با نشست مستأجر دیگر هیچ عملیاتی پاسخ موفق
نمی‌دهد.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any, NoReturn

import httpx
import jsonschema_rs
import pytest
import requests
import schemathesis
from hypothesis import HealthCheck, Phase, find, given, settings
from hypothesis import strategies as st
from schemathesis import Case, GenerationMode
from schemathesis.checks import CheckContext, not_a_server_error
from schemathesis.core.parameters import ParameterLocation
from schemathesis.core.transport import Response
from schemathesis.specs.openapi.checks import (
    content_type_conformance,
    negative_data_rejection,
    response_headers_conformance,
    response_schema_conformance,
    status_code_conformance,
)
from tests.support.http import EdgeUnderTest, serving
from tests.support.http_sample import Sample, sample_router
from tests.support.tenants import SeedTenant

from hesabketab.app import create_app
from hesabketab.kernel.http.errors import CATALOG, ErrorCode
from hesabketab.kernel.http.etag import ETAG_RE
from hesabketab.kernel.http.openapi import api_routes
from hesabketab.kernel.http.settings import HttpSettings
from hesabketab.kernel.modules import Plane, Role
from hesabketab.kernel.ratelimit import RateClass
from hesabketab.kernel.settings import Settings

pytestmark = pytest.mark.db

ENDLESS = "core_event_stream"  # پاسخ جریانی بی‌پایان؛ آزمون خودش در kernel/sse است


def _app() -> Any:
    app = create_app(Plane.DATA, Role.API)
    app.include_router(sample_router(Sample()), prefix="/api/v1")
    return app


def _document() -> dict[str, Any]:
    """سند برنامه بی طرح‌های امنیتی: گواهی را خود آزمون می‌گذارد، نه مولد."""
    document: dict[str, Any] = json.loads(json.dumps(_app().openapi()))
    document["components"].pop("securitySchemes")
    for item in document["paths"].values():
        for operation in item.values():
            operation.pop("security", None)
    return document


DOCUMENT = _document()
SCHEMA = schemathesis.openapi.from_dict(DOCUMENT)
POLICIES = {route.operation_id: policy for route, policy in api_routes(_app())}
OPERATIONS = {
    operation["operationId"]: SCHEMA[path][method]
    for path, item in DOCUMENT["paths"].items()
    for method, operation in item.items()
    if operation["operationId"] != ENDLESS
}
GUARDED = sorted(name for name in OPERATIONS if (policy := POLICIES[name]) is not None and not policy.public)
PERMITTED = sorted(name for name in GUARDED if (policy := POLICIES[name]) is not None and policy.permission)
ALL_PERMISSIONS = {p.permission for p in POLICIES.values() if p is not None and p.permission}


@dataclass
class World:
    runner: asyncio.Runner
    edge: EdgeUnderTest
    owner: httpx.AsyncClient
    stranger: httpx.AsyncClient  # عضو مستأجر دیگر روی میزبان tenant_a
    anonymous: httpx.AsyncClient
    statuses: list[int] = field(default_factory=list)

    def send(self, api: httpx.AsyncClient, case: Case[Any]) -> httpx.Response:
        prepared = requests.Request(**case.as_transport_kwargs(base_url=str(api.base_url).rstrip("/"))).prepare()
        headers = [
            (name.encode("latin-1"), value if isinstance(value, bytes) else value.encode("latin-1"))
            for name, value in prepared.headers.items()
            if name.lower() not in {"content-length", "user-agent"}
        ]
        body = prepared.body.encode() if isinstance(prepared.body, str) else prepared.body
        assert body is None or isinstance(body, bytes)
        request = api.build_request(str(prepared.method), str(prepared.url), content=body, headers=headers)
        response = self.runner.run(api.send(request))
        self.statuses.append(response.status_code)
        return response


@pytest.fixture
def world(
    app_settings: Settings,
    tenant_a: SeedTenant,
    tenant_b: SeedTenant,
    allow_permissions: Callable[..., Any],
) -> Iterator[World]:
    allow_permissions(ALL_PERMISSIONS)
    unlimited = HttpSettings(rate_limits=dict.fromkeys(RateClass, ((1000000, 1),)))
    app = serving(app_settings, sample_router(Sample()), http=unlimited)
    with asyncio.Runner() as runner:
        edge = runner.run(app.__aenter__())
        try:
            yield World(
                runner,
                edge,
                owner=runner.run(edge.client(tenant_a.owner)),
                stranger=runner.run(edge.client(tenant_b.owner, host=tenant_a.ref)),
                anonymous=runner.run(edge.anonymous(tenant_a.ref)),
            )
        finally:
            runner.run(app.__aexit__(None, None, None))


# ---------------------------------------------------------------- سنجه‌های خود ما


def _refuse_float(text: str) -> NoReturn:
    raise AssertionError(f"the JSON answer has the floating point number {text}")


def exact_numbers(ctx: CheckContext, response: Response, case: Case[Any]) -> None:
    """مبلغ، مقدار و نرخ رشته‌اند؛ عدد اعشاری در هیچ پاسخی نیست (INV-API-06)."""
    media = response.headers.get("content-type", [""])[0].partition(";")[0]
    documents = response.content.splitlines() if media == "application/x-ndjson" else [response.content]
    for document in documents if media.endswith("json") else []:
        json.loads(document, parse_float=_refuse_float)


def catalogued_problem(ctx: CheckContext, response: Response, case: Case[Any]) -> None:
    if response.status_code < 400:
        return
    assert response.headers["content-type"] == ["application/problem+json"]
    problem = json.loads(response.content)
    definition = CATALOG[ErrorCode(problem["code"])]
    assert problem["status"] == response.status_code == definition.status
    assert problem["title"]
    assert problem["instance"].endswith(response.headers["x-request-id"][0])
    assert "Traceback" not in response.content.decode()


def rate_limit_headers(ctx: CheckContext, response: Response, case: Case[Any]) -> None:
    policy = POLICIES[case.operation.definition.raw["operationId"]]
    if policy is not None and response.status_code < 400:
        assert response.headers["ratelimit-policy"]
        assert response.headers["ratelimit"]


def idempotency_key(ctx: CheckContext, response: Response, case: Case[Any]) -> None:
    policy = POLICIES[case.operation.definition.raw["operationId"]]
    given_key = "idempotency-key" in {name.lower() for name in case.headers or {}}
    if policy is not None and policy.money_moving and not given_key:
        assert response.status_code in {400, 428}  # بدنه‌ای که JSON نیست پیش از کلید رد می‌شود


def is_really_valid(case: Case[Any]) -> bool:
    """مولد دادهٔ نادرست هر رشتهٔ دارای `format` سفارشی (مثل uuid) را نادرست می‌شمارد، حتی uuid درست را؛ پس مسیری که به هر
    شناسه یک پاسخ می‌دهد بی‌دلیل رد می‌شد. اگر تنها بخش «نادرست» بدنه است، با خود سند سنجیده می‌شود."""
    negative = [name for name, part in case.meta.components.items() if part.mode.is_negative] if case.meta else []
    if negative != [ParameterLocation.BODY] or case.media_type != "application/json":
        return False
    schema = case.operation.definition.raw["requestBody"]["content"]["application/json"]["schema"]
    validator = jsonschema_rs.Draft202012Validator(
        {**schema, "components": DOCUMENT["components"]}, validate_formats=True
    )
    return validator.is_valid(case.body)


def names_no_version(case: Case[Any]) -> bool:
    """`If-Match` بدشکل، یا `If-None-Match` جز `*`: هیچ نسخه‌ای را نشان نمی‌دهد."""
    sent = {name.lower(): str(value).strip() for name, value in (case.headers or {}).items()}
    version, absent = sent.get("if-match", ""), sent.get("if-none-match", "")
    return bool(version and ETAG_RE.fullmatch(version) is None) or absent not in {"", "*"}


def bad_input_refused(ctx: CheckContext, response: Response, case: Case[Any]) -> None:
    """سنجهٔ کتابخانه، با یک پاسخ رد بیشتر: سرآیندی که نسخه‌ای را نشان نمی‌دهد مثل نسخهٔ کهنه ۴۱۲ است."""
    if response.status_code == 412 and names_no_version(case):
        assert json.loads(response.content)["code"] == ErrorCode.CONCURRENCY_STALE
        return
    if response.status_code < 400 and is_really_valid(case):
        return
    negative_data_rejection(ctx, response, case)


CHECKS = [
    not_a_server_error,
    status_code_conformance,
    content_type_conformance,
    response_headers_conformance,
    response_schema_conformance,
    bad_input_refused,
    exact_numbers,
    catalogued_problem,
    rate_limit_headers,
    idempotency_key,
]


def cases(name: str) -> st.SearchStrategy[Case[Any]]:
    """دادهٔ درست و نادرست. عملیاتی که هیچ ورودی ندارد دادهٔ نادرست هم ندارد."""
    operation = OPERATIONS[name]
    positive = operation.as_strategy(generation_mode=GenerationMode.POSITIVE)
    if not (operation.definition.raw.get("parameters") or "requestBody" in operation.definition.raw):
        return positive
    return positive | operation.as_strategy(generation_mode=GenerationMode.NEGATIVE)


in_database = settings(
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow, HealthCheck.filter_too_much]
)


@pytest.mark.inv("INV-API-01", "INV-API-04", "INV-API-06", "INV-API-08")
@pytest.mark.parametrize("name", sorted(OPERATIONS))
def test_the_application_keeps_its_contract(world: World, name: str) -> None:
    @in_database
    @given(case=cases(name))
    def run(case: Case[Any]) -> None:
        case.validate_response(world.send(world.owner, case), checks=CHECKS)

    run()


def no_version(case: Case[Any]) -> set[int]:
    """عملیاتی که If-Match یا If-None-Match می‌خواهد: OpenAPI «یکی از دو» را نمی‌گوید و نبود هر دو ۴۲۸ است."""
    either = {"If-Match", "If-None-Match"}
    accepted = {parameter["name"] for parameter in case.operation.definition.raw.get("parameters", [])}
    return {428} if either <= accepted and not either & set(case.headers or {}) else set()


@pytest.mark.inv("INV-API-12")
@pytest.mark.parametrize("name", GUARDED)
def test_nothing_is_answered_without_a_right(world: World, name: str, allow_permissions: Callable[..., Any]) -> None:
    allow_permissions(set())

    @settings(in_database, max_examples=15)
    @given(case=OPERATIONS[name].as_strategy(generation_mode=GenerationMode.POSITIVE))
    def run(case: Case[Any]) -> None:
        assert world.send(world.anonymous, case).status_code == 401
        stranger = world.send(world.stranger, case)
        assert (stranger.status_code, stranger.json()["code"]) == (404, "core.tenant.not_found")
        if name in PERMITTED:
            # مقدارهایی که سند توصیف نمی‌کند (cursor، یکتایی ref) پیش از سنجش مجوز رد می‌شوند
            assert world.send(world.owner, case).status_code in {400, 403, 412, 422} | no_version(case)

    run()
    if name in PERMITTED and 403 not in world.statuses:
        # در بعضی عملیات فقط یکی از صد دادهٔ تولیدشده تا سنجش مجوز می‌رسد (cursor، If-Match، قاعده‌هایی که در JSON
        # Schema نیست)؛ پس تا دیدن خود ۴۰۳ می‌گردیم، نه تا پایان پانزده نمونه
        find(
            OPERATIONS[name].as_strategy(generation_mode=GenerationMode.POSITIVE),
            lambda case: world.send(world.owner, case).status_code == 403,
            settings=settings(in_database, max_examples=3000, phases=[Phase.generate], database=None),
        )
