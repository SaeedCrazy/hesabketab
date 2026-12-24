"""آزمون‌های ویژگی‌محور اسکلت (Hypothesis؛ ۰۱ §۹-۲). پروفایل با HYPOTHESIS_PROFILE (dev، ci، nightly)."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from starlette.requests import Request
from starlette.types import Message, Receive, Scope, Send

import gen_importlinter
from hesabketab.kernel.http.errors import CATALOG, ErrorCode
from hesabketab.kernel.http.middleware import RequestContextMiddleware
from hesabketab.kernel.http.problem import build_problem
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.modules import ModuleSpec, ModuleSpecError, sublayers, validate_specs
from hesabketab.kernel.settings import SecretRef


def _request(headers: list[tuple[bytes, bytes]]) -> Request:
    scope: Scope = {"type": "http", "method": "GET", "path": "/", "headers": headers, "state": {"hk_request_id": "r1"}}
    return Request(scope)


header_text = st.text(alphabet=st.characters(min_codepoint=32, max_codepoint=126), max_size=40)


@given(
    code=st.sampled_from(list(ErrorCode)), lang=header_text, extra=st.dictionaries(st.text(max_size=8), st.integers())
)
def test_property_problem_shape_for_any_code_and_language(code: ErrorCode, lang: str, extra: dict[str, int]) -> None:
    definition = CATALOG[code]
    # جای خالی متن همیشه مقدار دارد؛ `ProblemError` بی آن ساخته نمی‌شود
    declared = {name: "1234567.5" if kind == "amount" else 7 for name, kind in definition.params.items()}
    params = extra | declared
    problem = build_problem(_request([(b"accept-language", lang.encode())]), code, params=params)
    assert "{" not in problem.detail
    assert problem.status == definition.status
    assert problem.type.endswith("/" + code.value)
    assert problem.title in {definition.title_fa, definition.title_en}
    assert problem.title == (definition.title_en if lang.strip().lower().startswith("en") else definition.title_fa)
    assert problem.retryable is definition.retryable
    assert problem.params == params
    assert problem.instance == "urn:hk:request:r1"


@given(
    ref=st.one_of(
        st.from_regex(r"\Aenv://[A-Z_][A-Z0-9_]{0,30}\Z"),
        st.from_regex(r"\Afile:///[a-z0-9_/.-]{1,40}\Z"),
        st.from_regex(r"\Aopenbao://[a-z]{1,8}(/[a-z0-9_.-]{1,8}){1,4}#[a-z_]{1,10}\Z"),
        st.from_regex(r"\Adpapi://machine/[a-z_]{1,20}\Z"),
    )
)
def test_property_secret_ref_roundtrip(ref: str) -> None:
    parsed = SecretRef.parse(ref)
    assert str(parsed) == ref
    assert SecretRef.parse(str(parsed)) == parsed
    assert hash(SecretRef.parse(ref)) == hash(parsed)


openbao_segment = st.from_regex(r"\A[a-z0-9_.-]{1,8}\Z")


@given(
    mount=openbao_segment,
    path=st.lists(openbao_segment, min_size=1, max_size=4),
    field=openbao_segment,
    hole=st.integers(min_value=0, max_value=5),
    where=st.sampled_from(["leading", "inner", "trailing", "no-field", "no-path", "space"]),
)
def test_property_malformed_openbao_ref_rejected(
    mount: str, path: list[str], field: str, hole: int, where: str
) -> None:
    """هر ارجاع openbao با بخش تهی، بی مسیر، بی field یا با فاصله رد می‌شود (نه گاهی پذیرفته و گاهی رد)."""
    segments = [mount, *path]
    if where == "leading":
        segments.insert(0, "")
    elif where == "inner":
        segments.insert(1 + hole % len(path), "")
    elif where == "trailing":
        segments.append("")
    elif where == "no-path":
        segments = [mount]
    elif where == "space":
        segments[hole % len(segments)] += " x"
    suffix = "" if where == "no-field" else f"#{field}"
    raw = "openbao://" + "/".join(segments) + suffix
    with pytest.raises(ValueError, match="openbao reference"):
        SecretRef.parse(raw)


async def _run_middleware(header: bytes | None) -> dict[bytes, bytes]:
    sent: list[Message] = []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def receive() -> Message:
        return {"type": "http.request", "body": b""}

    async def send(message: Message) -> None:
        sent.append(message)

    headers = [] if header is None else [(b"x-request-id", header)]
    scope: dict[str, Any] = {"type": "http", "method": "GET", "path": "/", "headers": headers}
    await RequestContextMiddleware(app)(scope, receive, send)
    return dict(sent[0]["headers"])


@given(raw=st.one_of(st.none(), st.binary(max_size=200), st.from_regex(r"\A[A-Za-z0-9][A-Za-z0-9._:-]{7,127}\Z")))
def test_property_request_id_is_echoed_only_when_safe(raw: bytes | str | None) -> None:
    header = raw.encode() if isinstance(raw, str) else raw
    out = asyncio.run(_run_middleware(header))[b"x-request-id"].decode("latin-1")
    if isinstance(raw, str):
        assert out == raw
    else:
        assert len(out) <= 128
        assert out.isascii()
        assert not {"\n", "\r", " "} & set(out)


def test_uuid7_is_version_7_and_time_ordered() -> None:
    first = uuid7()
    time.sleep(0.002)
    second = uuid7()
    assert first.version == second.version == 7
    assert first.variant == second.variant
    assert first.int >> 80 < second.int >> 80


@st.composite
def layered_dags(draw: st.DrawFn) -> list[ModuleSpec]:
    """DAG لایه‌ای تصادفی: هر یال به لایهٔ کمتر یا (بی‌چرخه) به خواهر هم‌لایهٔ پیشین."""
    count = draw(st.integers(min_value=1, max_value=12))
    names = [f"m{chr(ord('a') + i)}" for i in range(count)]
    layers = sorted(draw(st.lists(st.integers(0, 5), min_size=count, max_size=count)))
    specs: list[ModuleSpec] = []
    for i, name in enumerate(names):
        candidates = names[:i]  # فقط پیشینیان (لایهٔ کمتر یا برابر) ⇒ بی‌چرخه
        deps = draw(st.sets(st.sampled_from(candidates), max_size=4)) if candidates else set()
        specs.append(ModuleSpec(name=name, schema=name, layer=layers[i], depends_on=frozenset(deps)))
    return specs


@given(specs=layered_dags())
def test_property_layered_dags_validate_and_render(specs: list[ModuleSpec]) -> None:
    validate_specs(specs)
    lines = gen_importlinter.layer_lines(specs)
    listed = [m for line in lines for m in line.split(" | ")]
    assert sorted(listed) == sorted([s.name for s in specs] + ["cli", "app", "registry", "kernel", "contracts"])
    position = {m: lines.index(line) for line in lines for m in line.split(" | ")}
    for spec in specs:
        for dep in spec.depends_on:
            assert position[spec.name] < position[dep]  # وابسته همیشه بالاتر از وابستگی‌اش
    for layer in {s.layer for s in specs}:
        flat = [m for group in sublayers(specs, layer) for m in group]
        assert sorted(flat) == sorted(s.name for s in specs if s.layer == layer)


@given(specs=layered_dags(), data=st.data())
def test_property_upward_edge_is_rejected(specs: list[ModuleSpec], data: st.DataObject) -> None:
    lower = [s for s in specs if any(o.layer > s.layer for o in specs)]
    if not lower:
        return
    victim = data.draw(st.sampled_from(lower))
    higher = data.draw(st.sampled_from([o for o in specs if o.layer > victim.layer]))
    bad = ModuleSpec(
        name=victim.name, schema=victim.name, layer=victim.layer, depends_on=victim.depends_on | {higher.name}
    )
    mutated = [bad if s.name == victim.name else s for s in specs]
    with pytest.raises(ModuleSpecError, match=r"upward|cycle"):
        validate_specs(mutated)
