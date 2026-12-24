"""فیلد سفارشی (۰۲ §۵.۱۰): تعریف، طرح JSON برای فرم، سنجش و ادغام مقدار، پنهان کردن فیلد بی‌مجوز و شرط جست‌وجو.

ماژول صاحب یک جدول با ستون `custom` این‌گونه به کارش می‌گیرد:

```python
fields = await custom.fields(uow, "catalog.item")
values["custom"] = await custom.merge(uow, fields, body.custom, current=item.custom, scope=scope)   # نوشتن
shown = await custom.visible(uow, fields, row["custom"], scope=scope)                               # خواندن
where = await custom.filter_clause(uow, "catalog.item", CustomFieldFilter(...), scope=scope)        # جست‌وجو
```
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import AfterValidator, AwareDatetime, Field, JsonValue, StrictBool, StrictInt
from sqlalchemy import ColumnElement, RowMapping, Select, and_, func, not_, or_, select

from hesabketab.contracts.dto import Dto
from hesabketab.core.domain.custom_fields import (
    MAX_OPTIONS,
    CustomFieldDef,
    DataType,
    FieldOption,
    definition_problems,
    json_schema,
    normalized_value,
    value_is_valid,
)
from hesabketab.core.domain.labels import one_line
from hesabketab.core.infra.custom_fields import CustomFieldRepository, field_from_row
from hesabketab.core.infra.tables_custom_fields import CUSTOM_FIELD_INDEX
from hesabketab.kernel.canonical import decimal_text
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork
from hesabketab.kernel.http.authorizer import ScopeRef, current_authorizer
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError
from hesabketab.kernel.http.listing import Op
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.text.normalize import fa_search_key

__all__ = [
    "CustomFieldDef",
    "CustomFieldDefIn",
    "CustomFieldDefOut",
    "CustomFieldDefPatch",
    "CustomFieldFilter",
    "CustomFieldSchemaOut",
    "CustomFieldService",
    "DataType",
    "FieldOption",
]

MAX_FILTER_VALUES = 100
_INDEX_PREFIX = 200  # طول پیشوند ایندکس cfi_text_idx
_I = CUSTOM_FIELD_INDEX.c


# ---------------------------------------------------------------- ورودی و خروجی


Label = Annotated[str, Field(min_length=1, max_length=100), AfterValidator(one_line)]
EntityType = Annotated[str, Field(max_length=120, pattern=r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$")]
FieldCode = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,62}$")]
Permission = Annotated[str, Field(max_length=120, pattern=r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*){1,4}$")]
Bound = Annotated[str, Field(pattern=r"^-?[0-9]{1,18}(\.[0-9]{1,6})?$", description="Decimal number as text.")]
MaxLength = Annotated[StrictInt, Field(ge=1, le=4000)]
Position = Annotated[StrictInt, Field(ge=0, le=10_000)]


class CustomFieldOption(Dto):
    code: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_.-]{0,62}$")]
    label_fa: Label
    label_en: Label | None = None
    is_active: StrictBool = Field(default=True, description="An option in use is never removed, only turned off.")


Options = Annotated[list[CustomFieldOption], Field(min_length=1, max_length=MAX_OPTIONS)]


class CustomFieldDefIn(Dto):
    entity_type: EntityType
    code: FieldCode
    label_fa: Label
    label_en: Label | None = None
    data_type: DataType
    ref_entity: EntityType | None = Field(default=None, description="Record type a `ref` field points to.")
    options: Options | None = None
    is_required: StrictBool = Field(default=False, description="A required field needs a default value.")
    default_value: JsonValue = None
    max_length: MaxLength | None = None
    min_value: Bound | None = None
    max_value: Bound | None = None
    is_indexed: StrictBool = Field(default=False, description="Lets lists filter and search by this field.")
    read_permission: Permission | None = Field(default=None, description="Permission needed to see the value.")
    write_permission: Permission | None = Field(default=None, description="Permission needed to change the value.")
    position: Position = 0


class CustomFieldDefPatch(Dto):
    """فقط کلیدهای فرستاده‌شده عوض می‌شوند؛ `null` مقدار اختیاری را برمی‌دارد. نوع و کد هرگز عوض نمی‌شود."""

    label_fa: Label | None = None
    label_en: Label | None = None
    options: Options | None = None
    is_required: StrictBool | None = None
    default_value: JsonValue = None
    max_length: MaxLength | None = None
    min_value: Bound | None = None
    max_value: Bound | None = None
    is_indexed: StrictBool | None = None
    read_permission: Permission | None = None
    write_permission: Permission | None = None
    position: Position | None = None
    status: Literal["active", "deprecated"] | None = None


_REQUIRED_COLUMNS = ("label_fa", "is_required", "is_indexed", "position", "status")


class CustomFieldDefOut(Dto):
    id: UUID
    entity_type: str
    code: str
    label_fa: str
    label_en: str | None
    data_type: DataType
    ref_entity: str | None
    options: list[CustomFieldOption] | None
    is_required: bool
    default_value: JsonValue
    max_length: int | None
    min_value: str | None
    max_value: str | None
    is_indexed: bool
    read_permission: str | None
    write_permission: str | None
    position: int
    status: Literal["active", "deprecated"]
    created_at: AwareDatetime
    updated_at: AwareDatetime
    row_version: int

    @classmethod
    def from_row(cls, row: Mapping[Any, Any] | RowMapping) -> Self:
        values = {name: row[name] for name in cls.model_fields}
        for name in ("min_value", "max_value"):
            values[name] = None if values[name] is None else decimal_text(values[name])
        return cls(**values)


class CustomFieldSchemaOut(Dto):
    entity_type: str
    json_schema: dict[str, JsonValue] = Field(description="JSON Schema (2020-12) of the `custom` object.")


# ---------------------------------------------------------------- شرط جست‌وجو


@dataclass(frozen=True, slots=True)
class CustomFieldFilter:
    """یک شرط روی یک فیلد. `entity_id` و `document` ستون‌های `id` و `custom` جدول صاحب‌اند و `value` مقدار JSON است."""

    field: CustomFieldDef
    op: Op
    value: Any
    entity_id: ColumnElement[Any]
    document: ColumnElement[Any]


def _text_key(value: str) -> str:
    return fa_search_key(value)


_COLUMNS: Mapping[DataType, tuple[ColumnElement[Any], Callable[[Any], Any]]] = {
    DataType.TEXT: (_I.value_text, _text_key),
    DataType.ENUM: (_I.value_text, _text_key),
    DataType.REF: (_I.value_text, _text_key),
    DataType.MULTI_ENUM: (_I.value_text, str),  # کد خام هر گزینه یک ردیف دارد
    DataType.INT: (_I.value_num, Decimal),
    DataType.DECIMAL: (_I.value_num, Decimal),
    DataType.DATE: (_I.value_date, date.fromisoformat),
    DataType.BOOL: (_I.value_bool, bool),
}
_RANGED = frozenset({DataType.INT, DataType.DECIMAL, DataType.DATE})
_COMPARE: Mapping[Op, Callable[[ColumnElement[Any], Any], ColumnElement[bool]]] = {
    Op.GT: lambda c, v: c > v,
    Op.GTE: lambda c, v: c >= v,
    Op.LT: lambda c, v: c < v,
    Op.LTE: lambda c, v: c <= v,
}


class CustomFieldService:
    def __init__(self) -> None:
        self._store = CustomFieldRepository()

    # ------------------------------------------------------------ تعریف

    def list_fields(self) -> Select[Any]:
        return self._store.listing()

    async def get(self, uow: UnitOfWork, field_id: UUID) -> CustomFieldDefOut:
        row = await self._store.row(uow, field_id)
        if row is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return CustomFieldDefOut.from_row(row)

    async def define(self, uow: UnitOfWork, body: CustomFieldDefIn) -> CustomFieldDefOut:
        """فیلد تازه. ردیف‌های موجود تا ویرایش بعدی مقدار پیش‌فرض فیلد اجباری را نمی‌گیرند."""
        entities = await self._store.entities(uow)
        if body.entity_type not in entities:
            raise _refused("/entity_type", ErrorCode.CUSTOM_FIELD_UNKNOWN)
        values = _columns(body.model_dump())
        field = _checked(field_from_row(values | {"id": uuid7(), "status": "active"}), entities)
        await self._check_permissions(uow, field)
        await self._check_limit(uow, field, entities[body.entity_type])
        row = await self._store.insert(uow, values | {"default_value": field.default_value})
        self._audit(uow, "core.custom_field.create", row, {"data_type": body.data_type, "label": body.label_fa})
        return CustomFieldDefOut.from_row(row)

    async def update(
        self, uow: UnitOfWork, field_id: UUID, body: CustomFieldDefPatch, expected_version: int
    ) -> CustomFieldDefOut:
        """تغییر تعریف. مقدارهای ذخیره‌شده دست نمی‌خورند؛ محدودهٔ تازه از ویرایش بعدی هر ردیف سنجیده می‌شود.

        برداشتن یا عوض کردن مجوز یک فیلد خود همان مجوز را می‌خواهد؛ وگرنه مدیر فیلدها با یک PATCH مقدار پنهان را می‌دید.
        """
        row = await self._store.row(uow, field_id)
        if row is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        if row["row_version"] != expected_version:
            raise ProblemError(ErrorCode.CONCURRENCY_STALE)
        sent = body.model_dump(exclude_unset=True)
        for name in _REQUIRED_COLUMNS:
            if name in sent and sent[name] is None:
                raise _refused(f"/{name}", ErrorCode.VALIDATION_INVALID)
        before = dict(row)
        changes = {name: value for name, value in _columns(sent).items() if value != before[name]}
        if not changes:
            return CustomFieldDefOut.from_row(row)
        for name in ("read_permission", "write_permission"):
            if name in changes and before[name] is not None:
                await current_authorizer().require(uow, before[name], ScopeRef())
        entities = await self._store.entities(uow)
        field = _checked(field_from_row(before | changes), entities)
        kept = {o.code for o in field.options}
        if any(o.code not in kept for o in field_from_row(row).options):
            raise _refused("/options", ErrorCode.CUSTOM_FIELD_DEFINITION_FIXED)
        await self._check_permissions(uow, field)
        if "status" in changes and field.status == "active":
            await self._check_limit(uow, field, entities[field.entity_type])
        if "default_value" in changes:
            changes["default_value"] = field.default_value
        updated = await self._store.update(uow, field_id, changes, expected_version)
        diff = {name: [_shown(before[name]), _shown(value)] for name, value in changes.items()}
        self._audit(uow, "core.custom_field.update", updated, {"changes": diff})
        return CustomFieldDefOut.from_row(updated)

    async def schema(self, uow: UnitOfWork, entity_type: str, *, scope: ScopeRef | None = None) -> dict[str, Any]:
        """طرح JSON فیلدهای فعالی که این کاربر می‌بیند؛ فیلدی که فقط می‌بیند `readOnly` است."""
        if entity_type not in await self._store.entities(uow):
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        active = [f for f in await self.fields(uow, entity_type) if f.status == "active"]
        rights = _Rights(uow, scope)
        shown = [f for f in active if await rights.holds(f.read_permission)]
        fixed = frozenset({f.code for f in shown if not await rights.holds(f.write_permission)})
        return json_schema(entity_type, shown, fixed)

    # ------------------------------------------------------------ مقدار

    async def fields(self, uow: UnitOfWork, entity_type: str) -> tuple[CustomFieldDef, ...]:
        return await self._store.fields(uow, entity_type)

    def validate(
        self, defs: Sequence[CustomFieldDef], values: Mapping[str, Any], *, pointer: str = "/custom"
    ) -> dict[str, Any]:
        """شیء ذخیره‌شدنی، یا ۴۲۲ با نشانی هر فیلد نادرست. همتای تریگر `core.custom_fields_check`.

        `null` و متن خالی یعنی نبود مقدار؛ فیلد اجباری غایب مقدار پیش‌فرضش را می‌گیرد.
        """
        known = {f.code: f for f in defs}
        clean: dict[str, Any] = {}
        errors: list[FieldError] = []
        for code, raw in values.items():
            field = known.get(code)
            value = None if field is None else normalized_value(field, raw)
            if field is None:
                errors.append(FieldError(pointer=f"{pointer}/{code}", code=ErrorCode.CUSTOM_FIELD_UNKNOWN))
            elif value is not None and not value_is_valid(field, value):
                errors.append(FieldError(pointer=f"{pointer}/{code}", code=ErrorCode.CUSTOM_FIELD_INVALID_VALUE))
            elif value is not None:
                clean[code] = value
        if errors:
            raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=errors[:20])
        missing = {f.code: f.default_value for f in defs if f.is_required and f.status == "active"}
        return missing | clean

    async def merge(
        self,
        uow: UnitOfWork,
        defs: Sequence[CustomFieldDef],
        incoming: Mapping[str, Any],
        *,
        current: Mapping[str, Any] | None = None,
        scope: ScopeRef | None = None,
        pointer: str = "/custom",
    ) -> dict[str, Any]:
        """مقدار تازهٔ ستون `custom`: کلید نفرستاده همان می‌ماند، چون کاربر فیلدی را که نمی‌بیند هم نمی‌فرستد.

        نوشتن فیلدی که مجوزش را ندارد `core.field.write_denied` با کد همان فیلد است، حتی اگر فقط آن را بردارد. فرستادن
        همان مقدار پیشین تغییر نیست، جز فیلدی که کاربر نمی‌بیند: پاسخ متفاوت برای «همان مقدار» آن را با حدس زدن لو
        می‌داد. وقتی چیزی عوض شود کل شیء دوباره سنجیده می‌شود (همان کار تریگر)، پس مقدار قدیمی که با محدودهٔ تازه
        نمی‌خواند نشانی فیلد خودش را می‌گیرد.
        """
        before = dict(current or {})
        rights = _Rights(uow, scope)
        changed = current is None or bool(incoming.keys() - {f.code for f in defs})
        for field in defs:
            if field.code in incoming:
                same = _same(normalized_value(field, incoming[field.code]), before.get(field.code))
                needed = [field.read_permission] if same else [field.read_permission, field.write_permission]
                await rights.require_field(field.code, needed)
                changed = changed or not same
        return self.validate(defs, before | dict(incoming), pointer=pointer) if changed else before

    async def visible(
        self,
        uow: UnitOfWork,
        defs: Sequence[CustomFieldDef],
        document: Mapping[str, Any],
        *,
        scope: ScopeRef | None = None,
    ) -> dict[str, Any]:
        """مقدارهایی که این کاربر می‌بیند؛ فیلد بی‌مجوز از پاسخ حذف می‌شود."""
        rights = _Rights(uow, scope)
        return {f.code: document[f.code] for f in defs if f.code in document and await rights.sees(f.read_permission)}

    # ------------------------------------------------------------ جست‌وجو

    async def filter_clause(
        self, uow: UnitOfWork, entity_type: str, f: CustomFieldFilter, *, scope: ScopeRef | None = None
    ) -> ColumnElement[bool]:
        """شرط SQL یک فیلتر. فیلد نمایه‌شده از `custom_field_index` و بقیه فقط با برابری از ایندکس GIN ستون `custom`.

        فیلتر فیلدی که کاربر نمی‌بیند ۴۰۳ است، حتی «دارد یا ندارد»: با چند پرسش پیاپی مقدار پنهان پیدا می‌شد. فهرست
        منبعی که شرکت دارد باید `scope` همان شرکت را بدهد (مثل `merge` و `visible`)؛ بی آن، مجوز در هر شرکتی بس است.
        """
        if f.field.entity_type != entity_type:
            raise ValueError(f"{f.field.code} is not a field of {entity_type}")
        await _Rights(uow, scope).require(f.field.read_permission)
        if f.op is Op.ISNULL:
            present: ColumnElement[bool] = f.document.has_key(f.field.code)
            return not_(present) if f.value else present
        return _indexed(f) if f.field.is_indexed else _contained(f)

    # ------------------------------------------------------------ درونی

    async def _check_permissions(self, uow: UnitOfWork, field: CustomFieldDef) -> None:
        wanted = {"read_permission": field.read_permission, "write_permission": field.write_permission}
        unknown = await self._store.unknown_permissions(uow, [code for code in wanted.values() if code])
        for name, code in wanted.items():
            if code in unknown:
                raise _refused(f"/{name}", ErrorCode.VALIDATION_INVALID)

    async def _check_limit(self, uow: UnitOfWork, field: CustomFieldDef, maximum: int) -> None:
        if await self._store.count_active(uow, field.entity_type, besides=field.id) >= maximum:
            raise ProblemError(ErrorCode.CUSTOM_FIELD_LIMIT_REACHED, params={"max": maximum})

    @staticmethod
    def _audit(uow: UnitOfWork, action: str, row: RowMapping, details: Mapping[str, Any]) -> None:
        uow.record_audit(
            AuditEntry(
                action=action,
                resource_type="core.custom_field",
                resource_id=row["id"],
                details={"entity_type": row["entity_type"], "code": row["code"], **details},
            )
        )


class _Rights:
    """مجوزهای همین فراخوانی، هرکدام یک بار سنجیده.

    منبعی که شرکت ندارد (مثل طرف حساب) مال همهٔ کسب‌وکار است و داشتن مجوز در هر دامنه‌ای بس است؛ منبع یک شرکت مجوز
    همان شرکت و شعبه را می‌خواهد.
    """

    def __init__(self, uow: UnitOfWork, scope: ScopeRef | None) -> None:
        self._uow = uow
        self._scope = scope or ScopeRef()
        self._known: dict[str, bool] = {}

    async def require(self, permission: str | None) -> None:
        """مثل هر کار دیگر: رد مجوز حساس در ممیزی می‌ماند و مجوز بحرانی عامل دوم تازه می‌خواهد."""
        if permission is None:
            return
        if self._scope == ScopeRef():
            await current_authorizer().scope_filter(self._uow, permission)
        else:
            await current_authorizer().require(self._uow, permission, self._scope)

    async def require_field(self, code: str, permissions: Sequence[str | None]) -> None:
        try:
            for permission in permissions:
                await self.require(permission)
        except ProblemError as exc:
            if exc.code is not ErrorCode.AUTH_FORBIDDEN:
                raise
            raise ProblemError(ErrorCode.FIELD_WRITE_DENIED, params={"field": code}) from exc

    async def holds(self, permission: str | None) -> bool:
        if permission is None:
            return True
        if permission not in self._known:
            scope = None if self._scope == ScopeRef() else self._scope
            self._known[permission] = await current_authorizer().holds(self._uow, permission, scope)
        return self._known[permission]

    async def sees(self, permission: str | None) -> bool:
        """خود مقدار را می‌بیند. داشتن مجوز بس نیست: دیدن چیزی مثل حقوق عامل دوم تازه هم می‌خواهد."""
        if not await self.holds(permission):
            return False
        try:
            await self.require(permission)
        except ProblemError as exc:
            if exc.code is not ErrorCode.AUTH_MFA_STEP_UP_REQUIRED:
                raise
            return False
        return True


def _same(value: Any, stored: Any) -> bool:
    """برابری JSON: در پایتون `True == 1` است ولی این دو یک مقدار نیستند."""
    return type(value) is type(stored) and value == stored


def _columns(values: Mapping[str, Any]) -> dict[str, Any]:
    """ورودی HTTP به مقدار ستون‌ها."""
    columns = dict(values)
    for name in ("min_value", "max_value"):
        if columns.get(name) is not None:
            columns[name] = Decimal(columns[name])
    return columns


def _checked(field: CustomFieldDef, entities: Mapping[str, int]) -> CustomFieldDef:
    """تعریف با مقدار پیش‌فرض نرمال‌شده، یا ۴۲۲ با نشانی هر ستون نادرست."""
    field = replace(field, default_value=normalized_value(field, field.default_value))
    problems = definition_problems(field, entities)
    if problems:
        code = {"default_value": ErrorCode.CUSTOM_FIELD_INVALID_VALUE}
        errors = [FieldError(pointer=f"/{p}", code=code.get(p, ErrorCode.VALIDATION_INVALID)) for p in problems]
        raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=errors)
    return field


def _shown(value: Any) -> Any:
    return decimal_text(value) if isinstance(value, Decimal) else value


def _indexed(f: CustomFieldFilter) -> ColumnElement[bool]:
    kind = f.field.data_type
    column, convert = _COLUMNS[kind]
    match f.op:
        case Op.EQ:
            condition = _equals(column, convert(_scalar(f, f.value)))
        case Op.IN:
            condition = or_(*(_equals(column, convert(_scalar(f, v))) for v in _several(f)))
        case Op.GT | Op.GTE | Op.LT | Op.LTE if kind in _RANGED:
            condition = _COMPARE[f.op](column, convert(_scalar(f, f.value)))
        case Op.BETWEEN if kind in _RANGED:
            values = _several(f)
            if len(values) != 2:  # noqa: PLR2004 — دو سر بازه
                raise _bad_filter(f, ErrorCode.VALIDATION_INVALID)
            condition = column.between(*(convert(_scalar(f, v)) for v in values))
        case Op.CONTAINS | Op.STARTSWITH if kind is DataType.TEXT:
            if not isinstance(f.value, str) or not (needle := fa_search_key(f.value)):
                raise _bad_filter(f, ErrorCode.VALIDATION_INVALID)
            matches = column.contains if f.op is Op.CONTAINS else column.startswith
            condition = matches(needle, autoescape=True)
        case _:
            raise _bad_filter(f, ErrorCode.CUSTOM_FIELD_NOT_FILTERABLE)
    return f.entity_id.in_(select(_I.entity_id).where(_I.field_id == f.field.id, condition))


def _equals(column: ColumnElement[Any], value: Any) -> ColumnElement[bool]:
    if column is not _I.value_text:
        same: ColumnElement[bool] = column == value
        return same
    # ایندکس فقط پیشوند متن را دارد تا متن بلند از سقف صفحهٔ btree نگذرد؛ برابری کامل را شرط دوم می‌سنجد
    prefix = func.left(column, _INDEX_PREFIX) == func.left(value, _INDEX_PREFIX)
    return and_(prefix, column == value)


def _contained(f: CustomFieldFilter) -> ColumnElement[bool]:
    if f.op not in {Op.EQ, Op.IN}:
        raise _bad_filter(f, ErrorCode.CUSTOM_FIELD_NOT_FILTERABLE)
    values = [f.value] if f.op is Op.EQ else _several(f)
    several = f.field.data_type is DataType.MULTI_ENUM
    wanted = (_scalar(f, v) for v in values)
    return or_(*(f.document.contains({f.field.code: [v] if several else v}) for v in wanted))


def _several(f: CustomFieldFilter) -> list[Any]:
    if not isinstance(f.value, (list, tuple)) or not 1 <= len(f.value) <= MAX_FILTER_VALUES:
        raise _bad_filter(f, ErrorCode.VALIDATION_INVALID)
    return list(f.value)


def _scalar(f: CustomFieldFilter, value: Any) -> Any:
    """مقدار یک شرط با همان شکل ذخیره‌شده. محدودهٔ فیلد این‌جا مهم نیست: «کمتر از ۱۰۰» در فیلد ۰ تا ۵۰ هم معنا دارد."""
    several = f.field.data_type is DataType.MULTI_ENUM
    field = replace(f.field, min_value=None, max_value=None, max_length=None)
    value = normalized_value(field, value)
    if value is None or not value_is_valid(field, [value] if several else value):
        raise _bad_filter(f, ErrorCode.VALIDATION_INVALID)
    return value


def _bad_filter(f: CustomFieldFilter, code: ErrorCode) -> ProblemError:
    return _refused(f"/query/custom.{f.field.code}", code)


def _refused(pointer: str, code: ErrorCode) -> ProblemError:
    return ProblemError(ErrorCode.VALIDATION_FAILED, errors=[FieldError(pointer=pointer, code=code)])
