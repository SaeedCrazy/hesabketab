"""نوع نرخ، نرخ ارز و تبدیل (۰۳ §۵-۸؛ INV-LED-37).

نرخی که نیست یا از سقف کهنگی گذشته خطاست؛ هیچ نرخی حدس زده نمی‌شود و نرخ روز بعد هم به کار امروز نمی‌آید. نرخ‌ها مال همهٔ
شرکت‌های کسب‌وکارند. مجوز را فراخوان سنجیده است.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date
from decimal import Decimal
from itertools import batched
from typing import Annotated, Any, Final, Literal, Self
from uuid import UUID

from pydantic import Field, StrictBool, StrictInt
from sqlalchemy import RowMapping

from hesabketab.contracts.dto import Dto, IsoDate
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError
from hesabketab.kernel.money import Rate, RoundingMode
from hesabketab.ledger.api.access import audited, changed_values, refused, same_version
from hesabketab.ledger.domain.calendar import EARLIEST, LATEST
from hesabketab.ledger.domain.fields import Currency, Identifier, Name
from hesabketab.ledger.domain.rates import Converted, RatePoint, convert_at
from hesabketab.ledger.infra.calendar import CalendarRepository
from hesabketab.ledger.infra.company import base_currency_of, config_of, minor_unit_of
from hesabketab.ledger.infra.rates import RateRepository

__all__ = [
    "Converted",
    "ExchangeRateIn",
    "ExchangeRateOut",
    "FxRateService",
    "RateImportIn",
    "RateImportOut",
    "RateTypeIn",
    "RateTypeOut",
    "RateTypePatch",
]

MAX_IMPORT: Final = 1_000
_AUDIT_BATCH: Final = 200  # جزئیات یک ردیف ممیزی سقف ۶۴ کیلوبایت دارد
_ONE: Final = Decimal(1)
Staleness = Annotated[
    StrictInt, Field(ge=0, le=366, description="A rate older than this many days counts as missing. 0: same day only.")
]


class RateTypeIn(Dto):
    code: Identifier
    name: Name
    is_default: StrictBool = Field(default=False, description="Replaces the current default type of the business.")
    max_staleness_days: Staleness = 7


class RateTypePatch(Dto):
    name: Name | None = None
    is_default: StrictBool | None = Field(default=None, description="Only true: choose another type to replace it.")
    max_staleness_days: Staleness | None = None
    is_active: StrictBool | None = None


class RateTypeOut(Dto):
    id: UUID
    code: str
    name: str
    is_default: bool
    max_staleness_days: int
    is_active: bool
    row_version: int

    @classmethod
    def from_row(cls, row: Mapping[Any, Any]) -> Self:
        return cls(**{name: row[name] for name in cls.model_fields})


class ExchangeRateIn(Dto):
    rate_type: Identifier
    currency: Currency
    base_currency: Currency = "IRR"
    rate_date: IsoDate
    rate: Rate = Field(
        gt=0,
        description="How many units of the base currency one unit of this currency is.",
        json_schema_extra={"pattern": r"^[0-9]{1,16}(\.[0-9]{1,12})?$"},  # بی منفی؛ صفر را هم gt رد می‌کند
    )


class ExchangeRateOut(Dto):
    id: UUID
    rate_type_id: UUID
    currency: str
    base_currency: str
    rate_date: IsoDate
    rate: Rate
    source: Literal["manual", "import", "feed"]
    entered_by: UUID | None
    row_version: int

    @classmethod
    def from_row(cls, row: Mapping[Any, Any]) -> Self:
        return cls(**{name: row[name] for name in cls.model_fields})


class RateImportIn(Dto):
    rates: list[ExchangeRateIn] = Field(min_length=1, max_length=MAX_IMPORT)


class RateImportOut(Dto):
    added: int
    replaced: int


class FxRateService:
    def __init__(self) -> None:
        self._rates = RateRepository()
        self._calendar = CalendarRepository()

    # ------------------------------------------------------------ نوع نرخ

    async def create_type(self, uow: UnitOfWork, cmd: RateTypeIn) -> RateTypeOut:
        await self._rates.lock_types(uow)
        if cmd.is_default:
            await self._rates.drop_default(uow)
        row = await self._rates.insert_type(uow, cmd.model_dump())
        audited(uow, "ledger.rate_type.created", row["id"], None, **cmd.model_dump())
        return RateTypeOut.from_row(row)

    async def update_type(self, uow: UnitOfWork, type_id: UUID, cmd: RateTypePatch, row_version: int) -> RateTypeOut:
        await self._rates.lock_types(uow)
        before = await self._rates.type(uow, type_id)
        if before is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        same_version(before, row_version)
        values = cmd.model_dump(exclude_unset=True)
        if cleared := sorted(name for name, value in values.items() if value is None):
            raise refused(f"/{cleared[0]}", ErrorCode.VALIDATION_MISSING)
        changed = changed_values(before, values)
        if not changed:
            return RateTypeOut.from_row(before)
        after = {**before, **changed}
        if changed.get("is_default") is False or (after["is_default"] and not after["is_active"]):
            # کسب‌وکار بی نوع پیش‌فرض، تبدیل بی نوع صریح را بی‌خبر از کار می‌انداخت
            raise refused("/is_default" if "is_default" in changed else "/is_active", ErrorCode.VALIDATION_INVALID)
        if changed.get("is_default"):
            await self._rates.drop_default(uow)
        row = await self._rates.update_type(uow, type_id, changed, row_version)
        audited(uow, "ledger.rate_type.updated", type_id, None, changes={n: (before[n], row[n]) for n in changed})
        return RateTypeOut.from_row(row)

    # ------------------------------------------------------------ نرخ

    async def set_rate(
        self,
        uow: UnitOfWork,
        rate_type: str,
        currency: str,
        on: date,
        rate: Decimal,
        *,
        base_currency: str = "IRR",
    ) -> None:
        """نرخ یک روز. نرخ همان روز اگر بود عوض می‌شود و مقدار پیشین در ممیزی می‌ماند؛ سندهای ثبت‌شده نرخ خود را دارند."""
        row = ExchangeRateIn(
            rate_type=rate_type, currency=currency, base_currency=base_currency, rate_date=on, rate=rate
        )
        await self.record(uow, row)

    async def record(self, uow: UnitOfWork, cmd: ExchangeRateIn) -> ExchangeRateOut:
        rows = await self._checked(uow, [cmd], lambda _index, field: f"/{field}")
        await self._save(uow, rows, "manual")
        return ExchangeRateOut.from_row(await self._rates.rate(uow, self._key(rows[0])))

    async def import_rates(self, uow: UnitOfWork, cmd: RateImportIn) -> RateImportOut:
        """همه یا هیچ: یک سطر نادرست هیچ نرخی را عوض نمی‌کند و نشانی همهٔ سطرهای نادرست برمی‌گردد."""
        rows = await self._checked(uow, cmd.rates, lambda index, field: f"/rates/{index}/{field}")
        replaced = await self._save(uow, rows, "import")
        return RateImportOut(added=len(rows) - replaced, replaced=replaced)

    async def convert(
        self,
        uow: UnitOfWork,
        company_id: UUID,
        amount: Decimal,
        currency: str,
        on: date,
        rate_type: str | None = None,
    ) -> Converted:
        """مبلغ به ارز پایهٔ سال مالی همان تاریخ، با آخرین نرخ همان روز یا پیش از آن.

        نوع نرخ: آنچه خواسته‌اند، سپس پیش‌فرض شرکت، سپس پیش‌فرض کسب‌وکار. نبودن نوع، نبودن نرخ و نرخ کهنه هر سه
        `ledger.fx.rate_missing` است.
        """
        year = await self._calendar.year_of_date(uow, company_id, on)
        base = year["base_currency"] if year is not None else await base_currency_of(uow, company_id)
        if base is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        minor_unit = await minor_unit_of(uow, base)
        if minor_unit is None:
            raise ProblemError(ErrorCode.LEDGER_FX_RATE_MISSING, params={"currency": base, "last_rate_date": None})
        config = await config_of(uow, company_id)
        mode: RoundingMode = config["fx_rounding_mode"] if config is not None else "half_up"
        if currency == base:
            return convert_at(amount, RatePoint(_ONE, on), minor_unit, mode)
        kind = await self._type_for(uow, rate_type, config)
        point = None if kind is None else await self._rates.latest(uow, kind["id"], currency, base, on)
        if kind is None or point is None or not point.is_fresh(on, kind["max_staleness_days"]):
            last = None if point is None else point.rate_date
            raise ProblemError(ErrorCode.LEDGER_FX_RATE_MISSING, params={"currency": currency, "last_rate_date": last})
        return convert_at(amount, point, minor_unit, mode)

    async def type_for(self, uow: UnitOfWork, company_id: UUID, code: str | None = None) -> RowMapping | None:
        """نوع نرخ این شرکت: آنچه خواسته‌اند، سپس پیش‌فرض شرکت، سپس پیش‌فرض کسب‌وکار؛ None یعنی نوع فعالی نیست."""
        return await self._type_for(uow, code, await config_of(uow, company_id))

    # ------------------------------------------------------------ درون سرویس

    async def _type_for(self, uow: UnitOfWork, code: str | None, config: RowMapping | None) -> RowMapping | None:
        if code is not None:
            kind = await self._rates.type_by_code(uow, code)
        elif config is not None and config["default_rate_type_id"] is not None:
            kind = await self._rates.type(uow, config["default_rate_type_id"])
        else:
            kind = await self._rates.default_type(uow)
        return kind if kind is not None and kind["is_active"] else None

    async def _checked(
        self, uow: UnitOfWork, cmds: Sequence[ExchangeRateIn], pointer: Callable[[int, str], str]
    ) -> list[dict[str, Any]]:
        types: dict[str, RowMapping | None] = {}
        known: dict[str, bool] = {}
        errors: list[FieldError] = []
        rows: list[dict[str, Any]] = []
        seen: set[tuple[Any, ...]] = set()
        for index, cmd in enumerate(cmds):
            if cmd.rate_type not in types:
                types[cmd.rate_type] = await self._rates.type_by_code(uow, cmd.rate_type)
            for currency in (cmd.currency, cmd.base_currency):
                if currency not in known:
                    known[currency] = await minor_unit_of(uow, currency) is not None
            kind = types[cmd.rate_type]
            before = len(errors)
            if kind is None or not kind["is_active"]:
                errors.append(FieldError(pointer=pointer(index, "rate_type"), code=ErrorCode.REFERENCE_NOT_FOUND))
            errors.extend(
                FieldError(pointer=pointer(index, field), code=ErrorCode.REFERENCE_NOT_FOUND)
                for field in ("currency", "base_currency")
                if not known[getattr(cmd, field)]
            )
            if cmd.currency == cmd.base_currency:
                errors.append(FieldError(pointer=pointer(index, "currency"), code=ErrorCode.VALIDATION_INVALID))
            if not EARLIEST <= cmd.rate_date <= LATEST:
                errors.append(FieldError(pointer=pointer(index, "rate_date"), code=ErrorCode.VALIDATION_RANGE))
            if len(errors) > before or kind is None:
                continue
            row = cmd.model_dump(exclude={"rate_type"}) | {"rate_type_id": kind["id"]}
            if self._key(row) in seen:  # دو نرخ برای یک روز: کدام درست است؟
                errors.append(FieldError(pointer=pointer(index, "rate_date"), code=ErrorCode.CONFLICT_DUPLICATE))
            seen.add(self._key(row))
            rows.append(row)
        if errors:
            raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=errors[:100])
        return rows

    async def _save(self, uow: UnitOfWork, rows: Sequence[dict[str, Any]], source: str) -> int:
        """تعداد نرخ‌هایی که جای نرخ دیگری را گرفتند."""
        await self._rates.lock_rates(uow)
        old = await self._rates.existing(uow, [self._key(row) for row in rows])
        await self._rates.upsert(uow, [row | {"source": source} for row in rows])
        written = [
            {
                "rate_type_id": row["rate_type_id"],
                "currency": row["currency"],
                "base_currency": row["base_currency"],
                "rate_date": row["rate_date"],
                "rate": [old.get(self._key(row)), row["rate"]],
            }
            for row in rows
        ]
        for chunk in batched(written, _AUDIT_BATCH, strict=False):
            audited(uow, "ledger.exchange_rate.set", None, None, source=source, rates=list(chunk))
        return len(old)

    @staticmethod
    def _key(row: Mapping[str, Any]) -> tuple[UUID, str, str, date]:
        return row["rate_type_id"], row["currency"], row["base_currency"], row["rate_date"]
