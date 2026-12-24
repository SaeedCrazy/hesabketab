"""درخواست گروهی `/bulk` (۰۱ §۵-۹؛ INV-API-13).

```python
@router.post("/masterdata/items/bulk", operation_id="masterdata_item_bulk")
@hk_route(permission="masterdata.item.manage", tx=TxMode.WRITE, idempotency=Idem.REQUIRED, rate_class=RateClass.BULK)
async def bulk_items(request: Request, body: BulkIn[ItemIn], uow: Uow, svc: ...) -> BulkOut:
    async def apply(item: BulkItem[ItemIn]) -> BulkDone: ...
    return await run_bulk(request, uow, body, apply)
```
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from http import HTTPStatus
from typing import Annotated, Any, Self
from uuid import UUID

import psycopg
from fastapi import Request
from pydantic import Field, ValidationError, ValidatorFunctionWrapHandler, WrapValidator, model_validator
from pydantic_core import PydanticCustomError
from sqlalchemy.exc import DBAPIError

from hesabketab.contracts.dto import Dto
from hesabketab.kernel.db.retry import is_retryable
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.db_errors import map_db_error
from hesabketab.kernel.http.errors import CATALOG, ErrorCode, FieldError, ProblemError, render_detail
from hesabketab.kernel.http.problem import (
    _FIELD_CODES,
    MAX_PROBLEM_ERRORS,
    Problem,
    _pointer,
    build_problem,
    negotiate_language,
)

__all__ = ["MAX_BULK_ITEMS", "BulkDone", "BulkIn", "BulkItem", "BulkOp", "BulkOut", "BulkResult", "run_bulk"]

MAX_BULK_ITEMS = 500


class BulkOp(StrEnum):
    CREATE = "create"
    UPDATE = "update"
    UPSERT = "upsert"
    DELETE = "delete"


@dataclass(frozen=True, slots=True)
class _InvalidData:
    """خطای `data` یک قلم. درخواست کامل را رد نمی‌کند، چون در `atomic=false` قلم‌های دیگر باید انجام شوند."""

    errors: tuple[FieldError, ...]


def _defer(value: Any, handler: ValidatorFunctionWrapHandler) -> Any:
    try:
        return handler(value)
    except ValidationError as exc:
        errors = exc.errors(include_url=False, include_input=False)[: MAX_PROBLEM_ERRORS + 1]
        return _InvalidData(
            tuple(
                FieldError(
                    pointer=_pointer(e["loc"]), code=_FIELD_CODES.get(e["type"], ErrorCode.VALIDATION_INVALID).value
                )
                for e in errors
            )
        )


class BulkItem[T](Dto):
    ref: Annotated[str, Field(min_length=1, max_length=64, description="Client reference, unique in the request.")]
    op: BulkOp
    id: UUID | None = None
    row_version: Annotated[int, Field(ge=1, le=2**31 - 1)] | None = None
    data: Annotated[T | None, WrapValidator(_defer)] = None

    @model_validator(mode="after")
    def _check_shape(self) -> Self:
        """به‌روزرسانی و حذف شناسه و نسخهٔ خوانده‌شده می‌خواهند؛ همان نقش `If-Match` برای یک قلم."""
        existing = self.op in {BulkOp.UPDATE, BulkOp.DELETE}
        if existing and (self.id is None or self.row_version is None):
            raise PydanticCustomError("missing", "update and delete need id and row_version")
        if (self.data is None) is not (self.op is BulkOp.DELETE):
            raise PydanticCustomError("missing", "data is needed except for delete")
        return self


class BulkIn[T](Dto):
    atomic: bool = True
    items: Annotated[list[BulkItem[T]], Field(min_length=1, max_length=MAX_BULK_ITEMS)]

    @model_validator(mode="after")
    def _check_refs(self) -> Self:
        if len({item.ref for item in self.items}) != len(self.items):
            raise PydanticCustomError("duplicate_ref", "every ref is used once")
        return self


class BulkResult(Dto):
    ref: str
    status: int
    id: UUID | None = None
    problem: Problem | None = None


class BulkOut(Dto):
    results: list[BulkResult]


@dataclass(frozen=True, slots=True)
class BulkDone:
    id: UUID
    created: bool = False  # برای upsert؛ create همیشه ساخته است


async def run_bulk[T](
    request: Request, uow: UnitOfWork, body: BulkIn[T], apply: Callable[[BulkItem[T]], Awaitable[BulkDone]]
) -> BulkOut:
    """`apply` برای هر قلم. اتمیک: نخستین خطا همه را با ۴۲۲ برمی‌گرداند. مستقل: هر قلم SAVEPOINT خودش را دارد.

    خطای پایگاه داده (مقدار تکراری، نگهبان `HK_*`) هم خطای همان قلم است و در هر دو حالت نشانی قلم را دارد.
    خطای سامانه و برخورد سریالی خطای یک قلم نیست: کل درخواست را برمی‌گرداند (و `hk_route` برخورد را تکرار می‌کند).
    """
    language = negotiate_language(request)
    if body.atomic:
        invalid = [e for i, item in enumerate(body.items) for e in _data_errors(i, item)]
        if invalid:
            raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=invalid)
    results = []
    for index, item in enumerate(body.items):
        if errors := _data_errors(index, item):  # فقط در حالت مستقل؛ حالت اتمیک بالاتر همه را با هم رد کرده است
            problem = build_problem(request, ErrorCode.VALIDATION_FAILED, errors=errors)
            results.append(BulkResult(ref=item.ref, status=problem.status, problem=problem))
            continue
        try:
            if body.atomic:
                done = await apply(item)
            else:
                async with uow.savepoint():
                    done = await apply(item)
        except (ProblemError, DBAPIError, psycopg.Error) as raised:
            exc = map_db_error(raised)
            if CATALOG[exc.code].status >= HTTPStatus.INTERNAL_SERVER_ERROR or is_retryable(raised):
                raise
            if body.atomic:
                raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=_located(exc, index, language)) from raised
            located = _located(exc, index, language) if exc.errors else None
            problem = build_problem(request, exc.code, params=exc.params, errors=located)
            results.append(BulkResult(ref=item.ref, status=problem.status, problem=problem))
        else:
            results.append(BulkResult(ref=item.ref, status=_status(item, done), id=done.id))
    return BulkOut(results=results)


def _status(item: BulkItem[Any], done: BulkDone) -> int:
    if item.op is BulkOp.DELETE:
        return HTTPStatus.NO_CONTENT
    return HTTPStatus.CREATED if done.created or item.op is BulkOp.CREATE else HTTPStatus.OK


def _data_errors(index: int, item: BulkItem[Any]) -> list[FieldError]:
    if not isinstance(item.data, _InvalidData):
        return []
    return [e.model_copy(update={"pointer": f"/items/{index}/data{e.pointer}"}) for e in item.data.errors]


def _located(exc: ProblemError, index: int, language: str) -> list[FieldError]:
    """خطای قلم با نشانی آن در بدنهٔ کل درخواست. اشارهٔ سرویس همیشه نسبت به `data` همان قلم است، حتی اگر خود `data` هم
    فیلدی به نام `items` داشته باشد."""
    if exc.errors:
        return [e.model_copy(update={"pointer": f"/items/{index}/data{e.pointer}"}) for e in exc.errors]
    detail = render_detail(exc.code, language, exc.params)
    return [FieldError(pointer=f"/items/{index}", code=exc.code.value, detail=detail)]
