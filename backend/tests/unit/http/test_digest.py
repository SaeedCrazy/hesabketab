"""hash درخواست idempotency: چه چیزی همان درخواست است و چه چیزی پیش از hash با ۴xx رد می‌شود (INV-IDEM-02)."""

from __future__ import annotations

import json
import re
import time
import tracemalloc
from typing import Any
from uuid import UUID, uuid4

import pytest
from starlette.responses import JSONResponse, Response
from tests.support.problems import raises_problem

from hesabketab.kernel.context import Impersonation, Principal, RequestContext
from hesabketab.kernel.db.sqlfiles import read_files
from hesabketab.kernel.http import idempotency
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.http.idempotency import (
    IDEMPOTENCY_KEY_RE,
    MAX_BULK_NODES,
    MAX_JSON_DEPTH,
    MAX_JSON_NODES,
    MAX_POINTER,
    IdempotentRequest,
    is_secret_name,
    principal_key,
    register_renderer,
    request_digest,
)
from hesabketab.kernel.modules import Plane

SECRET = b"s" * 32


def digest(body: bytes = b"{}", *, secret: bytes = SECRET, **change: Any) -> bytes:
    request: dict[str, Any] = {
        "method": "POST", "route": "/r/{id}", "path": {"id": "1"}, "query": [("a", "1"), ("b", "2")], "is_json": True,
    }  # fmt: skip
    return request_digest(secret, **request | change, body=body)


def test_the_digest_covers_every_part_of_the_request() -> None:
    base = digest()
    assert digest(query=[("b", "2"), ("a", "1")]) == base
    changed = [
        digest(method="PUT"),
        digest(route="/r/{no}"),
        digest(path={"id": "2"}),
        digest(query=[("a", "1")]),
        digest(b'{"a": null}'),
        digest(b""),
        digest(b"[]"),
        digest(is_json=False),
        digest(secret=b"t" * 32),  # بی کلید سرور، PIN یا مبلغ از روی ردیف نشت‌کرده حدس زده می‌شود
    ]
    assert len({base, *changed}) == 1 + len(changed)


def test_a_binary_body_is_hashed_as_it_is() -> None:
    body = bytes(range(256))
    assert digest(body, is_json=False) == digest(body, is_json=False) != digest(body[::-1], is_json=False)


def test_numbers_are_what_they_are() -> None:
    assert digest(b'{"n": 1}') != digest(b'{"n": "1"}')
    assert digest(b'{"n": 1}') != digest(b'{"n": true}')
    assert digest(b'{"n": 9007199254740991}') != digest(b'{"n": 9007199254740990}')


@pytest.mark.parametrize(
    "body",
    [
        b"{", b"\xff", b"[1,]", b'{"a": NaN}', b"[Infinity]", b"[-Infinity]", b'"\\ud800"', b'{"\\udfff": 1}',
        b"[" * 100_000, b"[" * (MAX_JSON_DEPTH + 1) + b"1" + b"]" * (MAX_JSON_DEPTH + 1), b"9" * 5000,
    ],
    ids=["cut", "bytes", "comma", "nan", "inf", "-inf", "surrogate", "surrogate_key", "bomb", "deep", "long"],
)  # fmt: skip
def test_a_body_without_a_canonical_form_is_400(body: bytes) -> None:
    with raises_problem(ErrorCode.REQUEST_INVALID):
        digest(body)


def test_accepted_extremes() -> None:
    assert digest(b"")  # نبود بدنه خودش یک درخواست معتبر است
    assert digest(b"[" * MAX_JSON_DEPTH + b"1" + b"]" * MAX_JSON_DEPTH)


@pytest.mark.parametrize(
    "body",
    [
        # کلید بلند و آرایهٔ بزرگ: ساختن نشانی هر خانه حافظه را به چند گیگابایت می‌رساند
        b'{"' + b"k" * 1_000_000 + b'": [' + b"1," * 450_000 + b"1]}",
        b"[" + b"[]," * 600_000 + b"[]]",
        b"[" + b'{"a":1},' * 240_000 + b"{}]",
    ],
    ids=["long_key", "arrays", "objects"],
)
def test_a_hostile_body_costs_no_more_than_its_size(body: bytes) -> None:
    assert len(body) < 2 * 1024 * 1024
    tracemalloc.start()
    started = time.thread_time()
    try:
        with raises_problem(ErrorCode.REQUEST_INVALID):
            digest(body)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 128 * 1024 * 1024
    assert time.thread_time() - started < 5


def test_the_number_of_values_is_bounded() -> None:
    def array(values: int) -> bytes:
        return b"[" + b"1," * (values - 2) + b"1]"  # خود آرایه هم یک مقدار است

    assert digest(array(MAX_JSON_NODES))
    with raises_problem(ErrorCode.REQUEST_INVALID):
        digest(array(MAX_JSON_NODES + 1))
    assert digest(array(MAX_JSON_NODES + 1), max_nodes=MAX_BULK_NODES)


def test_the_pointer_of_a_refused_number_is_bounded() -> None:
    with pytest.raises(ProblemError) as caught:
        digest(json.dumps({"a": {"b" * 5000: [1.5]}}).encode())
    (error,) = caught.value.errors or []
    assert (error.pointer, error.code) == ("/a", ErrorCode.VALIDATION_DECIMAL_STRING.value)
    with pytest.raises(ProblemError) as caught:
        digest(json.dumps({"~" * 400: 1.5}).encode())
    assert len((caught.value.errors or [])[0].pointer or "") <= MAX_POINTER


