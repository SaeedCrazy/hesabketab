"""فهرست‌ها: فیلتر اعلام‌شده، مرتب‌سازی مجاز و صفحه‌بندی keyset (۰۱ §۵-۹؛ INV-API-07، INV-API-08).

```python
JOBS = KeysetQuery(
    SortSpec({"created_at": JOB.c.created_at, "kind": JOB.c.kind}, id=JOB.c.id, default="-created_at"),
    FilterSpec({"status": choice(JOB.c.status, JobStatus), "created_at": ranged(JOB.c.created_at, AwareDatetime)}),
)

@router.get("/core/jobs", operation_id="core_job_list")
@hk_route(permission="core.job.read", tx=TxMode.READ)
async def list_jobs(uow: Uow, req: Annotated[ListRequest, Depends(JOBS.request)]) -> Page[JobOut]:
    return await JOBS.page(uow, select(JOB.c.id, JOB.c.status), req, JobOut)
```

پارامتر ناشناخته را `hk_route` با ۴۰۰ رد می‌کند. کد ماژول شرط ادامه را دستی نمی‌نویسد.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Any

from fastapi import Query, Request
from pydantic import BaseModel, TypeAdapter, ValidationError
from sqlalchemy import ColumnElement, Select, and_, false, func, literal, or_, select, tuple_

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.cursor import MAX_CURSOR, decode_cursor, encode_cursor, fingerprint
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError
from hesabketab.kernel.http.page import TOTAL_CAP, Page, PageInfo, Total
from hesabketab.kernel.http.state import http_runtime, request_context
from hesabketab.kernel.text.normalize import fa_search_key

__all__ = [
    "DEFAULT_LIMIT",
    "MAX_LIMIT",
    "Filter",
    "FilterField",
    "FilterSpec",
    "KeysetQuery",
    "ListRequest",
    "Op",
    "SortSpec",
    "SortTerm",
    "choice",
    "ranged",
    "searchable",
]

DEFAULT_LIMIT = 50
MAX_LIMIT = 200
MAX_LIST_VALUES = 100
MAX_SEARCH = 100
MAX_SORT_KEYS = 4
_NOT_IN_CURSOR = frozenset({"limit", "cursor", "include_total", "sort"})  # اندازهٔ صفحه؛ مرتب‌سازی جدا سنجیده می‌شود
_KEY_LABEL = "hk_key_{}"  # کلیدهای مرتب‌سازی که هر ردیف برای ساخت cursor با خود می‌آورد


class Op(StrEnum):
    EQ = "eq"
    NE = "ne"
    IN = "in"
    NIN = "nin"
    GT = "gt"
    GTE = "gte"
    LT = "lt"
    LTE = "lte"
    BETWEEN = "between"
    CONTAINS = "contains"
    STARTSWITH = "startswith"
    ISNULL = "isnull"


_LISTS = frozenset({Op.IN, Op.NIN, Op.BETWEEN})
_TEXTUAL = frozenset({Op.CONTAINS, Op.STARTSWITH})


@dataclass(frozen=True, slots=True)
class FilterField:
    """`type` نوع مقدار در Python است (مثل `UUID`، `date`، `Amount` یا یک StrEnum). `ops` را سازنده‌های زیر می‌گذارند."""

    column: ColumnElement[Any]
    type: Any
    ops: frozenset[Op]


def choice(column: ColumnElement[Any], type_: Any, *, nullable: bool = False) -> FilterField:
    """برابری و عضویت: شناسه، وضعیت، نوع."""
    return FilterField(column, type_, _with_null({Op.EQ, Op.NE, Op.IN, Op.NIN}, nullable))


def ranged(column: ColumnElement[Any], type_: Any, *, nullable: bool = False) -> FilterField:
    """بازه: تاریخ، مبلغ، شماره."""
    return FilterField(column, type_, _with_null({Op.EQ, Op.GT, Op.GTE, Op.LT, Op.LTE, Op.BETWEEN}, nullable))


def searchable(column: ColumnElement[Any]) -> FilterField:
    """متن: ستون باید همان `core.fa_search_key(…)` باشد (ستون مولد `*_search`)؛ مقدار هم با همان قاعده نرمال می‌شود."""
    return FilterField(column, str, frozenset(_TEXTUAL))


def _with_null(ops: set[Op], nullable: bool) -> frozenset[Op]:
    return frozenset(ops | {Op.ISNULL} if nullable else ops)


@dataclass(frozen=True, slots=True)
class Filter:
    name: str
    op: Op
    value: Any


@dataclass(frozen=True, slots=True)
class SortTerm:
    name: str
    descending: bool


@dataclass(frozen=True, slots=True)
class ListRequest:
    """درخواست فهرست پس از سنجش. `KeysetQuery.request` می‌سازد."""

    limit: int = DEFAULT_LIMIT
    sort: tuple[SortTerm, ...] = ()  # خالی: پیش‌فرض SortSpec
    filters: tuple[Filter, ...] = ()
    q: str | None = None
    after: tuple[Any, ...] | None = None  # کلیدهای آخرین ردیف صفحهٔ پیش
    include_total: bool = False
    scope: str = ""  # اثر انگشت مستأجر، مسیر، مرتب‌سازی و فیلتر
    cursor_key: bytes = b""


class FilterSpec:
    """فیلترهای مجاز یک فهرست. `search` ستون‌های `*_search` برای `q=` است: همهٔ واژه‌ها، هرکدام در یکی از ستون‌ها."""

    def __init__(
        self, fields: Mapping[str, FilterField] | None = None, *, search: Sequence[ColumnElement[Any]] = ()
    ) -> None:
        self.fields = dict(fields or {})
        self.search = tuple(search)
        reserved = {"limit", "cursor", "sort", "q", "include_total"} & set(self.fields)
        if reserved or any("__" in name for name in self.fields):
            raise ValueError(f"filter names may not contain '__' or be reserved: {sorted(self.fields)}")
        self._values = {name: TypeAdapter[Any](field.type) for name, field in self.fields.items()}

    def apply(self, stmt: Select[Any], req: ListRequest) -> Select[Any]:
        for item in req.filters:
            stmt = stmt.where(_OPERATORS[item.op](self.fields[item.name].column, item.value))
        for word in fa_search_key(req.q or "").split():
            stmt = stmt.where(or_(false(), *(c.contains(word, autoescape=True) for c in self.search)))
        return stmt

    def parameters(self) -> Iterable[tuple[str, Any]]:
        """نام پارامتر query ← نوع آن در امضای مسیر."""
        for name, field in self.fields.items():
            for op in sorted(field.ops, key=list(Op).index):
                yield name if op is Op.EQ else f"{name}__{op}", _parameter_type(field, op)

    def parse(self, values: Mapping[str, Any]) -> tuple[Filter, ...]:
        filters = []
        for parameter, value in values.items():
            name, _, op = parameter.partition("__")
            filters.append(Filter(name, Op(op or Op.EQ), self._value(parameter, name, Op(op or Op.EQ), value)))
        return tuple(filters)

    def _value(self, parameter: str, name: str, op: Op, value: Any) -> Any:
        if op in _TEXTUAL and not fa_search_key(value):
            raise _bad_parameter(parameter)
        if op not in _LISTS:
            return value
        parts = value.split(",")
        if len(parts) > MAX_LIST_VALUES or (op is Op.BETWEEN and len(parts) != 2):  # noqa: PLR2004 — دو سر بازه
            raise _bad_parameter(parameter)
        try:
            return tuple(self._values[name].validate_python(part) for part in parts)
        except ValidationError as exc:
            raise _bad_parameter(parameter) from exc


def _bad_parameter(name: str) -> ProblemError:
    error = FieldError(pointer=f"/query/{name}", code=ErrorCode.VALIDATION_INVALID.value)
    return ProblemError(ErrorCode.VALIDATION_FAILED, errors=[error])


def _parameter_type(field: FilterField, op: Op) -> Any:
    if op is Op.ISNULL:
        return bool
    if op in _TEXTUAL:
        return Annotated[str, Query(min_length=1, max_length=MAX_SEARCH)]
    if op is Op.BETWEEN:
        return Annotated[str, Query(description="Two comma separated values, both ends included.", max_length=200)]
    if op in _LISTS:
        text = f"Comma separated values, at most {MAX_LIST_VALUES}."
        return Annotated[str, Query(description=text, max_length=MAX_LIST_VALUES * 40)]
    return field.type


_OPERATORS: Mapping[Op, Callable[[ColumnElement[Any], Any], ColumnElement[bool]]] = {
    Op.EQ: lambda c, v: c == v,
    Op.NE: lambda c, v: c.is_distinct_from(v),  # ردیفی که مقدار ندارد هم «برابر نیست»
    Op.IN: lambda c, v: c.in_(v),
    Op.NIN: lambda c, v: or_(c.not_in(v), c.is_(None)),
    Op.GT: lambda c, v: c > v,
    Op.GTE: lambda c, v: c >= v,
    Op.LT: lambda c, v: c < v,
    Op.LTE: lambda c, v: c <= v,
    Op.BETWEEN: lambda c, v: c.between(*v),
    Op.CONTAINS: lambda c, v: c.contains(fa_search_key(v), autoescape=True),
    Op.STARTSWITH: lambda c, v: c.startswith(fa_search_key(v), autoescape=True),
    Op.ISNULL: lambda c, v: c.is_(None) if v else c.is_not(None),
}


class SortSpec:
    """کلیدهای مجاز مرتب‌سازی. ستون‌ها NOT NULL هستند (یا ستون مولد با مقدار نگهبان)؛ `id` همیشه کلید آخر است."""

    def __init__(self, keys: Mapping[str, ColumnElement[Any]], *, id: ColumnElement[Any], default: str) -> None:
        self.keys = dict(keys)
        self.id = id
        self._types = {name: TypeAdapter[Any](column.type.python_type) for name, column in self.keys.items()}
        self._id_type = TypeAdapter[Any](id.type.python_type)
        self.default = self.parse(default)

    def parse(self, text: str) -> tuple[SortTerm, ...]:
        terms = tuple(SortTerm(part.removeprefix("-"), part.startswith("-")) for part in text.split(","))
        names = [term.name for term in terms]
        if len(names) > MAX_SORT_KEYS or len(set(names)) != len(names):
            raise ProblemError(ErrorCode.FILTER_UNSUPPORTED, params={"name": "sort"})
        for name in names:
            if name not in self.keys:
                raise ProblemError(ErrorCode.FILTER_UNSUPPORTED, params={"name": f"sort={name[:60]}"})
        return terms

    def types(self, terms: Sequence[SortTerm]) -> list[TypeAdapter[Any]]:
        return [*(self._types[term.name] for term in terms), self._id_type]

    def ordering(self, req: ListRequest) -> list[tuple[ColumnElement[Any], bool]]:
        """(ستون، نزولی) برای همهٔ کلیدها؛ `id` جهت کلید اول را دارد."""
        terms = req.sort or self.default
        return [*((self.keys[t.name], t.descending) for t in terms), (self.id, terms[0].descending)]

    def apply(self, stmt: Select[Any], req: ListRequest) -> Select[Any]:
        return stmt.order_by(*(c.desc() if down else c.asc() for c, down in self.ordering(req)))


def _after(ordering: Sequence[tuple[ColumnElement[Any], bool]], values: Sequence[Any]) -> ColumnElement[bool]:
    """ردیف‌های پس از `values` در همین ترتیب.

    همه یک جهت: شکل ردیفی، که ایندکس ترکیبی را کامل به کار می‌گیرد. جهت‌های مختلط: زنجیرهٔ واژه‌نامه‌ای، با کران کلید اول
    که معنایی به شرط نمی‌افزاید ولی ایندکس را از همان‌جا آغاز می‌کند.
    """
    bound = [literal(v, c.type) for (c, _), v in zip(ordering, values, strict=True)]
    columns = [c for c, _ in ordering]
    if len({down for _, down in ordering}) == 1:
        row, last = tuple_(*columns), tuple_(*bound)
        return row < last if ordering[0][1] else row > last
    chain: ColumnElement[bool] = false()
    for (column, down), value in reversed(list(zip(ordering, bound, strict=True))):
        beyond = column < value if down else column > value
        chain = or_(beyond, and_(column == value, chain))
    first, down = ordering[0]
    return and_(first <= bound[0] if down else first >= bound[0], chain)


class KeysetQuery:
    """یک فهرست: مرتب‌سازی و فیلترهایش."""

    def __init__(self, sort: SortSpec, filters: FilterSpec | None = None) -> None:
        self.sort = sort
        self.filters = filters or FilterSpec()
        self.request = self._dependency()

    def apply(self, stmt: Select[Any], req: ListRequest) -> Select[Any]:
        """فیلتر، شرط ادامه، ترتیب و سقف. یک ردیف بیشتر خوانده می‌شود تا `has_more` معلوم شود."""
        ordering = self.sort.ordering(req)
        stmt = self.filters.apply(stmt, req)
        if req.after is not None:
            stmt = stmt.where(_after(ordering, req.after))
        keys = (column.label(_KEY_LABEL.format(i)) for i, (column, _) in enumerate(ordering))
        return self.sort.apply(stmt, req).add_columns(*keys).limit(req.limit + 1)

    async def page[T](
        self, uow: UnitOfWork, stmt: Select[Any], req: ListRequest, item: type[T] | Callable[[Mapping[str, Any]], T]
    ) -> Page[T]:
        """یک صفحه. `item` مدل پاسخ است (ستون‌ها هم‌نام فیلدها) یا تابعی که از ردیف مدل می‌سازد."""
        rows = [dict(r) for r in (await uow.session.execute(self.apply(stmt, req))).mappings()]
        labels = [_KEY_LABEL.format(i) for i in range(len(self.sort.ordering(req)))]
        keys = [[row.pop(label) for label in labels] for row in rows]
        has_more = len(rows) > req.limit
        rows = rows[: req.limit]
        cursor = None
        if has_more:
            last = keys[req.limit - 1]
            if None in last:
                raise RuntimeError("a sort key is NULL: sort by a NOT NULL column or a generated sentinel column")
            cursor = encode_cursor(req.cursor_key, req.scope, last)
        build: Callable[[Mapping[str, Any]], Any] = item
        if isinstance(item, type) and issubclass(item, BaseModel):
            build = item.model_validate
        total = await self._total(uow, stmt, req) if req.include_total else None
        info = PageInfo(next_cursor=cursor, has_more=has_more, limit=req.limit, total=total)
        return Page[T](data=[build(row) for row in rows], page=info)

    async def _total(self, uow: UnitOfWork, stmt: Select[Any], req: ListRequest) -> Total:
        matching = self.filters.apply(stmt, req).order_by(None).limit(TOTAL_CAP + 1).subquery()
        count = await uow.session.scalar(select(func.count()).select_from(matching)) or 0
        return Total(value=min(count, TOTAL_CAP), relation="gte" if count > TOTAL_CAP else "eq")

    def _dependency(self) -> Callable[..., Any]:
        """وابستگی FastAPI با یک پارامتر برای هر فیلتر، تا نوع و توضیح آن در OpenAPI و کلاینت TypeScript بیاید."""

        async def request(**values: Any) -> ListRequest:
            http: Request = values.pop("http")
            return self._parse(http, values)

        sort_text = f"Comma separated keys, `-` for descending: {', '.join(self.sort.keys)}."
        fixed: list[tuple[str, Any, Any]] = [
            ("limit", Annotated[int, Query(ge=1, le=MAX_LIMIT)], DEFAULT_LIMIT),
            ("cursor", Annotated[str | None, Query(max_length=MAX_CURSOR)], None),
            ("sort", Annotated[str | None, Query(description=sort_text, max_length=200)], None),
            ("include_total", bool, False),
        ]
        if self.filters.search:
            fixed.append(("q", Annotated[str | None, Query(min_length=1, max_length=MAX_SEARCH)], None))
        keyword = inspect.Parameter.KEYWORD_ONLY
        filters = [(name, kind | None, None) for name, kind in self.filters.parameters()]
        parameters = [
            inspect.Parameter("http", keyword, annotation=Request),
            *(inspect.Parameter(name, keyword, annotation=t, default=d) for name, t, d in [*fixed, *filters]),
        ]
        request.__signature__ = inspect.Signature(parameters)  # type: ignore[attr-defined]
        return request

    def _parse(self, http: Request, values: dict[str, Any]) -> ListRequest:
        limit, cursor, sort = values.pop("limit"), values.pop("cursor"), values.pop("sort")
        include_total, q = values.pop("include_total"), values.pop("q", None)
        if q is not None and not fa_search_key(q):
            raise _bad_parameter("q")  # فاصله یا نیم‌فاصلهٔ تنها: «همه» پاسخ نادرستِ شبیه درست است
        terms = self.sort.default if sort is None else self.sort.parse(sort)
        given = {name: value for name, value in values.items() if value is not None}
        tenant, runtime = request_context(http).tenant, http_runtime(http.scope)
        # هر چه مجموعهٔ ردیف‌ها را تعیین می‌کند: پارامتر مسیر و همهٔ پارامترهای پرسش، حتی آن‌که خود مسیر جدا اعلام کرده
        asked = [[name, value] for name, value in http.query_params.multi_items() if name not in _NOT_IN_CURSOR]
        scope = fingerprint(
            str(tenant.tenant_id) if tenant else None,
            http.scope["route"].path,
            sorted([name, str(value)] for name, value in http.path_params.items()),
            [[t.name, t.descending] for t in terms],
            sorted(asked),
        )
        return ListRequest(
            limit=limit,
            sort=terms,
            filters=self.filters.parse(given),
            q=q,
            after=None if cursor is None else decode_cursor(runtime.cursor_key, scope, cursor, self.sort.types(terms)),
            include_total=include_total,
            scope=scope,
            cursor_key=runtime.cursor_key,
        )
