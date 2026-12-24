"""بدنهٔ هر درخواست همان نوعی را می‌پذیرد که OpenAPI می‌گوید (برنامهٔ فاز ۱ §۱.۶؛ `contracts/dto.py`).

Pydantic بی این، `true` و `"1"` را عدد ۱، `"no"` را false و `0` را تاریخ ۱۹۷۰ می‌گرفت.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from typing import Annotated, Any

import pytest
from fastapi.dependencies.utils import get_flat_dependant
from fastapi.routing import APIRoute
from pydantic import AwareDatetime, Field, StrictBool, StrictInt, TypeAdapter, ValidationError

from hesabketab.app import create_app
from hesabketab.contracts.dto import Dto, IsoDate, IsoTimestamp
from hesabketab.kernel.modules import PLANE_ROLES

WRONG: dict[str, tuple[object, ...]] = {
    "integer": (True, False, "1", 1.0, "۱"),
    "boolean": (0, 1, "true", "no"),
    "date": (0, 86400, "0", "86400", "2026-11-22T00:00:00", "۲۰۲۶-۱۱-۲۲", True),
    "date-time": (0, 86400, 1.5, "0", "86400", "1764000000", "2026-11-22T00:00:00", True),
}
RIGHT: dict[str, object] = {
    "integer": 1,
    "boolean": True,
    "date": "2026-11-22",
    "date-time": "2026-11-22T10:00:00Z",
}


def body_models() -> list[type[Dto]]:
    """هر `Dto` که در بدنهٔ مسیری از هر صفحه و نقش هست، تودرتوها هم."""
    found: dict[str, type[Dto]] = {}
    for plane, roles in PLANE_ROLES.items():
        for role in roles:
            for route in create_app(plane, role).routes:
                if isinstance(route, APIRoute):
                    for body in get_flat_dependant(route.dependant).body_params:
                        _collect(body.field_info.annotation, found)
    return [found[name] for name in sorted(found)]


def _collect(annotation: Any, found: dict[str, type[Dto]]) -> None:
    if isinstance(annotation, type) and issubclass(annotation, Dto):
        if annotation.__qualname__ in found:
            return
        found[annotation.__qualname__] = annotation
        for field in annotation.model_fields.values():
            _collect(field.annotation, found)
    for part in getattr(annotation, "__args__", ()):
        _collect(part, found)


def typed_fields(model: type[Dto]) -> Iterator[tuple[str, str, bool]]:
    """(فیلد، نوع، آیا عضو فهرست است)."""
    for name, schema in model.model_json_schema()["properties"].items():
        for variant in schema.get("anyOf", [schema]):
            listed = variant.get("type") == "array"
            kind = _kind(variant["items"] if listed else variant)
            if kind is not None:
                yield name, kind, listed


def _kind(schema: Mapping[str, Any]) -> str | None:
    kind = schema.get("format") if schema.get("format") in WRONG else schema.get("type")
    return kind if kind in WRONG else None


def refused(model: type[Dto], name: str, value: Any) -> bool:
    try:
        model.model_validate({name: value})
    except ValidationError as error:
        return any(e["loc"][0] == name for e in error.errors())
    return False


def problems_of(model: type[Dto]) -> list[str]:
    found = []
    for name, kind, listed in typed_fields(model):
        accepted = [v for v in WRONG[kind] if not refused(model, name, [v] if listed else v)]
        if accepted:
            found.append(f"{model.__name__}.{name}: {kind} accepts {accepted}")
    return found


MODELS = body_models()


def test_every_module_with_a_body_is_looked_at() -> None:
    assert {"AuditVerifyIn", "SeriesIn", "SettingIn", "CustomFieldDefIn", "ApiKeyCreate", "ScheduleIn"} <= {
        model.__name__ for model in MODELS
    }
    assert {kind for model in MODELS for _, kind, _ in typed_fields(model)} == set(WRONG)


@pytest.mark.parametrize("model", MODELS, ids=lambda m: m.__name__)
def test_a_value_of_another_type_is_refused(model: type[Dto]) -> None:
    assert problems_of(model) == []


def test_the_version_is_a_header_and_never_part_of_a_body() -> None:
    assert [model.__name__ for model in MODELS if "row_version" in model.model_fields] == []


class Loose(Dto):
    count: int
    flag: bool | None = None
    day: Annotated[datetime, Field()]
    sizes: Annotated[list[int], Field(max_length=5, default_factory=list)]


class Exact(Dto):
    count: StrictInt
    flag: StrictBool | None = None
    day: IsoDate | None = None
    at: IsoTimestamp | None = None
    sizes: Annotated[list[StrictInt], Field(max_length=5, default_factory=list)]


def test_a_planted_loose_body_is_found() -> None:
    assert [p.partition(":")[0] for p in problems_of(Loose)] == [
        "Loose.count",
        "Loose.flag",
        "Loose.day",
        "Loose.sizes",
    ]
    assert problems_of(Exact) == []


@pytest.mark.parametrize("kind", sorted(WRONG))
def test_the_right_value_is_accepted(kind: str) -> None:
    types = {"integer": StrictInt, "boolean": StrictBool, "date": IsoDate, "date-time": IsoTimestamp}
    adapter: TypeAdapter[Any] = TypeAdapter(types[kind])
    assert adapter.dump_python(adapter.validate_python(RIGHT[kind]), mode="json") == RIGHT[kind]


def test_python_values_and_other_offsets_are_times_too() -> None:
    adapter: TypeAdapter[Any] = TypeAdapter(IsoTimestamp)
    now = datetime(2026, 11, 22, 10, 0, tzinfo=UTC)
    assert adapter.validate_python(now) == now
    assert adapter.validate_python("2026-11-22T13:30:00+03:30") == now
    assert adapter.json_schema() == TypeAdapter(AwareDatetime).json_schema()
