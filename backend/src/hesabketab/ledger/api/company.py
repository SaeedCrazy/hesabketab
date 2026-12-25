"""پیکربندی دفتر کل هر شرکت و سطح‌های کدینگ (۰۳ §۵-۳). مجوز را فراخوان سنجیده است (`api/access.py`)."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import Annotated, Any, Final, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, StrictBool, StrictInt
from sqlalchemy import RowMapping

from hesabketab.contracts.dto import Dto
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.db.versioned import update_versioned
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError
from hesabketab.kernel.money import RoundingMode
from hesabketab.ledger.api.access import audited, changed_values, forbid_assistant_actor, refused, same_version
from hesabketab.ledger.domain.accounts import CodeMode, Level
from hesabketab.ledger.domain.fields import LevelNo, Name
from hesabketab.ledger.infra.accounts import AccountRepository
from hesabketab.ledger.infra.company import CompanyLock, config_of, lock_company
from hesabketab.ledger.infra.rates import RateRepository
from hesabketab.ledger.infra.tables_master import COMPANY_CONFIG

__all__ = [
    "AppliedExtension",
    "CoaLevel",
    "CoaLevelsIn",
    "CoaLevelsOut",
    "CompanyConfigOut",
    "CompanyConfigPatch",
    "CompanyConfigService",
]

DetailSource = Annotated[str, Field(max_length=10, pattern=r"^(none|level:[1-9]|dim_slot:[1-6])$")]
_LEVEL_FIELDS: Final = ("legal_book_level", "eledger_kol_level", "eledger_moein_level")
_DETAIL: Final = "eledger_detail_source"


def _detail_level(source: str) -> int | None:
    """سطحی که ستون تفصیل دفتر الکترونیکی از آن می‌آید؛ None یعنی از سطح حساب نیست."""
    kind, _, number = source.partition(":")
    return int(number) if kind == "level" else None


class AppliedExtension(Dto):
    template_code: str
    template_version: int
    accounts_added: int
    rules_added: int
    applied_at: AwareDatetime


class CompanyConfigOut(Dto):
    company_id: UUID
    code_mode: CodeMode
    legal_book_level: int
    eledger_kol_level: int
    eledger_moein_level: int
    eledger_detail_source: str
    default_rate_type_id: UUID | None
    fx_rounding_mode: RoundingMode
    require_review_before_finalize: bool
    coa_template_code: str | None
    coa_template_version: int | None
    mapped_modules: list[str] | None = Field(description="Modules whose mapping must be complete; null means all.")
    extensions: list[AppliedExtension]
    row_version: int


class CompanyConfigPatch(Dto):
    legal_book_level: LevelNo | None = None
    eledger_kol_level: LevelNo | None = None
    eledger_moein_level: LevelNo | None = None
    eledger_detail_source: DetailSource | None = None
    default_rate_type_id: UUID | None = Field(default=None, description="null: the default rate type of the business.")
    fx_rounding_mode: Literal["half_up", "half_even", "truncate"] | None = None
    require_review_before_finalize: StrictBool | None = None


class CoaLevel(Dto):
    level_no: LevelNo
    name_fa: Name
    segment_length: Annotated[StrictInt, Field(ge=1, le=12)] | None = Field(
        default=None, description="Digits this level adds to the code; null leaves the length free from here down."
    )


class CoaLevelsIn(Dto):
    code_mode: CodeMode
    levels: list[CoaLevel] = Field(min_length=1, max_length=9)


class CoaLevelsOut(Dto):
    company_id: UUID
    code_mode: CodeMode
    levels: list[CoaLevel]
    row_version: int

    @classmethod
    def from_rows(cls, config: Mapping[Any, Any], levels: Sequence[Mapping[Any, Any]]) -> Self:
        rows = [CoaLevel(**{name: row[name] for name in CoaLevel.model_fields}) for row in levels]
        return cls(
            company_id=config["company_id"],
            code_mode=config["code_mode"],
            levels=rows,
            row_version=config["row_version"],
        )


class CompanyConfigService:
    def __init__(self) -> None:
        self._chart = AccountRepository()
        self._rates = RateRepository()

    async def get(self, uow: UnitOfWork, company_id: UUID) -> CompanyConfigOut:
        return await self._out(uow, await self._row(uow, company_id))

    async def update(
        self, uow: UnitOfWork, company_id: UUID, cmd: CompanyConfigPatch, row_version: int
    ) -> CompanyConfigOut:
        forbid_assistant_actor(uow)
        await lock_company(uow, company_id, CompanyLock.CHART)
        before = await self._row(uow, company_id)
        same_version(before, row_version)
        values = cmd.model_dump(exclude_unset=True)
        required = CompanyConfigPatch.model_fields.keys() - {"default_rate_type_id"}
        if cleared := sorted(name for name in values.keys() & required if values[name] is None):
            raise refused(f"/{cleared[0]}", ErrorCode.VALIDATION_MISSING)
        changed = changed_values(before, values)
        if not changed:
            return await self._out(uow, before)
        await self._check(uow, company_id, {**before, **changed}, changed)
        await self._check_books(uow, company_id, changed.keys())
        after = await self._write(uow, before, changed, row_version)
        changes = {name: (before[name], after[name]) for name in changed}
        audited(uow, "ledger.company_config.updated", before["id"], company_id, changes=changes)
        return await self._out(uow, after)

    async def levels(self, uow: UnitOfWork, company_id: UUID) -> CoaLevelsOut:
        config = await self._row(uow, company_id)
        return CoaLevelsOut.from_rows(config, await self._chart.levels(uow, company_id))

    async def set_levels(self, uow: UnitOfWork, company_id: UUID, cmd: CoaLevelsIn, row_version: int) -> CoaLevelsOut:
        """نام سطح همیشه عوض می‌شود؛ تعداد، طول و روش کدگذاری فقط تا جایی که کد همهٔ حساب‌های موجود درست بماند."""
        forbid_assistant_actor(uow)
        await lock_company(uow, company_id, CompanyLock.CHART)
        config = await self._row(uow, company_id)
        same_version(config, row_version)
        for index, level in enumerate(cmd.levels):
            if level.level_no != index + 1:
                raise refused(f"/levels/{index}/level_no", ErrorCode.VALIDATION_INVALID)
        shape = [Level(level.level_no, level.segment_length) for level in cmd.levels]
        deepest = max(*(config[name] for name in _LEVEL_FIELDS), _detail_level(config["eledger_detail_source"]) or 0)
        if deepest > len(shape):  # دفتر قانونی یا دفتر الکترونیکی از سطحی می‌خواند که دیگر نیست
            raise refused("/levels", ErrorCode.VALIDATION_TOO_SHORT)
        if misplaced := await self._chart.misplaced(uow, company_id, cmd.code_mode, shape):
            codes = [code for code, _ in misplaced]
            raise ProblemError(ErrorCode.LEDGER_COA_LEVELS_IN_USE, params={"codes": codes})
        old = [dict(row) for row in await self._chart.levels(uow, company_id)]
        # ردیف پیکربندی نسخهٔ سطح‌ها را هم نگه می‌دارد، پس همیشه نوشته می‌شود
        await self._write(uow, config, {"code_mode": cmd.code_mode}, row_version)
        await self._chart.replace_levels(uow, company_id, [level.model_dump() for level in cmd.levels])
        before = [CoaLevel(**{n: row[n] for n in CoaLevel.model_fields}).model_dump() for row in old]
        changes = {
            "code_mode": (config["code_mode"], cmd.code_mode),
            "levels": (before, [level.model_dump() for level in cmd.levels]),
        }
        audited(uow, "ledger.coa_levels.updated", config["id"], company_id, changes=changes)
        return await self.levels(uow, company_id)

    async def _check(
        self, uow: UnitOfWork, company_id: UUID, wanted: Mapping[Any, Any], changed: Mapping[str, Any]
    ) -> None:
        errors: list[FieldError] = []
        known = {row["level_no"] for row in await self._chart.levels(uow, company_id)}
        errors.extend(
            FieldError(pointer=f"/{name}", code=ErrorCode.REFERENCE_NOT_FOUND)
            for name in _LEVEL_FIELDS
            if name in changed and wanted[name] not in known
        )
        if wanted["eledger_moein_level"] <= wanted["eledger_kol_level"]:
            errors.append(FieldError(pointer="/eledger_moein_level", code=ErrorCode.VALIDATION_RANGE))
        detail = _detail_level(wanted["eledger_detail_source"])
        if "eledger_detail_source" in changed and detail is not None and detail not in known:
            errors.append(FieldError(pointer="/eledger_detail_source", code=ErrorCode.REFERENCE_NOT_FOUND))
        shallowest = await self._chart.first_posting_level(uow, company_id)
        errors.extend(  # حساب ثبتیِ بالاتر از این سطح، سندش را به هیچ معین یا کلی در دفتر نمی‌رساند
            FieldError(pointer=f"/{name}", code=ErrorCode.VALIDATION_RANGE)
            for name in ("legal_book_level", "eledger_moein_level")
            if name in changed and shallowest is not None and wanted[name] > shallowest
        )
        if changed.get("default_rate_type_id") is not None:
            rate_type = await self._rates.type(uow, changed["default_rate_type_id"])
            if rate_type is None or not rate_type["is_active"]:
                errors.append(FieldError(pointer="/default_rate_type_id", code=ErrorCode.REFERENCE_NOT_FOUND))
        if errors:
            raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=errors)

    async def _check_books(self, uow: UnitOfWork, company_id: UUID, changed: Collection[str]) -> None:
        """دفتر قطعی و دفتر الکترونیکی با همین سطح‌ها بسته شده‌اند؛ عوض کردنشان دفتر چاپ‌شده و زنجیرهٔ آن را به هم می‌زند."""
        if not {*_LEVEL_FIELDS, _DETAIL} & set(changed):
            return
        await self._chart.lock_years(uow, company_id)  # قطعی کردنِ در جریان اول تمام می‌شود
        if set(_LEVEL_FIELDS) & set(changed):
            fixed = await self._chart.books_in_use(uow, company_id)
        else:
            fixed = await self._chart.has_eledger_export(uow, company_id)
        if fixed:
            raise ProblemError(ErrorCode.LEDGER_COMPANY_BOOK_LEVELS_LOCKED)

    async def _row(self, uow: UnitOfWork, company_id: UUID) -> RowMapping:
        row = await config_of(uow, company_id)
        if row is None:  # شرکت هنوز کدینگ ندارد
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return row

    @staticmethod
    async def _write(uow: UnitOfWork, before: RowMapping, values: Mapping[str, Any], row_version: int) -> RowMapping:
        return await update_versioned(uow, COMPANY_CONFIG, id=before["id"], expected_version=row_version, values=values)

    async def _out(self, uow: UnitOfWork, row: RowMapping) -> CompanyConfigOut:
        applied = await self._chart.extensions(uow, row["company_id"])
        extensions = [AppliedExtension(**{n: e[n] for n in AppliedExtension.model_fields}) for e in applied]
        fields = {name: row[name] for name in CompanyConfigOut.model_fields if name != "extensions"}
        return CompanyConfigOut(**fields, extensions=extensions)
