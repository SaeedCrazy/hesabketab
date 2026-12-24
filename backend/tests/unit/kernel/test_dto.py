"""پایهٔ DTO (برنامهٔ فاز ۱ §۱.۶): سقف خطا و مجموعه، و متنی که PostgreSQL نمی‌پذیرد."""

from __future__ import annotations

import json
from typing import Annotated, Any

import pytest
from pydantic import Field, ValidationError

from hesabketab.contracts.dto import MAX_UNKNOWN_FIELDS, Dto
from hesabketab.contracts.storable import replace_unstorable, unstorable_paths


class Line(Dto):
    note: str = ""
    tags: Annotated[frozenset[str], Field(max_length=2)] = frozenset()


class Order(Dto):
    name: str
    lines: Annotated[tuple[Line, ...], Field(max_length=3, alias="items")] = ()
    extra: Annotated[dict[str, Any], Field(max_length=2, default_factory=dict)]


def errors(data: Any) -> list[tuple[str, tuple[int | str, ...]]]:
    with pytest.raises(ValidationError) as refused:
        Order.model_validate(data)
    return [(e["type"], e["loc"]) for e in refused.value.errors()]


def test_a_dto_is_frozen_and_closed() -> None:
    order = Order.model_validate({"name": "x", "items": [{"note": "a", "tags": ["b"]}], "extra": {"k": [1]}})
    with pytest.raises(ValidationError):
        order.name = "y"  # type: ignore[misc]
    assert Order.model_validate(order) is order
    assert errors({"name": "x", "color": 1}) == [("extra_forbidden", ("color",))]
    assert errors([1]) == [("model_type", ())]


def test_unknown_fields_are_named_until_there_are_too_many() -> None:
    few = {f"k{i}": 0 for i in range(MAX_UNKNOWN_FIELDS)}
    assert len(errors({"name": "x"} | few)) == MAX_UNKNOWN_FIELDS
    assert errors({f"k{i}": 0 for i in range(1000)}) == [("extra_forbidden", ())]


@pytest.mark.parametrize("field", ["items", "lines"])
def test_a_collection_is_measured_before_its_members(field: str) -> None:
    """نه یک خطا برای هر عضو نادرست؛ فقط «بیش از سه»."""
    assert ("too_long", (field,)) in errors({"name": "x", field: [0] * 1000})
    assert len(errors({"name": "x", field: [0] * 1000})) == 1


def test_the_limit_holds_at_every_level() -> None:
    assert errors({"name": "x", "extra": {"a": 1, "b": 2, "c": 3}}) == [("too_long", ("extra",))]
    assert errors({"name": "x", "items": [{}, {"tags": [1, 2, 3]}]}) == [("too_long", ("items", 1, "tags"))]


@pytest.mark.parametrize("bad", [chr(0), chr(0xD800), chr(0xDFFF)])
def test_text_the_database_cannot_store_is_an_error_of_its_field(bad: str) -> None:
    text = f"a{bad}b"
    assert errors({"name": text}) == [("unstorable_text", ("name",))]
    assert errors({"name": "x", "items": [{}, {"note": text}]}) == [("unstorable_text", ("items", 1, "note"))]
    assert errors({"name": "x", "extra": {"k": [{"z": text}]}}) == [("unstorable_text", ("extra", "k", 0, "z"))]
    # کلید نپذیرفتنی خودش در نشانی نمی‌آید: پاسخ خطا هم JSON درست است
    assert errors({"name": "x", "extra": {text: 1}}) == [("unstorable_text", ("extra",))]


def test_ordinary_text_passes() -> None:
    name = "علی\u200cرضا 𐀀 \U0001f600 \x01\t\n"
    assert Order.model_validate({"name": name}).name == name


def test_replace_unstorable_keeps_the_shape() -> None:
    value = {"a\x00": ["b\ud800", ("c", 1, None, True)], "d": {"e": "f"}}
    cleaned = replace_unstorable(value)
    assert cleaned == {"a\ufffd": ["b\ufffd", ["c", 1, None, True]], "d": {"e": "f"}}
    assert json.dumps(cleaned, ensure_ascii=False).encode()
    assert list(unstorable_paths(cleaned)) == []


def test_depth_does_not_matter() -> None:
    value: Any = "\x00"
    for _ in range(50_000):
        value = [value]
    (path,) = unstorable_paths(value)
    assert path == (0,) * 50_000


def test_the_error_text_does_not_repeat_the_input() -> None:
    """متن استثنا به لاگ می‌رسد؛ مقدار نادرست ممکن است رمز کاربر باشد. پاسخ HTTP هم فقط نشانی و نوع خطا را دارد."""
    with pytest.raises(ValidationError) as caught:
        Order.model_validate({"name": "x", "items": "hunter2-secret"})
    assert "hunter2-secret" not in str(caught.value)