@pytest.mark.parametrize(
    ("body", "pointer", "code"),
    [
        (b'{"lines": [{"price": 1.0}]}', "/lines/0/price", ErrorCode.VALIDATION_DECIMAL_STRING),
        (b'{"a/b~c": 1e2}', "/a~1b~0c", ErrorCode.VALIDATION_DECIMAL_STRING),
        (b"-0.0", "", ErrorCode.VALIDATION_DECIMAL_STRING),
        (b'{"n": -9007199254740992}', "/n", ErrorCode.VALIDATION_RANGE),
    ],
)
def test_a_number_that_senders_round_differently_is_422(body: bytes, pointer: str, code: ErrorCode) -> None:
    with pytest.raises(ProblemError) as caught:
        digest(body)
    assert caught.value.code is ErrorCode.VALIDATION_FAILED
    assert [(e.pointer, e.code) for e in caught.value.errors or []] == [(pointer, code.value)]


def test_the_key_pattern_is_the_one_of_the_database() -> None:
    assert IDEMPOTENCY_KEY_RE.fullmatch("a" * 16)
    assert IDEMPOTENCY_KEY_RE.fullmatch("A0._:-" * 42)
    for bad in ("a" * 15, "a" * 256, "a" * 16 + "\n", "کلید" * 4, "a" * 16 + "/"):
        assert not IDEMPOTENCY_KEY_RE.fullmatch(bad)


def test_who_owns_a_key() -> None:
    user, key, session = uuid4(), uuid4(), uuid4()

    def owner(principal: Principal, impersonation: Impersonation | None = None) -> UUID | None:
        return principal_key(
            RequestContext(request_id="r", tenant=None, principal=principal, impersonation=impersonation)
        )

    assert owner(Principal(kind="user", user_id=user)) == user
    assert owner(Principal(kind="service", user_id=user, api_key_id=key)) == key
    support = Principal(kind="system", user_id=None)
    assert owner(support) is None
    assert (
        owner(
            support,
            Impersonation(session_id=session, staff_id=uuid4(), grantee_kind="platform_support", mode="read_only"),
        )
        == session
    )


REQUEST = IdempotentRequest(key="k" * 16, method="POST", route="/r", request_hash=bytes(32), resource_type="core.x")


def test_what_is_stored_of_a_response() -> None:
    row_id = uuid4()
    response = JSONResponse(
        {"id": str(row_id), "name": "نام"},
        status_code=201,
        headers={"ETag": '"1"', "Location": "/x", "Set-Cookie": "a=b", "X-Other": "1"},
    )
    stored = idempotency._completion(REQUEST, response)
    assert (stored["status"], stored["resource_id"]) == (201, row_id)
    assert stored["body"] == '{"id": "' + str(row_id) + '", "name": "نام"}'
    assert stored["headers"] == '{"etag": "\\"1\\"", "location": "/x"}'
    empty = idempotency._completion(REQUEST, Response(status_code=204))
    assert (empty["body"], empty["resource_id"], empty["headers"]) == (None, None, "{}")
    for body in ([1], {"id": 5}, {"id": "not-a-uuid"}):
        assert idempotency._completion(REQUEST, JSONResponse(body))["resource_id"] is None


SECRET_REQUEST = IdempotentRequest(
    key="k" * 16, method="POST", route="/r", request_hash=bytes(32), replay_fields=frozenset({"name"})
)


@pytest.mark.inv("INV-SEC-07")
def test_only_the_named_fields_of_a_secret_answer_are_stored() -> None:
    """فهرست سفید: رازی که نامش در هیچ فهرستی نیست هم ذخیره نمی‌شود."""
    answer = {
        "id": str(uuid4()), "row_version": 3, "name": {"label": "l", "pin": "1", "items": [{"api_key": "k", "n": 1}]},
        "otpauth_uri": "otpauth://x", "recovery_codes": ["r"], "code": "c", "url": "https://x/?t=1",
    }  # fmt: skip
    stored = json.loads(idempotency._completion(SECRET_REQUEST, JSONResponse(answer))["body"])
    assert stored == {
        "id": answer["id"],
        "row_version": 3,
        "name": {"label": "l", "items": [{"n": 1}]},
        "secret_shown_once": True,
    }


def test_a_secret_answer_is_an_object() -> None:
    with pytest.raises(RuntimeError, match="must return a JSON object"):
        idempotency._completion(SECRET_REQUEST, JSONResponse(["a"]))


def test_one_renderer_per_resource(monkeypatch: pytest.MonkeyPatch) -> None:
    async def first(uow: Any, resource_id: UUID) -> Response:
        return Response()

    async def second(uow: Any, resource_id: UUID) -> Response:
        return Response()

    monkeypatch.setattr(idempotency, "_renderers", {})
    register_renderer("core.x", first)
    register_renderer("core.x", first)
    with pytest.raises(RuntimeError, match="already registered"):
        register_renderer("core.x", second)


def test_the_secret_names_are_the_ones_of_the_database() -> None:
    script = "\n".join(f.path.read_text(encoding="utf-8") for f in read_files(Plane.DATA))
    body = script[script.index("FUNCTION core.jsonb_secret_paths") :]
    in_sql = re.search(r"path ~ '\\\.\((.+)\)\$'", body)
    assert in_sql is not None
    assert idempotency._SECRET_KEY_RE.pattern == f"(?:{in_sql[1].replace('_(', '_(?:')})"
    assert is_secret_name("webhook_secret")
    assert not is_secret_name("secret_note")
