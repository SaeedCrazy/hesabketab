"""بدنهٔ درخواست کران دارد (برنامهٔ فاز ۱ §۱.۶): هر مجموعه `max_length` دارد و بدترین بدنه خطای کران‌دار می‌سازد.

هر خطای pydantic یک شیء پایتون است؛ بی کران، بدنهٔ ۲ مگابایتی یک میلیون خطا می‌ساخت و حلقهٔ رویداد را ۱۳ ثانیه نگه می‌داشت.
"""

from __future__ import annotations

import types
from collections.abc import Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import Annotated, Any, Literal, TypeAliasType, Union, get_args, get_origin

import pytest
from annotated_types import MaxLen
from fastapi import FastAPI
from fastapi.dependencies.utils import get_flat_dependant
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field, JsonValue
from pydantic.fields import FieldInfo

from hesabketab.app import create_app
from hesabketab.contracts.dto import MAX_UNKNOWN_FIELDS, Dto
from hesabketab.kernel.modules import PLANE_ROLES

# ۱۰۰٬۰۰۰ خطا حدود ۰٫۳ ثانیه است: فاکتور ۲۰۰۰ سطری با سطر ۳۰ فیلدی جا می‌گیرد، فهرست درون فهرست بی حساب نه
MAX_ERRORS = 100_000
_COLLECTION = (Mapping, Sequence, AbstractSet)
_OPAQUE: tuple[object, ...] = (JsonValue,)  # یک خطا برای همهٔ مقدار


class UnboundedError(Exception):
    pass


def _bound(metadata: Sequence[Any], where: str) -> int:
    bounds = [m.max_length for m in _constraints(metadata) if isinstance(m, MaxLen)]
    if not bounds:
        raise UnboundedError(f"{where}: a collection needs Field(max_length=...)")
    return min(bounds)


def _constraints(metadata: Sequence[Any]) -> Iterator[Any]:
    for item in metadata:
        yield from item.metadata if isinstance(item, FieldInfo) else (item,)


def worst_case(annotation: Any, where: str, metadata: Sequence[Any] = (), seen: tuple[type, ...] = ()) -> int:
    """بیشترین تعداد خطایی که یک ورودی این نوع می‌سازد؛ مجموعهٔ بی سقف و مدل بازگشتی کران ندارند."""
    origin, arguments = get_origin(annotation), get_args(annotation)
    if isinstance(annotation, TypeAliasType) and annotation not in _OPAQUE:
        return worst_case(annotation.__value__, where, metadata, seen)
    if origin is Annotated:
        return worst_case(arguments[0], where, (*metadata, *arguments[1:]), seen)
    if origin in {Union, types.UnionType}:
        return sum(worst_case(a, where, metadata, seen) for a in arguments if a is not types.NoneType)
    kind: object = origin or annotation
    if isinstance(kind, type) and issubclass(kind, BaseModel):
        return _model(kind, where, seen)
    if isinstance(kind, type) and issubclass(kind, _COLLECTION) and not issubclass(kind, str | bytes):
        return _collection(kind, arguments, where, metadata, seen)
    return 1  # عدد، متن، Literal و مانند آن


def _collection(
    kind: type, arguments: tuple[Any, ...], where: str, metadata: Sequence[Any], seen: tuple[type, ...]
) -> int:
    if issubclass(kind, tuple) and arguments and arguments[-1] is not Ellipsis:
        return sum(worst_case(a, where, (), seen) for a in arguments)
    bound = _bound(metadata, where)
    return 1 + bound * sum(worst_case(a, f"{where}[]", (), seen) for a in arguments if a is not Ellipsis)


def _model(kind: type[BaseModel], where: str, seen: tuple[type, ...]) -> int:
    if kind in seen:
        raise UnboundedError(f"{where}: {kind.__name__} contains itself")
    fields = kind.model_fields.items()
    inner = (worst_case(f.annotation, f"{where}.{name}", f.metadata, (*seen, kind)) for name, f in fields)
    return MAX_UNKNOWN_FIELDS + sum(inner)


def body_problems(app: FastAPI) -> list[str]:
    problems = []
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        for body in get_flat_dependant(route.dependant).body_params:
            info = body.field_info
            where = f"{route.name}:{body.name}"
            models = [a for a in (info.annotation, *get_args(info.annotation)) if isinstance(a, type)]
            problems += [
                f"{where}: {m.__name__} is not a Dto"
                for m in models
                if issubclass(m, BaseModel) and not issubclass(m, Dto)
            ]
            try:
                total = worst_case(info.annotation, where, info.metadata)
            except UnboundedError as unbounded:
                problems.append(str(unbounded))
                continue
            if total > MAX_ERRORS:
                problems.append(f"{where}: one body can make {total} errors (limit {MAX_ERRORS})")
    return problems


def test_every_request_body_is_bounded() -> None:
    for plane, roles in PLANE_ROLES.items():
        for role in roles:
            assert body_problems(create_app(plane, role)) == [], (plane, role)


class Leaf(Dto):
    tags: list[str]


class Node(Dto):
    children: Annotated[list[Node], Field(max_length=3)]


class Wide(Dto):
    rows: Annotated[list[Annotated[list[int], Field(max_length=2000)]], Field(max_length=2000)]


class Extra(Dto):
    names: Annotated[set[str], Field(max_length=5)] | None = None
    extra: dict[str, JsonValue] | None = None


class Bare(Dto):
    values: list  # type: ignore[type-arg]


class Loose(BaseModel):
    name: str


class Good(Dto):
    kind: Literal["a", "b"]
    note: str | None = None
    pair: tuple[int, int] = (0, 0)
    extra: Annotated[dict[str, JsonValue], Field(max_length=50, default_factory=dict)]
    lines: Annotated[tuple[Extra, ...], Field(max_length=2000)] = ()


@pytest.mark.parametrize(
    ("model", "problem"),
    [
        (Leaf, "planted:body.tags: a collection needs Field(max_length=...)"),
        (Node, "planted:body.children[]: Node contains itself"),
        (Wide, "planted:body: one body can make 4002021 errors (limit 100000)"),
        (Extra, "planted:body.extra: a collection needs Field(max_length=...)"),
        (Bare, "planted:body.values: a collection needs Field(max_length=...)"),
        (Loose, "planted:body: Loose is not a Dto"),
        (Good, "planted:body.lines[].extra: a collection needs Field(max_length=...)"),
        (list[Leaf], "planted:body: a collection needs Field(max_length=...)"),
    ],
)
def test_a_planted_body_is_refused(model: Any, problem: str) -> None:
    app = FastAPI()

    async def planted(body: Any) -> None:
        del body

    planted.__annotations__["body"] = model
    app.post("/planted")(planted)
    assert body_problems(app) == [problem]


def test_a_bounded_body_passes() -> None:
    app = FastAPI()

    class Bounded(Dto):
        rows: Annotated[list[Annotated[list[int], Field(max_length=10)]], Field(max_length=2000)]
        note: str | None = None

    async def planted(body: Any, page: int = 1) -> None:
        del body, page

    planted.__annotations__["body"] = Bounded
    app.post("/planted")(planted)
    assert body_problems(app) == []
    assert worst_case(Bounded, "x") == MAX_UNKNOWN_FIELDS + (1 + 2000 * 11) + 1
