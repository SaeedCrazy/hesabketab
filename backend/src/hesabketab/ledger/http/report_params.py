"""پارامترهای مشترک گزارش‌ها در پرس‌وجو: بازه، فهرست شناسه‌ها و صفحهٔ دوطرفه با cursor امضاشده."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Final
from uuid import UUID

from fastapi import Query, Request
from pydantic import TypeAdapter, ValidationError

from hesabketab.contracts.dto import IsoDate
from hesabketab.kernel.http.cursor import MAX_CURSOR, decode_cursor, encode_cursor, fingerprint
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError
from hesabketab.kernel.http.listing import MAX_LIMIT
from hesabketab.kernel.http.state import http_runtime, request_context
from hesabketab.ledger.api.reporting import PageRequest, ReportRange

__all__ = ["IdList", "ids_of", "int_or_text", "paged", "ranged"]

_NOT_IN_CURSOR: Final = frozenset({"limit", "cursor", "from_end"})
_MAX_IDS: Final = 100
_ID: Final = TypeAdapter(UUID)
_BOOL: Final = TypeAdapter(bool)
IdList = Annotated[
    str | None, Query(description=f"Ids separated by commas, at most {_MAX_IDS}.", max_length=_MAX_IDS * 37)
]


def int_or_text(value: object) -> object:
    """مقدار پرس‌وجو همیشه متن است و `Literal` عددی آن را نمی‌پذیرد."""
    return int(value) if isinstance(value, str) and value.isascii() and value.isdigit() else value


def ids_of(name: str, value: str | None) -> list[UUID]:
    """فهرست شناسه‌ها بی تکرار، به همان ترتیب."""
    if value is None:
        return []
    try:
        found = [_ID.validate_python(part.strip()) for part in value.split(",")]
    except ValidationError as exc:
        error = FieldError(pointer=f"/query/{name}", code=ErrorCode.VALIDATION_UUID)
        raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=[error]) from exc
    if len(found) > _MAX_IDS:
        raise ProblemError(
            ErrorCode.VALIDATION_FAILED,
            errors=[FieldError(pointer=f"/query/{name}", code=ErrorCode.VALIDATION_TOO_LONG)],
        )
    return list(dict.fromkeys(found))


def ranged(*, closing: bool) -> Callable[..., Awaitable[ReportRange]]:
    """بازهٔ گزارش. `closing`: پیش‌فرض این گزارش دربارهٔ سندهای بستن سال."""

    async def report_range(
        company_id: Annotated[UUID, Query()],
        since: Annotated[
            IsoDate | None, Query(alias="from", description="First day. Default: the start of the fiscal year of `to`.")
        ] = None,
        to: Annotated[
            IsoDate | None,
            Query(description="Last day. Default: today. Both days must lie inside one fiscal year."),
        ] = None,
        permanent_only: Annotated[bool, Query(description="Leave out vouchers that are not permanent yet.")] = False,
        include_closing: Annotated[bool, Query(description="Count year-closing vouchers.")] = closing,
        include_voided: Annotated[
            bool, Query(description="Show voided vouchers and their mirrors. Balances are the same either way.")
        ] = False,
    ) -> ReportRange:
        return ReportRange(
            company_id=company_id,
            since=since,
            to=to,
            permanent_only=permanent_only,
            include_closing=include_closing,
            include_voided=include_voided,
        )

    return report_range


def paged(*kinds: Any, two_way: bool = False) -> Callable[..., Awaitable[PageRequest]]:
    """صفحهٔ یک گزارش؛ `kinds` نوع مقدارهای cursor است.

    cursor به کسب‌وکار، مسیر و همهٔ پارامترهای پرسش بسته است و در گزارش یا صافی دیگری کار نمی‌کند.
    """
    types = [_BOOL, *(TypeAdapter(kind) for kind in kinds)]

    def request_of(http: Request, limit: int, cursor: str | None, *, from_end: bool) -> PageRequest:
        tenant, key = request_context(http).tenant, http_runtime(http.scope).cursor_key
        asked = [[name, value] for name, value in http.query_params.multi_items() if name not in _NOT_IN_CURSOR]
        scope = fingerprint(str(tenant.tenant_id) if tenant else None, http.scope["route"].path, sorted(asked))

        def seal(at: tuple[Any, ...], *, backward: bool) -> str:
            return encode_cursor(key, scope, (backward, *at))

        if cursor is None:
            return PageRequest(limit=limit, backward=from_end, seal=seal)
        backward, *at = decode_cursor(key, scope, cursor, types)
        return PageRequest(limit=limit, at=tuple(at), backward=backward, seal=seal)

    async def one_way_page(
        http: Request,
        limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = 50,
        cursor: Annotated[str | None, Query(max_length=MAX_CURSOR)] = None,
    ) -> PageRequest:
        return request_of(http, limit, cursor, from_end=False)

    async def two_way_page(
        http: Request,
        limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = 50,
        cursor: Annotated[
            str | None, Query(max_length=MAX_CURSOR, description="`previous_cursor` or `next_cursor` of a page.")
        ] = None,
        from_end: Annotated[bool, Query(description="Without a cursor: start at the last page.")] = False,
    ) -> PageRequest:
        return request_of(http, limit, cursor, from_end=from_end)

    return two_way_page if two_way else one_way_page
