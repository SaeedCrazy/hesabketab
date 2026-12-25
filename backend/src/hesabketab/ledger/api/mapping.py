"""نگاشت حساب: هر ماژول کلید می‌گوید و شرکت حساب آن را تعیین می‌کند (۰۳ §۵-۴؛ INV-LED-36، INV-LED-50).

کلید بی‌نگاشت هرگز به حساب پیش‌فرض بی‌صدا نمی‌رود: خطا می‌شود، و `readiness` همان را پیش از شروع کار نشان می‌دهد. مجوز را
فراخوان سنجیده است (`api/access.py`).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import date, timedelta
from typing import Annotated, Any, Final, Literal, Self
from uuid import UUID

from pydantic import Field, StrictBool, StrictInt, field_validator
from sqlalchemy import RowMapping

from hesabketab.contracts.dto import Dto, IsoDate
from hesabketab.contracts.events.ledger import MappingChanged
from hesabketab.core.api import SetupTask
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError
from hesabketab.kernel.installed import installed_modules
from hesabketab.ledger.api.access import (
    audited,
    changed_values,
    forbid_assistant_actor,
    refused,
    same_version,
    today,
)
from hesabketab.ledger.domain.accounts import AccountType
from hesabketab.ledger.domain.fields import CatalogCode, Identifier, Note
from hesabketab.ledger.domain.mapping import CONDITION_KEY, ROLE_OF_KEY, canonical_conditions
from hesabketab.ledger.infra.accounts import AccountRepository
from hesabketab.ledger.infra.company import CompanyLock, config_of, lock_company, minor_unit_of, write_config
from hesabketab.ledger.infra.dimensions import DimensionRepository
from hesabketab.ledger.infra.mapping import GapRow, MappingRepository, ResolvedAccount

__all__ = [
    "MappingCoverageOut",
    "MappingResolveIn",
    "MappingResolveOut",
    "MappingService",
    "MappingSetupTask",
    "MappingTasksOut",
    "MissingMapping",
    "PostingKeyOut",
    "PostingRuleIn",
    "PostingRuleOut",
    "PostingRulePatch",
    "ResolvedAccount",
    "TemplateCoverageOut",
]

FIRST_DAY: Final = date(1900, 1, 1)
LAST_DAY: Final = date(9999, 12, 31)
Problem = Literal["unmapped", "mapping_gap", "account_inactive", "account_not_postable", "account_type_mismatch"]
ConditionText = Annotated[str, Field(min_length=1, max_length=200)]
ConditionKey = Annotated[str, Field(max_length=65, pattern=rf"^({CONDITION_KEY.pattern})$")]
Conditions = Annotated[
    dict[ConditionKey, ConditionText | Annotated[list[ConditionText], Field(min_length=1, max_length=200)]],
    Field(
        max_length=20,
        description="The rule applies only when every attribute matches: `branch` and `dim:<type>` (the id of a branch "
        "or of a dimension value), `currency`, `attr:<name>`. A list means any of its values. Empty: the default rule "
        "of the key.",
    ),
]
Defaults = Annotated[
    dict[Identifier, UUID],
    Field(
        max_length=6, description="Dimension type code and value used when the document leaves that dimension empty."
    ),
]
Priority = Annotated[StrictInt, Field(ge=0, le=10_000, description="Lower wins. Then the rule with more conditions.")]


# ---------------------------------------------------------------- ورودی و خروجی


class PostingKeyOut(Dto):
    key: str
    owner_module: str
    expected_account_types: list[AccountType]
    is_required: bool
    name_fa: str

    @classmethod
    def from_row(cls, row: Mapping[Any, Any]) -> Self:
        return cls(**{name: row[name] for name in cls.model_fields})


class PostingRuleIn(Dto):
    posting_key: CatalogCode
    account_id: UUID
    priority: Priority = 100
    conditions: Conditions = Field(default_factory=dict)
    dimension_defaults: Defaults = Field(default_factory=dict)
    valid_from: IsoDate = FIRST_DAY
    valid_to: IsoDate = LAST_DAY
    note: Note | None = None

    @field_validator("conditions")
    @classmethod
    def _one_shape(cls, value: dict[str, str | list[str]]) -> dict[str, str | list[str]]:
        return canonical_conditions(value)


class PostingRulePatch(Dto):
    """کلید قاعده عوض نمی‌شود. سندهای گذشته حساب خود را دارند و با تغییر قاعده جابه‌جا نمی‌شوند."""

    account_id: UUID | None = None
    priority: Priority | None = None
    conditions: Conditions | None = None
    dimension_defaults: Defaults | None = None
    valid_from: IsoDate | None = None
    valid_to: IsoDate | None = None
    is_active: StrictBool | None = None
    note: Note | None = None
    successor_account_id: UUID | None = Field(
        default=None,
        description="With `valid_to`: this account takes over the next day; key, conditions and priority stay.",
    )

    @field_validator("conditions")
    @classmethod
    def _one_shape(cls, value: dict[str, str | list[str]] | None) -> dict[str, str | list[str]] | None:
        return None if value is None else canonical_conditions(value)


class PostingRuleOut(Dto):
    id: UUID
    company_id: UUID
    posting_key: str
    account_id: UUID
    account_code: str
    account_name: str
    priority: int
    conditions: dict[str, str | list[str]]
    dimension_defaults: dict[str, UUID]
    valid_from: IsoDate
    valid_to: IsoDate
    is_active: bool
    note: str | None
    row_version: int

    @classmethod
    def from_row(cls, row: Mapping[Any, Any]) -> Self:
        return cls(**{name: row[name] for name in cls.model_fields})


class MappingResolveIn(Dto):
    posting_key: CatalogCode
    on: IsoDate | None = Field(default=None, description="Business date in Iran; today when omitted.")
    attributes: dict[ConditionKey, ConditionText] = Field(default_factory=dict, max_length=50)


class MappingResolveOut(Dto):
    rule_id: UUID
    account_id: UUID
    account_code: str
    account_name: str
    dimension_defaults: dict[str, UUID]


class MissingMapping(Dto):
    """یک کلید بی حساب پیش‌فرض درست."""

    posting_key: str
    owner_module: str
    problem: Problem
    detail: str = Field(description="The first day without a mapping, or the code of the account that cannot be used.")


class MappingCoverageOut(Dto):
    company_id: UUID
    missing: list[MissingMapping]


class MappingSetupTask(SetupTask):
    """کاری که مدیر باید پیش از این عملیات انجام دهد."""

    posting_key: str
    owner_module: str
    problem: Problem
    detail: str
    suggested_account_id: UUID | None = Field(description="Account the chart template uses for this key, if usable.")
    suggested_account_code: str | None
    suggested_account_name: str | None


class MappingTasksOut(Dto):
    company_id: UUID
    on: IsoDate
    tasks: list[MappingSetupTask]


class TemplateCoverageOut(Dto):
    """کلیدهایی که قالب برایشان حساب پیش‌فرض ندارد؛ خالی یعنی قالب برای این ماژول‌ها کامل است."""

    code: str
    version: int
    missing_keys: list[str]


# ---------------------------------------------------------------- سرویس


class MappingService:
    def __init__(self) -> None:
        self._mapping = MappingRepository()
        self._accounts = AccountRepository()
        self._dimensions = DimensionRepository()

    # ------------------------------------------------------------ حل نگاشت و آمادگی

    async def resolve(
        self, uow: UnitOfWork, company_id: UUID, key: str, on: date, attributes: Mapping[str, str]
    ) -> ResolvedAccount:
        """حساب کلید در آن تاریخ. اولویت کمتر برنده است، سپس شرط بیشتر؛ دو قاعدهٔ هم‌رتبه خطاست، نه انتخاب تصادفی."""
        try:
            async with uow.savepoint():  # فراخوان می‌تواند خطای این سطر را گزارش کند و سطر بعد را بسنجد
                found = await self._mapping.resolve(uow, company_id, key, on, attributes)
        except ProblemError as exc:
            if exc.code is ErrorCode.LEDGER_MAPPING_MISSING:
                raise ProblemError(exc.code, params={"key": key, "date": on}) from exc
            if exc.code is ErrorCode.LEDGER_MAPPING_AMBIGUOUS:
                raise ProblemError(exc.code, params={"key": key}) from exc
            raise
        if not found.dimension_defaults:
            return found
        # مقداری که پس از نوشتن قاعده ادغام شده، با مقدار برنده‌اش در سند می‌نشیند
        chosen = {code: UUID(value) for code, value in found.dimension_defaults.items()}
        values = await self._mapping.default_values(uow, set(chosen.values()))
        defaults = {code: values[value]["effective_id"] for code, value in chosen.items()}
        return ResolvedAccount(found.rule_id, found.account_id, defaults)

    async def explain(self, uow: UnitOfWork, company_id: UUID, cmd: MappingResolveIn) -> MappingResolveOut:
        """همان `resolve` برای صفحهٔ نگاشت، با نام حساب."""
        found = await self.resolve(uow, company_id, cmd.posting_key, cmd.on or today(), cmd.attributes)
        account = await self._accounts.get(uow, found.account_id)
        if account is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return MappingResolveOut(
            rule_id=found.rule_id,
            account_id=found.account_id,
            account_code=account["code"],
            account_name=account["name"],
            dimension_defaults=found.dimension_defaults,
        )

    async def coverage(
        self, uow: UnitOfWork, company_id: UUID, keys: Iterable[str] | None = None
    ) -> list[MissingMapping]:
        """کلیدهای بی‌نگاشت: `keys`، یا همهٔ کلیدهای ماژول‌های فعال شرکت."""
        gaps = await self._gaps_of(uow, company_id, keys=await self._known_keys(uow, keys))
        return [MissingMapping(**self._fields(gap)) for gap in gaps]

    async def template_coverage(
        self, uow: UnitOfWork, code: str, version: int, modules: Iterable[str] | None
    ) -> list[str]:
        chosen = await self._known_modules(uow, modules)
        return [gap.posting_key for gap in await self._accounts.uncovered_keys(uow, code, version, chosen)]

    async def check_template(
        self, uow: UnitOfWork, code: str, version: int, modules: Iterable[str] | None
    ) -> TemplateCoverageOut:
        if await self._accounts.template(uow, code, version) is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        missing = await self.template_coverage(uow, code, version, modules)
        return TemplateCoverageOut(code=code, version=version, missing_keys=missing)

    async def readiness(
        self,
        uow: UnitOfWork,
        company_id: UUID,
        *,
        keys: Iterable[str] | None = None,
        modules: Iterable[str] | None = None,
        on: date | None = None,
    ) -> list[MappingSetupTask]:
        """کارهای نگاشت که پیش از یک عملیات یا روشن کردن یک ماژول مانده‌اند؛ خالی یعنی آماده است.

        `on` خالی یعنی از آغاز قدیمی‌ترین سال باز (`reference_date`)؛ عملیاتی که تاریخ خودش را دارد همان را می‌دهد.
        """
        gaps = await self._gaps_of(
            uow,
            company_id,
            keys=await self._known_keys(uow, keys),
            modules=await self._known_modules(uow, modules),
            on=on,
        )
        return await self._tasks(uow, company_id, gaps)

    async def reference_date(self, uow: UnitOfWork, company_id: UUID) -> date:
        """نگاشت از این روز به بعد سنجیده می‌شود: امروز تهران، یا آغاز قدیمی‌ترین سالی که هنوز سند می‌گیرد."""
        return await self._mapping.reference_date(uow, company_id, today())

    async def _tasks(self, uow: UnitOfWork, company_id: UUID, gaps: Sequence[GapRow]) -> list[MappingSetupTask]:
        if not gaps:
            return []
        config = await config_of(uow, company_id)
        suggested: dict[str, tuple[UUID, str, str]] = {}
        if config is not None and config["coa_template_code"] is not None:
            template = (config["coa_template_code"], config["coa_template_version"])
            suggested = await self._mapping.suggested_accounts(uow, company_id, template, {g.posting_key for g in gaps})
        tasks = []
        for gap in gaps:
            account_id, code, name = suggested.get(gap.posting_key, (None, None, None))
            task = MappingSetupTask(
                code=f"ledger.mapping.{gap.posting_key}",
                title_key="ledger.setup.mappingKey",
                link=f"/settings/accounting/mapping?key={gap.posting_key}",
                suggested_account_id=account_id,
                suggested_account_code=code,
                suggested_account_name=name,
                **self._fields(gap),
            )
            tasks.append(task)
        return tasks

    async def enable_module(self, uow: UnitOfWork, company_id: UUID, module: str) -> None:
        """کلیدهای این ماژول از این پس لازم‌اند. تا همه نگاشت درست نداشته باشند ماژول روشن نمی‌شود."""
        forbid_assistant_actor(uow)
        await lock_company(uow, company_id, CompanyLock.MAPPING)
        if module not in await self._mapping.modules(uow):
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        config = await config_of(uow, company_id)
        gaps = await self._gaps_of(uow, company_id, modules={module})
        if config is None or gaps:
            raise await self._incomplete(uow, company_id, gaps)
        before: list[str] | None = config["mapped_modules"]
        if before is None or module in before:  # خالی یعنی همهٔ ماژول‌ها از پیش در دامنه‌اند
            return
        await write_config(uow, company_id, {"mapped_modules": sorted({*before, module})})
        audited(uow, "ledger.mapping.module_enabled", config["id"], company_id, module=module)

    # ------------------------------------------------------------ قاعده

    async def get_rule(self, uow: UnitOfWork, rule_id: UUID) -> PostingRuleOut:
        return PostingRuleOut.from_row(await self._rule(uow, rule_id))

    async def create_rule(self, uow: UnitOfWork, company_id: UUID, cmd: PostingRuleIn) -> PostingRuleOut:
        await self._begin(uow, company_id)
        key = await self._mapping.key(uow, cmd.posting_key)
        if key is None:
            raise refused("/posting_key", ErrorCode.REFERENCE_NOT_FOUND)
        if cmd.valid_to < cmd.valid_from:
            raise refused("/valid_to", ErrorCode.VALIDATION_RANGE)
        await self._check_target(uow, company_id, key, cmd.account_id, "/account_id")
        await self._check_references(uow, company_id, cmd.conditions, cmd.dimension_defaults)
        values = {"company_id": company_id} | self._values(cmd.model_dump())
        rule_id = (await self._mapping.insert(uow, [values]))[0]
        self._announce(uow, rule_id, company_id, cmd.posting_key)
        audited(uow, "ledger.posting_rule.created", rule_id, company_id, key=cmd.posting_key, account_id=cmd.account_id)
        return await self.get_rule(uow, rule_id)

    async def update_rule(
        self, uow: UnitOfWork, rule_id: UUID, cmd: PostingRulePatch, row_version: int
    ) -> PostingRuleOut:
        company_id = (await self._rule(uow, rule_id))["company_id"]
        await self._begin(uow, company_id)
        before = await self._rule(uow, rule_id)
        same_version(before, row_version)
        values = self._values(cmd.model_dump(exclude_unset=True))
        successor = values.pop("successor_account_id", None)
        if cleared := sorted(name for name, value in values.items() if value is None and name != "note"):
            raise refused(f"/{cleared[0]}", ErrorCode.VALIDATION_MISSING)
        changed = changed_values(before, values)
        after = {**before, **changed}
        key = await self._mapping.key(uow, before["posting_key"])
        if key is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        if after["valid_to"] < after["valid_from"]:
            raise refused("/valid_to", ErrorCode.VALIDATION_RANGE)
        if after["is_active"] and {"account_id", "is_active"} & changed.keys():
            await self._check_target(uow, company_id, key, after["account_id"], "/account_id")
        # قاعده‌ای که روشن می‌شود یا جانشین می‌گیرد هم: در این میان مقدار شرط یا پیش‌فرضش می‌تواند ادغام یا خاموش شده باشد
        renewed = changed.get("is_active") or successor is not None
        await self._check_references(
            uow, company_id,
            after["conditions"] if renewed or "conditions" in changed else {},
            after["dimension_defaults"] if renewed or "dimension_defaults" in changed else {},
        )  # fmt: skip
        row_changes = {name: (before[name], after[name]) for name in changed}
        if changed:
            await self._mapping.update(uow, rule_id, changed, row_version)
        if successor is not None:
            await self._succeed(uow, before, after, key, successor)
        if not changed:
            return PostingRuleOut.from_row(before)
        await self._still_mapped(uow, company_id, key)
        self._announce(uow, rule_id, company_id, before["posting_key"])
        audited(uow, "ledger.posting_rule.updated", rule_id, company_id, key=before["posting_key"], changes=row_changes)
        return await self.get_rule(uow, rule_id)

    async def delete_rule(self, uow: UnitOfWork, rule_id: UUID, row_version: int) -> None:
        company_id = (await self._rule(uow, rule_id))["company_id"]
        await self._begin(uow, company_id)
        rule = await self._rule(uow, rule_id)
        same_version(rule, row_version)
        if not await self._mapping.delete(uow, rule_id, row_version):
            raise ProblemError(ErrorCode.CONCURRENCY_STALE)
        if (key := await self._mapping.key(uow, rule["posting_key"])) is not None:
            await self._still_mapped(uow, company_id, key)
        self._announce(uow, rule_id, company_id, rule["posting_key"])
        kept = ("posting_key", "account_code", "priority", "conditions", "valid_from", "valid_to", "is_active")
        audited(uow, "ledger.posting_rule.deleted", rule_id, company_id, rule={name: rule[name] for name in kept})

    # ------------------------------------------------------------ درون سرویس

    async def _begin(self, uow: UnitOfWork, company_id: UUID) -> None:
        forbid_assistant_actor(uow)
        await lock_company(uow, company_id, CompanyLock.MAPPING)

    async def _rule(self, uow: UnitOfWork, rule_id: UUID) -> RowMapping:
        row = await self._mapping.rule(uow, rule_id)
        if row is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return row

    async def _succeed(
        self, uow: UnitOfWork, before: RowMapping, after: Mapping[Any, Any], key: RowMapping, account_id: UUID
    ) -> None:
        """قاعدهٔ جانشین از فردای پایان این قاعده، تا همان روزی که این قاعده پیش‌تر داشت."""
        if after["valid_to"] >= before["valid_to"]:
            raise refused("/valid_to", ErrorCode.VALIDATION_RANGE)
        await self._check_target(uow, before["company_id"], key, account_id, "/successor_account_id")
        kept = ("company_id", "posting_key", "priority", "conditions", "dimension_defaults", "note")
        values = self._values({name: after[name] for name in kept}) | {
            "account_id": account_id,
            "valid_from": after["valid_to"] + timedelta(days=1),
            "valid_to": before["valid_to"],
        }
        rule_id = (await self._mapping.insert(uow, [values]))[0]
        audited(
            uow, "ledger.posting_rule.created", rule_id, before["company_id"],
            key=before["posting_key"], account_id=account_id, successor_of=before["id"],
        )  # fmt: skip

    async def _check_target(
        self, uow: UnitOfWork, company_id: UUID, key: RowMapping, account_id: UUID, pointer: str
    ) -> None:
        account = await self._accounts.get(uow, account_id)
        if account is None or account["company_id"] != company_id:
            raise refused(pointer, ErrorCode.REFERENCE_NOT_FOUND)
        if account["kind"] != "posting" or not account["is_active"]:
            raise refused(pointer, ErrorCode.LEDGER_ACCOUNT_NOT_POSTABLE)
        expected = key["expected_account_types"]
        if expected and account["account_type"] not in expected:
            raise ProblemError(ErrorCode.LEDGER_MAPPING_ACCOUNT_TYPE_MISMATCH, params={"key": key["key"]})
        role = ROLE_OF_KEY.get(key["key"])
        if role is not None and account["role"] != role:
            raise ProblemError(
                ErrorCode.LEDGER_MAPPING_ACCOUNT_ROLE_REQUIRED,
                params={"key": key["key"], "role": role},
                errors=[FieldError(pointer=pointer, code=ErrorCode.LEDGER_MAPPING_ACCOUNT_ROLE_REQUIRED)],
            )

    async def _check_references(
        self, uow: UnitOfWork, company_id: UUID, conditions: Conditions, defaults: Mapping[str, Any]
    ) -> None:
        """هر مقدار شرط و پیش‌فرض هست و تا پایان این تراکنش همان می‌ماند.

        خاموش کردن و ادغام مقدار هم پشت همین قفل می‌رود و سپس قاعده‌ها را می‌خواند؛ پس هر کدام دیرتر برسد دیگری را می‌بیند.
        قفل همهٔ نوع‌ها یک‌جا گرفته می‌شود تا قاعدهٔ دو شرکت با دو ترتیب بن‌بست نسازد.
        """
        named = {key.removeprefix("dim:") for key in conditions if key.startswith("dim:")}
        types = await self._dimensions.types_by_code(uow, named | defaults.keys())
        await self._dimensions.lock_tree(uow, *(row["id"] for row in types.values()))
        errors = [
            *await self._condition_errors(uow, company_id, conditions, types),
            *await self._default_errors(uow, company_id, defaults),
        ]
        if errors:
            raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=errors)

    async def _condition_errors(
        self, uow: UnitOfWork, company_id: UUID, conditions: Conditions, types: Mapping[str, RowMapping]
    ) -> list[FieldError]:
        """شعبه، تفصیل و ارز هر شرط هست؛ وگرنه قاعده هرگز به کار نمی‌آمد و سند بی‌صدا به حساب پیش‌فرض می‌رفت."""
        errors = []
        for name, value in sorted(conditions.items()):
            wanted = {value} if isinstance(value, str) else set(value)
            if name == "currency":
                known = {code for code in wanted if await minor_unit_of(uow, code) is not None}
            elif name == "branch":
                known = {str(i) for i in await self._mapping.branches(uow, company_id, ids_of(wanted))}
            elif name.startswith("dim:"):
                kind = types.get(name.removeprefix("dim:"))
                found = (
                    set()
                    if kind is None
                    else await self._dimensions.existing(uow, kind["id"], ids_of(wanted), company_id)
                )
                known = {str(i) for i in found}
            else:  # `attr:*` را ماژول صاحب کلید معنا می‌کند
                continue
            if wanted - known:
                errors.append(FieldError(pointer=f"/conditions/{name}", code=ErrorCode.REFERENCE_NOT_FOUND))
        return errors

    async def _default_errors(self, uow: UnitOfWork, company_id: UUID, defaults: Mapping[str, Any]) -> list[FieldError]:
        """هر پیش‌فرض مقداری فعال و هم‌شرکت است."""
        values = await self._mapping.default_values(uow, {UUID(str(v)) for v in defaults.values()})
        errors = []
        for code, value_id in sorted(defaults.items()):
            value = values.get(UUID(str(value_id)))
            if value is None or value["code"] != code or value["company_id"] not in {None, company_id}:
                errors.append(FieldError(pointer=f"/dimension_defaults/{code}", code=ErrorCode.REFERENCE_NOT_FOUND))
            elif not value["is_active"] or value["is_group"]:
                errors.append(
                    FieldError(pointer=f"/dimension_defaults/{code}", code=ErrorCode.LEDGER_DIMENSION_INVALID)
                )
        return errors

    async def _known_keys(self, uow: UnitOfWork, keys: Iterable[str] | None) -> set[str] | None:
        """کلید اشتباه‌نوشته «آماده است» برنمی‌گرداند."""
        chosen = None if keys is None else set(keys)
        if chosen and await self._mapping.unknown_keys(uow, chosen):
            raise refused("/query/keys", ErrorCode.REFERENCE_NOT_FOUND)
        return chosen

    async def _known_modules(self, uow: UnitOfWork, modules: Iterable[str] | None) -> set[str] | None:
        """ماژولی که نصب است ولی کلیدی ندارد همیشه آماده است؛ نام ناشناخته خطاست."""
        chosen = None if modules is None else set(modules)
        unknown = chosen - await self._mapping.modules(uow) if chosen else set()
        if unknown and unknown - set(installed_modules().names):
            raise refused("/query/modules", ErrorCode.REFERENCE_NOT_FOUND)
        return chosen

    async def _gaps_of(
        self,
        uow: UnitOfWork,
        company_id: UUID,
        *,
        keys: set[str] | None = None,
        modules: set[str] | None = None,
        on: date | None = None,
    ) -> list[GapRow]:
        day = on or await self.reference_date(uow, company_id)
        return await self._mapping.gaps(uow, company_id, day, keys=keys, modules=modules)

    async def _still_mapped(self, uow: UnitOfWork, company_id: UUID, key: RowMapping) -> None:
        """کلید لازم یا کلید ماژول روشن همیشه حساب پیش‌فرض دارد. تریگر پایگاه داده همین را هنگام COMMIT هم می‌سنجد."""
        config = await config_of(uow, company_id)
        if config is None:
            return
        modules = config["mapped_modules"]
        if not (key["is_required"] or modules is None or key["owner_module"] in modules):
            return
        if gaps := await self._gaps_of(uow, company_id, keys={key["key"]}):
            raise await self._incomplete(uow, company_id, gaps)

    @staticmethod
    def _values(values: dict[str, Any]) -> dict[str, Any]:
        """مقدار ستون: شناسهٔ مقدار بُعد در jsonb متن است."""
        if values.get("dimension_defaults") is not None:
            values["dimension_defaults"] = {code: str(v) for code, v in values["dimension_defaults"].items()}
        return values

    @staticmethod
    def _fields(gap: GapRow) -> dict[str, Any]:
        return {name: getattr(gap, name) for name in GapRow.__slots__}

    async def _incomplete(self, uow: UnitOfWork, company_id: UUID, gaps: Sequence[GapRow]) -> ProblemError:
        """خطا همان فهرست کارهای `readiness` را می‌برد: صفحه بی پرسش دوم می‌گوید چه مانده و کدام حساب پیشنهاد می‌شود."""
        tasks = [task.model_dump(mode="json") for task in await self._tasks(uow, company_id, gaps)]
        keys = sorted({gap.posting_key for gap in gaps})
        return ProblemError(ErrorCode.LEDGER_MAPPING_SETUP_REQUIRED, params={"keys": keys, "tasks": tasks})

    @staticmethod
    def _announce(uow: UnitOfWork, rule_id: UUID, company_id: UUID, key: str) -> None:
        uow.record_event(
            MappingChanged(company_id=company_id, posting_key=key),
            aggregate_type="ledger.posting_rule",
            aggregate_id=rule_id,
            company_id=company_id,
        )


def ids_of(texts: Iterable[str]) -> set[UUID]:
    """شناسه‌های درست یک شرط، به شکلی که سند می‌فرستد؛ `{…}` یا حرف بزرگ هرگز با آن برابر نمی‌شد."""
    found = set()
    for text in texts:
        try:
            value = UUID(text)
        except ValueError:
            continue
        if str(value) == text:
            found.add(value)
    return found
