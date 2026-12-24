"""تنظیمات (۰۲ §۵.۹): خواندن مقدار مؤثر با نوع پایتون، نوشتن در سطح مستأجر، شرکت، شعبه یا کاربر، و تاریخچه.

کد ماژول‌ها کلید را یک بار با نوعش اعلام می‌کند و با همان می‌خواند:

```python
DEVICE_WINDOW = SettingKey.integer("core.numbering.device_window")
window = await settings.get(uow, DEVICE_WINDOW, company_id=company_id)   # int
```
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal, Self, cast
from uuid import UUID
from weakref import WeakKeyDictionary

from pydantic import AwareDatetime, BaseModel, Field, JsonValue
from sqlalchemy import RowMapping, Select

from hesabketab.contracts.dto import Dto
from hesabketab.contracts.events.core import SettingChanged
from hesabketab.core.domain.settings import (
    MAX_JSON_BYTES,
    SECRET_MASK,
    Effective,
    Level,
    SettingDefinition,
    SettingScope,
    Source,
    StoredSetting,
    effective,
    value_problems,
)
from hesabketab.core.infra.settings import SettingsRepository
from hesabketab.kernel.canonical import canonical_json, decimal_text
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork
from hesabketab.kernel.http.authorizer import ScopeRef, current_authorizer
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError

__all__ = [
    "Level",
    "SettingDefinitionOut",
    "SettingDefinitionsOut",
    "SettingHistoryOut",
    "SettingIn",
    "SettingKey",
    "SettingLevel",
    "SettingLevelOut",
    "SettingOut",
    "SettingScope",
    "SettingsOut",
    "SettingsService",
    "Source",
    "UserSettingIn",
]

READ = "core.setting.read"
SELF = "core.setting.self"

type SettingLevel = Literal["tenant", "company", "branch"]
type Version = int


@dataclass(frozen=True, slots=True)
class SettingKey[T]:
    """کلید تنظیم با نوع پایتون آن. نوع باید با `value_type` کاتالوگ بخواند (آزمون قرارداد آن را می‌سنجد)."""

    name: str
    value_type: str
    parse: Callable[[Any], T]
    dump: Callable[[T], JsonValue]

    @classmethod
    def boolean(cls, name: str) -> SettingKey[bool]:
        return SettingKey(name, "bool", bool, bool)

    @classmethod
    def integer(cls, name: str) -> SettingKey[int]:
        return SettingKey(name, "int", int, int)

    @classmethod
    def decimal(cls, name: str) -> SettingKey[Decimal]:
        return SettingKey(name, "decimal", Decimal, decimal_text)

    @classmethod
    def text(cls, name: str) -> SettingKey[str]:
        return SettingKey(name, "text", str, str)

    @classmethod
    def date(cls, name: str) -> SettingKey[date]:
        return SettingKey(name, "date", date.fromisoformat, date.isoformat)

    @classmethod
    def duration(cls, name: str) -> SettingKey[timedelta]:
        return SettingKey(name, "duration_s", lambda value: timedelta(seconds=value), _whole_seconds)

    @classmethod
    def enum[E: StrEnum](cls, name: str, members: type[E]) -> SettingKey[E]:
        return SettingKey(name, "enum", members, lambda value: value.value)

    @classmethod
    def json[M: BaseModel](cls, name: str, model: type[M]) -> SettingKey[M]:
        return SettingKey(name, "json", model.model_validate, lambda value: value.model_dump(mode="json"))


def _whole_seconds(value: timedelta) -> int:
    return value // timedelta(seconds=1)


# ---------------------------------------------------------------- ورودی و خروجی


class SettingDefinitionOut(Dto):
    key: str
    module: str
    value_type: str
    enum_values: list[str] | None
    min_value: str | None
    max_value: str | None
    max_length: int | None
    json_schema: dict[str, JsonValue] | None
    allowed_levels: list[Level]
    default_value: JsonValue
    read_permission: str | None
    write_permission: str
    description_key: str
    is_deprecated: bool

    @classmethod
    def of(cls, d: SettingDefinition) -> Self:
        return cls(
            key=d.key,
            module=d.module,
            value_type=d.value_type,
            enum_values=list(d.enum_values) if d.enum_values is not None else None,
            min_value=decimal_text(d.min_value) if d.min_value is not None else None,
            max_value=decimal_text(d.max_value) if d.max_value is not None else None,
            max_length=d.max_length,
            json_schema=dict(d.json_schema) if d.json_schema is not None else None,
            allowed_levels=[level for level in Level if level in d.allowed_levels],
            default_value=d.default_value,
            read_permission=d.read_permission,
            write_permission=d.write_permission,
            description_key=d.description_key,
            is_deprecated=d.is_deprecated,
        )


class SettingDefinitionsOut(Dto):
    data: list[SettingDefinitionOut]


class SettingLevelOut(Dto):
    """مقدار ذخیره‌شده در یک سطح. مقدار پنهان به شکل `***` می‌آید."""

    key: str
    level: Level
    company_id: UUID | None
    branch_id: UUID | None
    value: JsonValue
    row_version: int

    @classmethod
    def of(cls, stored: StoredSetting, *, secret: bool) -> Self:
        return cls(
            key=stored.key,
            level=stored.scope.level,
            company_id=stored.scope.company_id,
            branch_id=stored.scope.branch_id,
            value=SECRET_MASK if secret else stored.value,
            row_version=stored.row_version,
        )


class SettingOut(Dto):
    """مقدار مؤثر، منبع آن و مقدارهای ذخیره‌شدهٔ همین مسیر (مستأجر، شرکت، شعبه، کاربر)."""

    key: str
    value: JsonValue
    source: Source
    default_value: JsonValue
    platform_cap: int | None = Field(description="Highest value the platform allows; null when there is no cap.")
    stored: list[SettingLevelOut]

    @classmethod
    def of(cls, d: SettingDefinition, stored: Iterable[StoredSetting], now: Effective, cap: int | None) -> Self:
        rows = sorted((s for s in stored if s.key == d.key), key=lambda s: list(Level).index(s.scope.level))
        secret = d.is_secret and now.source is not Source.DEFAULT
        return cls(
            key=d.key,
            value=SECRET_MASK if secret else now.value,
            source=now.source,
            default_value=d.default_value,
            platform_cap=cap if d.platform_cap_key is not None else None,
            stored=[SettingLevelOut.of(s, secret=d.is_secret) for s in rows],
        )


class SettingsOut(Dto):
    data: list[SettingOut]


class SettingIn(Dto):
    level: SettingLevel
    company_id: UUID | None = Field(default=None, description="Required for levels company and branch.")
    branch_id: UUID | None = Field(default=None, description="Required for level branch.")
    value: JsonValue


class UserSettingIn(Dto):
    value: JsonValue


class SettingHistoryOut(Dto):
    id: UUID
    level: Level
    company_id: UUID | None
    branch_id: UUID | None
    op: Literal["insert", "update", "delete"]
    old_value: JsonValue
    new_value: JsonValue
    version: int
    changed_by: UUID | None
    changed_at: AwareDatetime

    @classmethod
    def from_row(cls, row: Mapping[Any, Any] | RowMapping) -> Self:
        return cls(**{name: row[name] for name in cls.model_fields})

    @classmethod
    def masked(cls, row: Mapping[Any, Any] | RowMapping) -> Self:
        """تاریخچهٔ راز: این‌که عوض شده پیداست، خود مقدار نه."""
        values = dict(row)
        for name in ("old_value", "new_value"):
            values[name] = None if values[name] is None else SECRET_MASK
        return cls.from_row(values)


# ---------------------------------------------------------------- سرویس


type _CacheKey = tuple[str, UUID | None, UUID | None, UUID | None]

# مقدارهای خوانده‌شدهٔ هر تراکنش. میان همهٔ نمونه‌های سرویس مشترک است: نوشتن از هر نمونه‌ای آن را برای همه پاک می‌کند.
_READ_IN_TX: WeakKeyDictionary[UnitOfWork, dict[_CacheKey, Any]] = WeakKeyDictionary()


class SettingsService:
    def __init__(self, repository: SettingsRepository | None = None) -> None:
        self._settings = repository or SettingsRepository()

    async def get[T](
        self,
        uow: UnitOfWork,
        key: SettingKey[T],
        *,
        company_id: UUID | None = None,
        branch_id: UUID | None = None,
        user_id: UUID | None = None,
    ) -> T:
        """مقدار مؤثر برای کد: کاربر، شعبه، شرکت، مستأجر، پیش‌فرض (و سقف پلتفرم). مجوز نمی‌خواهد."""
        cache = _READ_IN_TX.setdefault(uow, {})
        wanted = (key.name, company_id, branch_id, user_id)
        value = cache.get(wanted)
        if value is None:
            value = await self._settings.effective(
                uow, key.name, company_id=company_id, branch_id=branch_id, user_id=user_id
            )
            if value is None:
                raise LookupError(f"setting {key.name} is not in core.setting_def")
            if not uow.session.in_nested_transaction():  # بازگشت savepoint مقدار را پس می‌گیرد و کش از آن خبر ندارد
                cache[wanted] = value
        return key.parse(value)

    async def set[T](
        self,
        uow: UnitOfWork,
        key: SettingKey[T],
        value: T,
        *,
        level: Level,
        company_id: UUID | None = None,
        branch_id: UUID | None = None,
        user_id: UUID | None = None,
        expected_version: int | None = None,
    ) -> Version:
        """مقدار را در یک سطح می‌گذارد و نسخهٔ تازه را برمی‌گرداند. `expected_version=None` یعنی هنوز مقداری نیست."""
        scope = SettingScope(level, company_id, branch_id, user_id)
        stored = await self._put(uow, key.name, scope, key.dump(value), expected_version)
        return stored.row_version

    async def reset(
        self,
        uow: UnitOfWork,
        key: SettingKey[Any],
        *,
        level: Level,
        company_id: UUID | None = None,
        branch_id: UUID | None = None,
        user_id: UUID | None = None,
        expected_version: int,
    ) -> None:
        """مقدار این سطح را برمی‌دارد؛ از آن پس مقدار سطح بالاتر به ارث می‌رسد."""
        await self.remove(uow, key.name, SettingScope(level, company_id, branch_id, user_id), expected_version)

    # ------------------------------------------------------------ صفحهٔ تنظیمات

    async def definitions(self, uow: UnitOfWork) -> SettingDefinitionsOut:
        return SettingDefinitionsOut(data=[SettingDefinitionOut.of(d) for d in await self._settings.definitions(uow)])

    async def listing(self, uow: UnitOfWork, *, company_id: UUID | None, branch_id: UUID | None) -> SettingsOut:
        """همهٔ تنظیم‌هایی که کاربر می‌بیند، با مقدار مؤثر در این شرکت و شعبه و منبع هر کدام."""
        scope = await self._visible_scope(uow, company_id, branch_id)
        definitions = await self._readable(uow, await self._settings.definitions(uow), scope)
        stored = await self._settings.stored(uow, company_id=company_id, branch_id=branch_id)
        caps = await self._settings.caps(uow)
        return SettingsOut(
            data=[
                SettingOut.of(
                    d,
                    stored,
                    effective(d, stored, cap=caps.get(d.key), company_id=company_id, branch_id=branch_id),
                    caps.get(d.key),
                )
                for d in definitions
            ]
        )

    async def put(self, uow: UnitOfWork, key: str, body: SettingIn, expected_version: int | None) -> SettingLevelOut:
        """`expected_version=None` یعنی این سطح هنوز مقداری ندارد (`If-None-Match: *`)."""
        scope = SettingScope(Level(body.level), body.company_id, body.branch_id)
        stored = await self._put(uow, key, scope, body.value, expected_version)
        definition = await self._definition(uow, key)
        return SettingLevelOut.of(stored, secret=definition.is_secret)

    async def remove(self, uow: UnitOfWork, key: str, scope: SettingScope, expected_version: int) -> None:
        definition = await self._writable(uow, key, scope)
        stored = await self._settings.find(uow, key, scope)
        if stored is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        await self._settings.delete(uow, stored, expected_version)
        self._changed(uow, definition, stored, "core.setting.reset", [stored.value, None], stored.row_version + 1)

    async def history(
        self, uow: UnitOfWork, key: str
    ) -> tuple[Select[Any], Callable[[Mapping[str, Any]], SettingHistoryOut]]:
        """پرس‌وجوی تاریخچه در دامنهٔ کاربر، و سازندهٔ ردیف.

        تعریفی که مجوز خواندن جدا دارد فقط در شرکت و شعبه‌ای دیده می‌شود که کاربر هر دو مجوز را در آن دارد.
        """
        definition = await self._definition(uow, key)
        needed = [READ] if definition.read_permission is None else [READ, definition.read_permission]
        stmt = self._settings.history(key, [await current_authorizer().scope_filter(uow, p) for p in needed])
        return stmt, SettingHistoryOut.masked if definition.is_secret else SettingHistoryOut.from_row

    # ------------------------------------------------------------ تنظیم شخصی

    async def own(self, uow: UnitOfWork, key: str, *, company_id: UUID | None = None) -> SettingOut:
        """مقدار مؤثر همین کاربر، و انتخاب خودش اگر چیزی گذاشته باشد.

        شرکت نام‌برده باید همان باشد که کاربر در فهرست تنظیمات هم می‌بیند. ردیف‌های مستأجر و شرکت در پاسخ نیستند، فقط
        اثرشان در مقدار مؤثر.
        """
        definition, user_id = await self._personal(uow, key)
        scope = ScopeRef(company_id=company_id)
        if company_id is not None:
            await self._visible_scope(uow, company_id, None)
        if not await self._readable(uow, [definition], scope):
            raise ProblemError(ErrorCode.AUTH_FORBIDDEN)
        stored = await self._settings.stored(uow, keys=[key], company_id=company_id, user_id=user_id)
        cap = (await self._settings.caps(uow)).get(key)
        now = effective(definition, stored, cap=cap, company_id=company_id, user_id=user_id)
        return SettingOut.of(definition, [s for s in stored if s.scope.level is Level.USER], now, cap)

    async def put_own(
        self, uow: UnitOfWork, key: str, body: UserSettingIn, expected_version: int | None
    ) -> SettingLevelOut:
        definition, user_id = await self._personal(uow, key)
        scope = SettingScope(Level.USER, user_id=user_id)
        stored = await self._put(uow, key, scope, body.value, expected_version)
        return SettingLevelOut.of(stored, secret=definition.is_secret)

    async def remove_own(self, uow: UnitOfWork, key: str, expected_version: int) -> None:
        _, user_id = await self._personal(uow, key)
        await self.remove(uow, key, SettingScope(Level.USER, user_id=user_id), expected_version)

    async def _personal(self, uow: UnitOfWork, key: str) -> tuple[SettingDefinition, UUID]:
        await current_authorizer().require(uow, SELF, ScopeRef())
        user_id = uow.ctx.principal.user_id
        if user_id is None:  # کلید API و دستگاه تنظیم شخصی ندارند
            raise ProblemError(ErrorCode.AUTH_FORBIDDEN)
        definition = await self._definition(uow, key)
        if Level.USER not in definition.allowed_levels:
            raise _refused("/key", ErrorCode.SETTING_LEVEL_NOT_ALLOWED)
        return definition, user_id

    # ------------------------------------------------------------ درونی

    async def _definition(self, uow: UnitOfWork, key: str) -> SettingDefinition:
        definition = await self._settings.definition(uow, key)
        if definition is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return definition

    async def _writable(self, uow: UnitOfWork, key: str, scope: SettingScope) -> SettingDefinition:
        """تعریفی که این کاربر در این دامنه می‌نویسد، یا خطا. ترتیب: دامنه، مجوز، وجود شرکت و شعبه، سطح."""
        definition = await self._definition(uow, key)
        if not scope.is_complete:
            raise _refused("/level", ErrorCode.SETTING_LEVEL_NOT_ALLOWED)
        where = ScopeRef(company_id=scope.company_id, branch_id=scope.branch_id)
        if scope.level is Level.USER:
            if scope.user_id != uow.ctx.principal.user_id:  # هیچ‌کس، حتی مدیر، سلیقهٔ دیگری را عوض نمی‌کند
                raise ProblemError(ErrorCode.AUTH_FORBIDDEN)
            await current_authorizer().require(uow, SELF, where)
        else:
            await current_authorizer().require(uow, definition.write_permission, where)
        if not await self._settings.scope_exists(uow, scope.company_id, scope.branch_id):
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        if scope.level not in definition.allowed_levels:
            raise _refused("/level", ErrorCode.SETTING_LEVEL_NOT_ALLOWED)
        return definition

    async def _put(
        self, uow: UnitOfWork, key: str, scope: SettingScope, value: Any, expected_version: int | None
    ) -> StoredSetting:
        definition = await self._writable(uow, key, scope)
        if definition.is_deprecated:
            raise _refused("/key", ErrorCode.SETTING_DEPRECATED)
        _check_value(definition, value)
        current = await self._settings.find(uow, key, scope)
        if (current.row_version if current else None) != expected_version:
            raise ProblemError(ErrorCode.CONCURRENCY_STALE)
        if current is None:
            stored = await self._settings.insert(uow, key, scope, value)
        elif canonical_json(current.value) == canonical_json(value):
            return current
        else:
            stored = await self._settings.update(uow, current, value, current.row_version)
        change = [current.value if current else None, value]
        self._changed(uow, definition, stored, "core.setting.update", change, stored.row_version)
        return stored

    def _changed(
        self,
        uow: UnitOfWork,
        definition: SettingDefinition,
        stored: StoredSetting,
        action: str,
        change: list[Any],
        version: int,
    ) -> None:
        """ممیزی، رویداد و پاک شدن کش همین تراکنش. مقدار شخصی را بینندهٔ ممیزی نمی‌بیند، همان‌طور که در تاریخچه نمی‌بیند."""
        _READ_IN_TX.pop(uow, None)
        scope = stored.scope
        details: dict[str, Any] = {"key": stored.key, "level": scope.level.value}
        if definition.is_secret:
            change = [None if value is None else SECRET_MASK for value in change]
        if scope.level is not Level.USER:
            details["changes"] = {"value": change}
        uow.record_audit(
            AuditEntry(
                action=action,
                resource_type="core.setting",
                resource_id=stored.id,
                company_id=scope.company_id,
                branch_id=scope.branch_id,
                details=details,
            )
        )
        uow.record_event(
            SettingChanged(
                key=stored.key,
                level=cast("Any", scope.level.value),
                company_id=scope.company_id,
                branch_id=scope.branch_id,
                user_id=scope.user_id,
                version=version,
            ),
            aggregate_type="core.setting",
            aggregate_id=stored.id,
            company_id=scope.company_id,
        )

    async def _visible_scope(self, uow: UnitOfWork, company_id: UUID | None, branch_id: UUID | None) -> ScopeRef:
        if branch_id is not None and company_id is None:
            raise ProblemError(
                ErrorCode.VALIDATION_FAILED,
                errors=[FieldError(pointer="/query/company_id", code=ErrorCode.VALIDATION_INVALID)],
            )
        scope = ScopeRef(company_id=company_id, branch_id=branch_id)
        allowed = (await current_authorizer().scope_filter(uow, READ)).allows(scope)
        if company_id is not None and (
            not allowed or not await self._settings.scope_exists(uow, company_id, branch_id)
        ):
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        if not allowed:  # کاربری که به یک شرکت محدود است باید همان شرکت را نام ببرد
            raise ProblemError(ErrorCode.AUTH_FORBIDDEN)
        return scope

    @staticmethod
    async def _readable(
        uow: UnitOfWork, definitions: Iterable[SettingDefinition], scope: ScopeRef
    ) -> list[SettingDefinition]:
        """تعریفی که مجوز خواندن جدا دارد فقط برای دارندهٔ همان مجوز دیده می‌شود."""
        verdicts: dict[str, bool] = {}
        readable = []
        for definition in definitions:
            permission = definition.read_permission
            if permission is not None and permission not in verdicts:
                verdicts[permission] = await _holds(uow, permission, scope)
            if permission is None or verdicts[permission]:
                readable.append(definition)
        return readable


async def _holds(uow: UnitOfWork, permission: str, scope: ScopeRef) -> bool:
    try:
        await current_authorizer().require(uow, permission, scope)
    except ProblemError as exc:
        if exc.code is not ErrorCode.AUTH_FORBIDDEN:
            raise
        return False
    return True


def _refused(pointer: str, code: ErrorCode) -> ProblemError:
    """همان شکلی که تریگر پایگاه داده پس از نگاشت می‌دهد: `core.validation.failed` با کد دقیق روی فیلد."""
    return ProblemError(ErrorCode.VALIDATION_FAILED, errors=[FieldError(pointer=pointer, code=code)])


def _check_value(definition: SettingDefinition, value: Any) -> None:
    """خطای روشن پیش از نوشتن؛ تریگر پایگاه داده همین قاعده را دوباره می‌سنجد."""
    problems = value_problems(definition, value)
    if not problems and definition.value_type == "json" and len(canonical_json(value).encode()) > MAX_JSON_BYTES:
        problems = [""]
    if problems:
        code = ErrorCode.SETTING_INVALID_VALUE
        errors = [FieldError(pointer=f"/value{path}", code=code) for path in problems[:20]]
        raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=errors)
