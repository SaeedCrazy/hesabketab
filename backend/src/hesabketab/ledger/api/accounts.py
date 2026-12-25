"""کدینگ شرکت: قالب، حساب، جابه‌جایی و قاعدهٔ بُعد (۰۳ §۵-۳؛ INV-LED-14، INV-LED-16، INV-LED-46).

ماندهٔ هیچ حسابی با کار این سرویس عوض نمی‌شود: حساب سنددار نه نوع و نه جنسش عوض می‌شود و نه حذف می‌شود، و جابه‌جایی فقط
جای آن را در درخت عوض می‌کند. مجوز را فراخوان سنجیده است (`api/access.py`).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from typing import Annotated, Any, Final, Literal, Self
from uuid import UUID

from pydantic import Field, StrictBool
from sqlalchemy import RowMapping

from hesabketab.contracts.dto import Dto
from hesabketab.contracts.events.ledger import AccountChanged, ChartChanged
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError
from hesabketab.ledger.api.access import (
    audited,
    changed_values,
    forbid_assistant_actor,
    refused,
    same_version,
    today,
)
from hesabketab.ledger.domain.accounts import (
    NON_MONETARY_TAGS,
    AccountKind,
    AccountType,
    BranchRule,
    CurrencyPolicy,
    Level,
    Nature,
    PostingPolicy,
    Requirement,
    StatementRow,
    code_problem,
    natural_side,
    recoded,
    slot_conflicts,
    statement_rows_for,
    statement_tags,
)
from hesabketab.ledger.domain.fields import (
    AccountCode,
    AccountRole,
    CatalogCode,
    Currency,
    Identifier,
    ModuleName,
    Name,
    Note,
)
from hesabketab.ledger.domain.mapping import ROLE_OF_KEY
from hesabketab.ledger.infra.accounts import AccountRepository
from hesabketab.ledger.infra.company import (
    CompanyLock,
    base_currency_of,
    config_of,
    lock_company,
    minor_unit_of,
)
from hesabketab.ledger.infra.dimensions import DimensionRepository
from hesabketab.ledger.infra.mapping import MappingRepository
from hesabketab.ledger.infra.statements import StatementRepository

__all__ = [
    "AccountCreate",
    "AccountDimensionRulesIn",
    "AccountDimensionRulesOut",
    "AccountIn",
    "AccountMove",
    "AccountNode",
    "AccountOut",
    "AccountService",
    "AccountTreeOut",
    "AccountUpdate",
    "ChartCopyOut",
    "ChartResult",
    "CoaTemplateOut",
    "CopyChartIn",
    "ExtensionApply",
    "TemplateApply",
]

Tag = Annotated[str, Field(max_length=60, pattern=r"^[a-z][a-z0-9_.]{1,59}$")]
Modules = Annotated[list[ModuleName], Field(max_length=30)]
_PARTY: Final = "party"  # تفصیل پیش‌فرض حساب چک و ضمانت‌نامه؛ چک در جریان وصول را کاربر به حساب بانکی می‌برد
# پس از نخستین سند این‌ها معنای سندهای گذشته را عوض می‌کنند: کجا دیده می‌شوند و چه کسی اجازه داشت آن‌ها را بزند
_FROZEN: Final = ("kind", "account_type", "role", "posting_policy", "allowed_source_modules", "subledger_kind")
_REQUIRED: Final = frozenset(
    {
        "name", "kind", "account_type", "nature", "tags", "posting_policy", "allowed_source_modules", "currency_policy",
        "revalue_fx", "branch_rule", "is_active",
    }
)  # fmt: skip


# ---------------------------------------------------------------- ورودی و خروجی


class AccountIn(Dto):
    """حساب تازه. نوع از والد به ارث می‌رسد و فقط برای حساب سطح یک لازم است؛ ماهیت خالی یعنی ماهیت طبیعی همان نوع."""

    parent_id: UUID | None = Field(default=None, description="null makes a first level account.")
    code: AccountCode
    name: Name
    name_en: Name | None = None
    kind: AccountKind = "posting"
    account_type: AccountType | None = Field(default=None, description="Taken from the parent when omitted.")
    nature: Nature | None = Field(default=None, description="Natural side of the account type when omitted.")
    role: AccountRole | None = None
    tags: list[Tag] = Field(
        default_factory=list,
        max_length=20,
        description="A posting account needs the tag of its row in the balance sheet or the profit and loss statement "
        "(`bs.*`, `pl.*`). When it is left out and all accounts beside it with the same normal side share one, "
        "that one is used.",
    )
    posting_policy: PostingPolicy = "open"
    allowed_source_modules: list[ModuleName] = Field(default_factory=list, max_length=20)
    subledger_kind: Identifier | None = Field(
        default=None,
        description="Makes this a control account: only its subledger posts to it, and every line names the party, "
        "asset, ... it belongs to. That dimension rule is added on its own.",
    )
    currency_policy: CurrencyPolicy = "base_only"
    fixed_currency: Currency | None = None
    revalue_fx: StrictBool = False
    branch_rule: BranchRule = "optional"
    description: Note | None = None


class AccountCreate(AccountIn):
    """همان برای ماژول‌ها؛ `legacy_*` را فقط انتقال داده می‌نویسد."""

    company_id: UUID
    legacy_code: Annotated[str, Field(max_length=100)] | None = None
    legacy_path: Annotated[str, Field(max_length=500)] | None = None
    legacy_system: Identifier | None = None


class AccountUpdate(Dto):
    """فقط فیلدهایی که فرستاده شوند عوض می‌شوند. کد و والد با `move` عوض می‌شوند."""

    name: Name | None = None
    name_en: Name | None = None
    kind: AccountKind | None = None
    account_type: AccountType | None = None
    nature: Nature | None = None
    role: AccountRole | None = None
    tags: Annotated[list[Tag], Field(max_length=20)] | None = None
    posting_policy: PostingPolicy | None = None
    allowed_source_modules: Annotated[list[ModuleName], Field(max_length=20)] | None = None
    subledger_kind: Identifier | None = None
    currency_policy: CurrencyPolicy | None = None
    fixed_currency: Currency | None = None
    revalue_fx: StrictBool | None = None
    branch_rule: BranchRule | None = None
    is_active: StrictBool | None = None
    description: Note | None = None


class AccountMove(Dto):
    new_parent_id: UUID
    new_code: AccountCode | None = Field(
        default=None, description="null keeps the last part of the code and puts it below the code of the new parent."
    )


class AccountOut(Dto):
    id: UUID
    company_id: UUID
    parent_id: UUID | None
    level: int
    code: str
    name: str
    name_en: str | None
    kind: AccountKind
    account_type: AccountType
    nature: Nature
    role: str | None
    tags: list[str]
    posting_policy: PostingPolicy
    allowed_source_modules: list[str]
    subledger_kind: str | None
    currency_policy: CurrencyPolicy
    fixed_currency: str | None
    revalue_fx: bool
    branch_rule: BranchRule
    is_active: bool
    legacy_code: str | None
    legacy_path: str | None
    legacy_system: str | None
    description: str | None
    row_version: int

    @classmethod
    def from_row(cls, row: Mapping[Any, Any]) -> Self:
        return cls(**{name: row[name] for name in cls.model_fields})


class AccountNode(Dto):
    """یک گره درخت؛ بقیهٔ فیلدها با `GET /accounts/{id}` می‌آیند."""

    id: UUID
    parent_id: UUID | None
    level: int
    code: str
    name: str
    kind: AccountKind
    account_type: AccountType
    nature: Nature
    posting_policy: PostingPolicy
    is_active: bool
    row_version: int


class AccountTreeOut(Dto):
    """همهٔ حساب‌های یک شرکت، سطح به سطح و در هر سطح به ترتیب کد؛ پس هر والد پیش از فرزندانش است."""

    company_id: UUID
    accounts: list[AccountNode]


class AccountDimensionRulesIn(Dto):
    """قاعدهٔ هر نوع تفصیلی برای یک حساب؛ جای همهٔ قاعده‌های پیشین را می‌گیرد."""

    rules: dict[Identifier, Requirement] = Field(max_length=50)


class AccountDimensionRulesOut(Dto):
    account_id: UUID
    rules: dict[str, Requirement]
    locked: list[str] = Field(
        description="Required types that the subledger of this account is compared by. They stay required."
    )
    row_version: int = Field(description="Version of the account: changing its rules changes it.")


class CoaTemplateOut(Dto):
    code: str
    version: int
    name_fa: str
    industry_pack: str
    extends_code: str | None
    extends_version: int | None
    code_mode: Literal["hierarchical", "free"]
    source: str
    confidence: str = Field(description="low: a sample chart no official accountant has signed yet.")

    @classmethod
    def from_row(cls, row: Mapping[Any, Any]) -> Self:
        return cls(**{name: row[name] for name in cls.model_fields})


class TemplateApply(Dto):
    code: CatalogCode
    version: Annotated[int, Field(strict=True, ge=1, le=100_000)]
    modules: Modules | None = Field(
        default=None, description="Modules whose posting keys must all be mapped; null means every module."
    )
    replace_unused: StrictBool = Field(
        default=False, description="First remove the current chart. Only possible while nothing is posted to it."
    )


class ExtensionApply(Dto):
    code: CatalogCode
    version: Annotated[int, Field(strict=True, ge=1, le=100_000)]


class CopyChartIn(Dto):
    replace_unused: StrictBool = Field(
        default=False, description="First remove the current chart. Only possible while nothing is posted to it."
    )


class ChartResult(Dto):
    company_id: UUID
    accounts_added: int


class ChartCopyOut(ChartResult):
    rules_added: int
    rules_skipped: int = Field(description="Rules tied to a branch or a dimension value of the source company.")
    dimension_defaults_dropped: int = Field(
        description="Defaults of the copied rules that name a dimension value of the source company only."
    )


# ---------------------------------------------------------------- سرویس


class AccountService:
    def __init__(self) -> None:
        self._accounts = AccountRepository()
        self._dimensions = DimensionRepository()
        self._mapping = MappingRepository()
        self._statements = StatementRepository()

    # ------------------------------------------------------------ خواندن

    async def get(self, uow: UnitOfWork, account_id: UUID) -> AccountOut:
        return AccountOut.from_row(await self._row(uow, account_id))

    async def dimension_rules(self, uow: UnitOfWork, account_id: UUID) -> AccountDimensionRulesOut:
        account = await self._row(uow, account_id)
        rules = await self._accounts.dimension_rules(uow, account_id)
        locked = sorted(c for c in await self._control_types(uow, account) if rules.get(c) == "required")
        return AccountDimensionRulesOut(
            account_id=account_id, rules=rules, locked=locked, row_version=account["row_version"]
        )

    # ------------------------------------------------------------ ساخت و ویرایش

    async def create(self, uow: UnitOfWork, cmd: AccountCreate) -> AccountOut:
        company_id = cmd.company_id
        await self._begin(uow, company_id)
        parent = None
        if cmd.parent_id is not None:
            parent = await self._accounts.get(uow, cmd.parent_id)
            if parent is None or parent["company_id"] != company_id:
                raise refused("/parent_id", ErrorCode.REFERENCE_NOT_FOUND)
            if parent["kind"] != "group" or not parent["is_active"]:
                raise refused("/parent_id", ErrorCode.LEDGER_ACCOUNT_INVALID_TREE)
        account_type = cmd.account_type or (parent["account_type"] if parent else None)
        if account_type is None:
            raise refused("/account_type", ErrorCode.VALIDATION_MISSING)
        if parent is not None and account_type != parent["account_type"]:
            raise refused("/account_type", ErrorCode.LEDGER_ACCOUNT_INVALID_TREE)
        level = parent["level"] + 1 if parent else 1
        await self._check_code(uow, company_id, cmd.code, level, parent["code"] if parent else None, "/code")
        nature = cmd.nature or natural_side(account_type)
        tags = sorted(set(cmd.tags))
        if cmd.kind == "posting" and cmd.parent_id is not None and not statement_tags(tags):
            tags = sorted({*tags, *await self._tag_of_siblings(uow, cmd.parent_id, nature)})
        values = cmd.model_dump() | {
            "level": level,
            "account_type": account_type,
            "nature": nature,
            "tags": tags,
            "allowed_source_modules": sorted(set(cmd.allowed_source_modules)),
        }
        await self._check_shape(uow, values, values.keys())
        await self._check_level(uow, company_id, values)
        row = await self._accounts.insert(uow, values)
        await self._check_statements(uow, row)
        rules = await self._ensure_control_rule(uow, row, {}) or {}
        self._announce(uow, row, "created", ())
        extra: dict[str, Any] = {"dimension_rules": rules} if rules else {}
        audited(uow, "ledger.account.created", row["id"], company_id, code=row["code"], name=row["name"], **extra)
        return AccountOut.from_row(row)

    async def update(self, uow: UnitOfWork, account_id: UUID, cmd: AccountUpdate, row_version: int) -> AccountOut:
        company_id = (await self._row(uow, account_id))["company_id"]
        await self._begin(uow, company_id)
        before = await self._row(uow, account_id)
        same_version(before, row_version)
        values = cmd.model_dump(exclude_unset=True)
        if cleared := sorted(name for name in values.keys() & _REQUIRED if values[name] is None):
            raise refused(f"/{cleared[0]}", ErrorCode.VALIDATION_MISSING)
        for name in ("tags", "allowed_source_modules"):
            if name in values:
                values[name] = sorted(set(values[name]))
        changed = changed_values(before, values)
        if not changed:
            return AccountOut.from_row(before)
        after = {**before, **changed}
        await self._check_shape(uow, after, changed.keys())
        if changed.get("kind") == "posting":
            await self._check_level(uow, company_id, after)
        await self._check_history(uow, before, changed)
        await self._check_fx_balance(uow, before, changed)
        await self._check_mapping(uow, before, after)
        if changed.get("is_active") is False and await self._accounts.children(uow, account_id, active_only=True):
            raise ProblemError(ErrorCode.LEDGER_ACCOUNT_LOCKED)
        if changed.get("is_active") and before["parent_id"] is not None:
            parent = await self._row(uow, before["parent_id"])
            if not parent["is_active"]:
                raise refused("/is_active", ErrorCode.LEDGER_ACCOUNT_INVALID_TREE)
        extra: dict[str, Any] = {}
        rules = await self._accounts.dimension_rules(uow, account_id)
        if changed.get("kind") == "group" and rules:  # گروه سند نمی‌گیرد، پس قاعدهٔ بُعد هم ندارد
            await self._accounts.replace_dimension_rules(uow, account_id, {})
            extra["dropped_dimension_rules"] = rules
        placed = {"tags", "account_type", "kind", "role"} & changed.keys()
        was = await self._placed(uow, before) if placed else []
        row = await self._accounts.update(uow, account_id, changed, row_version)
        if placed:
            await self._check_statements(uow, row, was)
        if {"kind", "subledger_kind"} & changed.keys():
            ruled = await self._ensure_control_rule(uow, row, rules)
            if ruled is not None:
                extra["dimension_rules"] = ruled
        self._announce(uow, row, "updated", changed)
        changes = {name: (before[name], row[name]) for name in changed}
        audited(uow, "ledger.account.updated", account_id, company_id, changes=changes, **extra)
        return AccountOut.from_row(row)

    async def move(self, uow: UnitOfWork, account_id: UUID, new_parent_id: UUID, new_code: str | None) -> AccountOut:
        """حساب و زیرمجموعه‌اش زیر والد هم‌سطح والد قبلی می‌روند و کد همه با هم عوض می‌شود.

        سندها به شناسهٔ حساب بسته‌اند، پس ماندهٔ هیچ حسابی عوض نمی‌شود. ولی جمع حساب‌های بالادست عوض می‌شود؛ برای همین حسابی
        که در دورهٔ قطعی یا سال بسته سند دارد جابه‌جا نمی‌شود: دفتر قانونی آن دوره با کد قبلی چاپ و فرستاده شده است.
        """
        company_id = (await self._row(uow, account_id))["company_id"]
        await self._begin(uow, company_id)
        account = await self._row(uow, account_id)
        parent = await self._accounts.get(uow, new_parent_id)
        if parent is None or parent["company_id"] != company_id:
            raise refused("/new_parent_id", ErrorCode.REFERENCE_NOT_FOUND)
        subtree = await self._accounts.subtree(uow, account_id)
        fits = parent["kind"] == "group" and parent["is_active"] and parent["account_type"] == account["account_type"]
        if not fits or parent["level"] != account["level"] - 1 or new_parent_id in {node[0] for node in subtree}:
            raise refused("/new_parent_id", ErrorCode.LEDGER_ACCOUNT_INVALID_TREE)
        code = new_code or await self._code_below(uow, account, parent)
        if new_parent_id == account["parent_id"] and code == account["code"]:
            return AccountOut.from_row(account)
        await self._check_code(uow, company_id, code, account["level"], parent["code"], "/new_code")
        ids = [node[0] for node in subtree]
        await self._accounts.lock_years(uow, company_id)
        if await self._accounts.has_settled_postings(uow, ids):
            raise ProblemError(ErrorCode.LEDGER_ACCOUNT_LOCKED)
        await self._recode(uow, company_id, account, new_parent_id, code, subtree[1:])
        row = await self._row(uow, account_id)
        changes = {"parent_id": (account["parent_id"], new_parent_id), "code": (account["code"], code)}
        self._announce(uow, row, "moved", ("parent_id", "code"))
        audited(uow, "ledger.account.moved", account_id, company_id, changes=changes, accounts=len(ids))
        return AccountOut.from_row(row)

    async def delete(self, uow: UnitOfWork, account_id: UUID, row_version: int) -> None:
        """فقط حسابی که هرگز به کار نرفته است؛ بقیه غیرفعال می‌شوند."""
        company_id = (await self._row(uow, account_id))["company_id"]
        await self._begin(uow, company_id, CompanyLock.MAPPING)
        account = await self._row(uow, account_id)
        same_version(account, row_version)
        used = (
            await self._accounts.has_postings(uow, [account_id])
            or await self._accounts.children(uow, account_id) > 0
            or await self._accounts.has_rules(uow, account_id)
        )
        if used:
            raise ProblemError(ErrorCode.LEDGER_ACCOUNT_IN_USE)
        await self._accounts.replace_dimension_rules(uow, account_id, {})
        if not await self._accounts.delete(uow, account_id, row_version):
            raise ProblemError(ErrorCode.CONCURRENCY_STALE)
        self._announce(uow, account, "deleted", ())
        audited(uow, "ledger.account.deleted", account_id, company_id, code=account["code"], name=account["name"])

    async def set_dimension_rules(
        self, uow: UnitOfWork, account_id: UUID, rules: dict[str, Requirement], *, row_version: int | None = None
    ) -> None:
        """جای همهٔ قاعده‌های حساب را می‌گیرد. سندهای گذشته دست نمی‌خورند؛ قاعدهٔ تازه از سند بعدی سنجیده می‌شود."""
        company_id = (await self._row(uow, account_id))["company_id"]
        await self._begin(uow, company_id)
        account = await self._accounts.get(uow, account_id, lock=True)
        if account is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        if row_version is not None and account["row_version"] != row_version:
            raise ProblemError(ErrorCode.CONCURRENCY_STALE)
        if account["kind"] != "posting" and rules:
            raise ProblemError(ErrorCode.LEDGER_ACCOUNT_DIMENSION_RULE_INVALID)
        types = await self._dimensions.types_by_code(uow, rules.keys(), lock=True)
        errors = [
            FieldError(pointer=f"/rules/{code}", code=ErrorCode.REFERENCE_NOT_FOUND)
            for code in sorted(rules)
            if code not in types or not types[code]["is_active"]
        ]
        if not errors:
            slots = [(code, types[code]["slot"], requirement) for code, requirement in rules.items()]
            errors = [
                FieldError(pointer=f"/rules/{code}", code=ErrorCode.LEDGER_ACCOUNT_DIMENSION_RULE_INVALID)
                for code in sorted(slot_conflicts(slots))
            ]
        if errors:
            raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=errors)
        control = await self._control_types(uow, account)
        if control and not any(rules.get(code) == "required" for code in control):
            code = ErrorCode.LEDGER_ACCOUNT_CONTROL_DIMENSION_REQUIRED
            wrong = FieldError(pointer="/rules", code=code)
            raise ProblemError(code, params={"dimensions": sorted(control)}, errors=[wrong])
        before = await self._accounts.dimension_rules(uow, account_id)
        if before == rules:
            return
        await self._accounts.replace_dimension_rules(uow, account_id, {types[c]["id"]: r for c, r in rules.items()})
        # نسخهٔ حساب نسخهٔ قاعده‌هایش هم هست: دو نفر که هم‌زمان قاعده را عوض می‌کنند یکی ۴۱۲ می‌گیرد
        await self._accounts.update(uow, account_id, {"is_active": account["is_active"]}, account["row_version"])
        self._announce(uow, account, "updated", ("dimension_rules",))
        changes = {"dimension_rules": (before, rules)}
        audited(uow, "ledger.account.dimension_rules_set", account_id, company_id, changes=changes)

    # ------------------------------------------------------------ قالب و رونوشت

    async def apply_template(
        self,
        uow: UnitOfWork,
        company_id: UUID,
        code: str,
        version: int,
        *,
        keep_legacy: bool = False,
        modules: Iterable[str] | None = None,
        replace_unused: bool = False,
    ) -> int:
        """قالب کدینگ برای شرکتی که هنوز حساب ندارد؛ تعداد حساب‌های ساخته‌شده.

        `keep_legacy` برای انتقال از نرم‌افزار قبلی است: فقط سطح‌ها و پیکربندی ساخته می‌شود و کدها آزادند. درخت قبلی و
        نگاشتش را انتقال می‌سازد؛ تا نگاشت کامل نشود `readiness` همان کلیدها را می‌گوید و شرکت آماده نیست.
        """
        chosen = None if modules is None else sorted(set(modules))
        await self._begin(uow, company_id, CompanyLock.MAPPING)
        template = await self._accounts.template(uow, code, version)
        if template is None:
            raise self._not_applicable("template_not_found")
        if template["extends_code"] is not None:
            raise self._not_applicable("template_is_extension")
        await self._check_modules(uow, chosen)
        removed = await self._make_room(uow, company_id, replace_unused=replace_unused)
        if keep_legacy:
            await self._accounts.start_free_chart(uow, company_id, template, chosen)
            added = 0
        else:
            missing = [gap.posting_key for gap in await self._accounts.uncovered_keys(uow, code, version, chosen)]
            if missing:
                raise ProblemError(ErrorCode.LEDGER_COA_TEMPLATE_COVERAGE, params={"keys": missing})
            added = await self._accounts.apply_template(uow, company_id, code, version, chosen)
        audited(
            uow, "ledger.coa.template_applied", None, company_id,
            template=code, version=version, keep_legacy=keep_legacy, modules=chosen, accounts_added=added,
            accounts_removed=removed,
        )  # fmt: skip
        await self._announce_chart(uow, company_id, "template_applied")
        return added

    async def apply_extension(self, uow: UnitOfWork, company_id: UUID, code: str, version: int) -> int:
        """افزونهٔ صنفی روی همان قالب پایه. دوباره اعمال کردن همان نسخه بی‌اثر است و صفر برمی‌گرداند."""
        await self._begin(uow, company_id, CompanyLock.MAPPING)
        template = await self._accounts.template(uow, code, version)
        if template is None:
            raise self._not_applicable("template_not_found")
        if template["extends_code"] is None:
            raise self._not_applicable("template_is_base")
        config = await config_of(uow, company_id)
        base = (template["extends_code"], template["extends_version"])
        if config is None or (config["coa_template_code"], config["coa_template_version"]) != base:
            raise self._not_applicable("other_base_template")
        applied = {
            row["template_code"]: row["template_version"] for row in await self._accounts.extensions(uow, company_id)
        }
        if applied.get(code) == version:
            return 0
        if code in applied:
            raise self._not_applicable("other_version_applied")
        try:
            async with uow.savepoint():
                await self._accounts.apply_extension(uow, company_id, code, version)
        except ProblemError as exc:  # حساب هم‌کدی که کاربر عوض یا خاموش کرده، یا کلیدی که به حساب دیگری بسته است
            if exc.code is not ErrorCode.LEDGER_COA_TEMPLATE_NOT_APPLICABLE:
                raise
            accounts = await self._accounts.extension_conflicts(uow, company_id, code, version)
            params = {"reason": "conflicting_accounts", "accounts": accounts}
            raise ProblemError(ErrorCode.LEDGER_COA_TEMPLATE_NOT_APPLICABLE, params=params) from exc
        applied_now = next(r for r in await self._accounts.extensions(uow, company_id) if r["template_code"] == code)
        added: int = applied_now["accounts_added"]
        audited(
            uow, "ledger.coa.extension_applied", None, company_id,
            template=code, version=version, accounts_added=added, rules_added=applied_now["rules_added"],
        )  # fmt: skip
        await self._announce_chart(uow, company_id, "extension_applied")
        return added

    async def copy_chart(
        self, uow: UnitOfWork, from_company: UUID, to_company: UUID, *, replace_unused: bool = False
    ) -> ChartCopyOut:
        """سطح‌ها، حساب‌ها، قاعدهٔ بُعد، سرفصل صورت‌ها، افزونه‌های اعمال‌شده و نگاشت شرکت مبدأ.

        قاعده‌ای که شرط شعبه یا تفصیلی دارد مال مبدأ است و نمی‌آید. تفصیل پیش‌فرض قاعده فقط وقتی می‌آید که مال همهٔ شرکت‌ها
        باشد. تعداد هر دو در پاسخ و ممیزی گفته می‌شود تا کاربر بداند چه چیزی را باید خودش بسازد.
        """
        if from_company == to_company:
            raise self._not_applicable("same_company")
        forbid_assistant_actor(uow)
        for company_id in sorted((from_company, to_company)):  # ترتیب ثابت: دو رونوشت روبه‌رو بن‌بست نمی‌سازند
            await lock_company(uow, company_id, CompanyLock.CHART, CompanyLock.MAPPING)
        source = await config_of(uow, from_company)
        if source is None:
            raise self._not_applicable("source_has_no_chart")
        removed = await self._make_room(uow, to_company, replace_unused=replace_unused)
        await self._accounts.copy_setup(uow, source, to_company)
        added = await self._accounts.copy_accounts(uow, from_company, to_company)
        await self._accounts.copy_dimension_rules(uow, from_company, to_company)
        await self._accounts.copy_extensions(uow, from_company, to_company)
        await self._statements.copy_map(uow, from_company, to_company)
        rules, skipped, dropped = await self._copy_rules(uow, from_company, to_company)
        audited(
            uow, "ledger.coa.copied", None, to_company,
            from_company_id=from_company, accounts_added=added, accounts_removed=removed, rules_added=rules,
            rules_skipped=skipped, dimension_defaults_dropped=dropped,
        )  # fmt: skip
        await self._announce_chart(uow, to_company, "copied")
        return ChartCopyOut(
            company_id=to_company,
            accounts_added=added,
            rules_added=rules,
            rules_skipped=skipped,
            dimension_defaults_dropped=dropped,
        )

    # ------------------------------------------------------------ درون سرویس

    async def _begin(self, uow: UnitOfWork, company_id: UUID, *more: CompanyLock) -> None:
        forbid_assistant_actor(uow)
        await lock_company(uow, company_id, CompanyLock.CHART, *more)

    async def _row(self, uow: UnitOfWork, account_id: UUID) -> RowMapping:
        row = await self._accounts.get(uow, account_id)
        if row is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return row

    async def _check_code(
        self, uow: UnitOfWork, company_id: UUID, code: str, level: int, parent_code: str | None, pointer: str
    ) -> None:
        config = await config_of(uow, company_id)
        if config is None:
            return
        levels = [Level(r["level_no"], r["segment_length"]) for r in await self._accounts.levels(uow, company_id)]
        if code_problem(code, level, parent_code, config["code_mode"], levels):
            raise refused(pointer, ErrorCode.LEDGER_ACCOUNT_INVALID_TREE)

    async def _check_level(self, uow: UnitOfWork, company_id: UUID, account: Mapping[Any, Any]) -> None:
        """حساب ثبتی بالاتر از سطح معین نیست: دفتر روزنامه و کل قانونی از جمع حساب‌های معین ساخته می‌شود."""
        config = await config_of(uow, company_id)
        if account["kind"] != "posting" or config is None:
            return
        if account["level"] < max(config["legal_book_level"], config["eledger_moein_level"]):
            raise refused("/kind", ErrorCode.LEDGER_ACCOUNT_INVALID_TREE)

    async def _check_shape(self, uow: UnitOfWork, account: Mapping[Any, Any], changed: Collection[str]) -> None:
        """سازگاری فیلدها با هم؛ همان CHECKهای جدول، ولی با نشانی فیلد."""
        errors = []
        if (account["currency_policy"] == "fixed") != (account["fixed_currency"] is not None):
            code = ErrorCode.VALIDATION_MISSING if account["fixed_currency"] is None else ErrorCode.VALIDATION_INVALID
            errors.append(FieldError(pointer="/fixed_currency", code=code))
        elif account["fixed_currency"] is not None and await minor_unit_of(uow, account["fixed_currency"]) is None:
            errors.append(FieldError(pointer="/fixed_currency", code=ErrorCode.REFERENCE_NOT_FOUND))
        if account["revalue_fx"] and (
            account["currency_policy"] == "base_only"
            or account["account_type"] not in {"asset", "liability"}  # فقط اقلام پولی تسعیر می‌شوند
            or NON_MONETARY_TAGS.intersection(account["tags"])
        ):
            errors.append(FieldError(pointer="/revalue_fx", code=ErrorCode.VALIDATION_INVALID))
        if account["posting_policy"] == "subledger_only" and not account["allowed_source_modules"]:
            errors.append(FieldError(pointer="/allowed_source_modules", code=ErrorCode.VALIDATION_MISSING))
        elif account["subledger_kind"] is not None and {
            "subledger_kind", "posting_policy", "allowed_source_modules"
        } & set(changed):  # fmt: skip
            errors += await self._control_problems(uow, account)
        if errors:
            raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=errors)

    async def _control_problems(self, uow: UnitOfWork, account: Mapping[Any, Any]) -> list[FieldError]:
        """حساب کنترلی فقط از زیردفتر خودش پر می‌شود؛ وگرنه ماندهٔ آن با زیردفتر نمی‌خواند (INV-LED-34)."""
        source = await self._accounts.subledger(uow, account["subledger_kind"])
        if source is None:
            return [FieldError(pointer="/subledger_kind", code=ErrorCode.REFERENCE_NOT_FOUND)]
        if account["posting_policy"] != "subledger_only":
            return [FieldError(pointer="/posting_policy", code=ErrorCode.VALIDATION_INVALID)]
        if source["owner_module"] not in account["allowed_source_modules"]:
            return [FieldError(pointer="/allowed_source_modules", code=ErrorCode.VALIDATION_INVALID)]
        return []

    async def _control_types(
        self, uow: UnitOfWork, account: Mapping[Any, Any], *, lock: bool = False
    ) -> dict[str, RowMapping]:
        """نوع‌های تفصیلی که زیردفتر این حساب با یکی‌شان مقایسه می‌شود؛ خالی یعنی حساب کنترلی نیست یا در سطح حساب است.

        زیردفتر شخص و دارایی نوع خودش را دارد. چک و ضمانت‌نامه با جایگاه مقایسه می‌شود: چک در جریان وصول به حساب بانکی و
        بقیه به شخص بسته‌اند.
        """
        subledger: str | None = account["subledger_kind"]
        if subledger is None or account["kind"] != "posting":
            return {}
        if own := await self._dimensions.types_by_code(uow, [subledger], lock=lock):
            return own
        source = await self._accounts.subledger(uow, subledger)
        if source is None or source["dim_slot"] is None:
            return {}
        return await self._dimensions.types_of_slot(uow, source["dim_slot"], lock=lock)

    async def _ensure_control_rule(
        self, uow: UnitOfWork, account: Mapping[Any, Any], rules: Mapping[str, Requirement]
    ) -> dict[str, Requirement] | None:
        """تفصیل زیردفتر را روی حساب کنترلی اجباری می‌کند؛ None یعنی چیزی کم نبود."""
        control = await self._control_types(uow, account, lock=True)
        if not control or any(rules.get(code) == "required" for code in control):
            return None
        chosen = _PARTY if _PARTY in control else next(iter(sorted(control)))
        wanted: dict[str, Requirement] = {**rules, chosen: "required"}
        types = await self._dimensions.types_by_code(uow, wanted.keys(), lock=True)
        if slot_conflicts([(code, types[code]["slot"], requirement) for code, requirement in wanted.items()]):
            raise refused("/subledger_kind", ErrorCode.LEDGER_ACCOUNT_DIMENSION_RULE_INVALID)
        await self._accounts.replace_dimension_rules(
            uow, account["id"], {types[code]["id"]: requirement for code, requirement in wanted.items()}
        )
        return wanted

    # ------------------------------------------------------------ صورت‌های مالی

    async def _tag_of_siblings(self, uow: UnitOfWork, parent_id: UUID, nature: Nature) -> set[str]:
        """برچسب صورت مالی حساب‌های کنار این حساب، فقط اگر همه یکی دارند.

        ماهیت، حساب کاهنده را جدا می‌کند: کنار «فروش»، حساب بدهکار «برگشت از فروش» است و سرفصل دیگری دارد.
        """
        beside = await self._statements.tags_below(uow, parent_id, nature)
        found = {tuple(statement_tags(tags)) for tags in beside}
        return set(found.pop()) if len(found) == 1 else set()

    async def _placed(self, uow: UnitOfWork, account: Mapping[Any, Any]) -> list[StatementRow]:
        rows = await self._statements.rows(uow)
        return await self._statements.rows_of(uow, account["company_id"], account["id"], rows)

    async def _check_statements(
        self, uow: UnitOfWork, account: Mapping[Any, Any], was: Collection[StatementRow] = ()
    ) -> None:
        """هر حساب ثبتی درست در یک سرفصل صورت وضعیت مالی یا سود و زیان است، و حساب انتظامی در هیچ‌کدام.

        حساب بی‌سرفصل در هیچ جمعی نمی‌آید و حساب دوسرفصلی دو بار؛ هر دو صورت‌ها را نامتوازن می‌کنند. حساب آمده از نرم‌افزار
        قبلی تا نگاشت سرفصل‌ها می‌تواند بی‌سرفصل بماند (۰۸)؛ گزارش پوشش آن را پیش از نخستین صورت نشان می‌دهد.
        سرفصل حسابی که سند قطعی دارد عوض نمی‌شود: صورت همان دوره با سرفصل قبلی چاپ شده است.
        """
        if account["kind"] != "posting":
            return
        rows = await self._statements.rows(uow)
        allowed = statement_rows_for(account["account_type"], rows)
        now = await self._statements.rows_of(uow, account["company_id"], account["id"], rows)
        reason = None
        if not now:
            waiting = account["legacy_system"] is not None and not was
            reason = "missing" if account["account_type"] != "memo" and not waiting else None
        elif len(now) > 1:
            reason = "several"
        elif now[0] not in allowed:
            reason = "wrong_type"
        if reason is not None:
            code = ErrorCode.LEDGER_ACCOUNT_STATEMENT_ROW
            choices = [
                {"template": row.template, "row_code": row.code, "label": row.label, "tags": list(row.tags)}
                for row in allowed
            ]
            wrong = FieldError(pointer="/tags", code=code)
            raise ProblemError(code, params={"reason": reason, "rows": choices}, errors=[wrong])
        if was and list(was) != now:
            await self._accounts.lock_years(uow, account["company_id"])
            if await self._accounts.has_settled_postings(uow, [account["id"]]):
                raise ProblemError(ErrorCode.LEDGER_ACCOUNT_LOCKED)

    # ------------------------------------------------------------ آنچه پشت یک حساب است

    async def _check_history(self, uow: UnitOfWork, before: RowMapping, changed: Mapping[str, Any]) -> None:
        """تغییری که معنای سندهای گذشتهٔ حساب را عوض کند پذیرفته نمی‌شود."""
        account_id = before["id"]
        if any(name in changed for name in _FROZEN) and await self._accounts.has_postings(uow, [account_id]):
            raise ProblemError(ErrorCode.LEDGER_ACCOUNT_LOCKED)
        if {"kind", "account_type"} & changed.keys() and await self._accounts.children(uow, account_id):
            raise ProblemError(ErrorCode.LEDGER_ACCOUNT_LOCKED)
        if {"currency_policy", "fixed_currency"} & changed.keys():
            policy = changed.get("currency_policy", before["currency_policy"])
            if policy == "any":
                return
            fixed = changed.get("fixed_currency", before["fixed_currency"])
            allowed = {await base_currency_of(uow, before["company_id"]), fixed if policy == "fixed" else None}
            if await self._accounts.posted_currencies(uow, account_id) - allowed:
                raise ProblemError(ErrorCode.LEDGER_ACCOUNT_LOCKED)

    async def _check_fx_balance(self, uow: UnitOfWork, before: RowMapping, changed: Mapping[str, Any]) -> None:
        """حساب ارزی که مانده دارد خاموش یا از تسعیر بیرون نمی‌رود؛ وگرنه ماندهٔ آن با نرخ کهنه در ترازنامه می‌ماند."""
        leaves = changed.get("is_active") is False or changed.get("revalue_fx") is False
        if not before["revalue_fx"] or not leaves:
            return
        await self._accounts.lock_out_postings(uow, before["id"])
        base = await base_currency_of(uow, before["company_id"])
        if currencies := await self._accounts.fx_balances(uow, before["id"], base):
            raise ProblemError(ErrorCode.LEDGER_ACCOUNT_HAS_FX_BALANCE, params={"currencies": currencies})

    async def _check_mapping(self, uow: UnitOfWork, before: RowMapping, after: Mapping[Any, Any]) -> None:
        """تغییری که حساب را برای قاعده‌های نگاشتش بی‌کار یا نادرست کند؛ وگرنه نخستین فروش فردا رد می‌شد."""
        leaves = after["kind"] == "group" or not after["is_active"]
        retyped = after["account_type"] != before["account_type"]
        role_keys = {k for k, role in ROLE_OF_KEY.items() if role == before["role"] and role != after["role"]}
        if not (leaves or retyped or role_keys):
            return
        await lock_company(uow, before["company_id"], CompanyLock.MAPPING)
        keys: set[str] = set()
        if leaves:
            keys |= set(await self._accounts.mapped_keys(uow, [before["id"]], today()))
        if retyped:
            keys |= set(await self._accounts.keys_refusing_type(uow, before["id"], after["account_type"]))
        if role_keys:
            keys |= set(await self._accounts.active_keys(uow, before["id"], role_keys))
        if keys:
            raise ProblemError(ErrorCode.LEDGER_ACCOUNT_MAPPED, params={"keys": sorted(keys)})

    async def _code_below(self, uow: UnitOfWork, account: RowMapping, parent: RowMapping) -> str:
        """کد پیشنهادی زیر والد تازه: همان بخش آخر کد."""
        old_parent = await self._row(uow, account["parent_id"])
        code: str = account["code"]
        if not code.startswith(old_parent["code"]):  # کدگذاری آزاد: کد به والد بسته نیست
            return code
        return recoded(code, old_parent["code"], parent["code"])

    async def _recode(
        self,
        uow: UnitOfWork,
        company_id: UUID,
        account: RowMapping,
        parent_id: UUID,
        code: str,
        below: Iterable[tuple[UUID, int, str]],
    ) -> None:
        """والد و کد خود حساب و کد همهٔ زیرمجموعه‌اش.

        با کدگذاری سلسله‌مراتبی از بالا به پایین، چون تریگر کد هر فرزند را با والدش می‌سنجد. با کد آزاد اگر کدها بلندتر
        می‌شوند از بلندترین کد آغاز می‌شود: با رفتن «۱» به «۱۱»، زیرحسابی که پیش‌تر «۱۱» بوده باید زودتر «۱۱۱» شده باشد.
        """
        old_root: str = account["code"]
        if code == old_root:
            await self._accounts.move(uow, account["id"], parent_id, code)
            return
        config = await config_of(uow, company_id)
        free = config is None or config["code_mode"] == "free"
        steps: dict[int, dict[UUID, str]] = defaultdict(dict)
        for node_id, level, old in below:
            if old.startswith(old_root):
                steps[len(old) if free else level][node_id] = recoded(old, old_root, code)
            elif not free:
                raise ProblemError(ErrorCode.LEDGER_ACCOUNT_INVALID_TREE)
        longest_first = free and len(code) > len(old_root)
        if not longest_first:
            await self._accounts.move(uow, account["id"], parent_id, code)
        for step in sorted(steps, reverse=longest_first):
            await self._accounts.recode(uow, steps[step])
        if longest_first:
            await self._accounts.move(uow, account["id"], parent_id, code)

    async def _check_modules(self, uow: UnitOfWork, modules: Collection[str] | None) -> None:
        if modules and (unknown := sorted(set(modules) - await self._mapping.modules(uow))):
            index = list(modules).index(unknown[0])
            raise refused(f"/modules/{index}", ErrorCode.REFERENCE_NOT_FOUND)

    async def _make_room(self, uow: UnitOfWork, company_id: UUID, *, replace_unused: bool) -> int:
        """تعداد حساب‌های حذف‌شده. کدینگی که سند یا افزونهٔ صنفی دارد هرگز پاک نمی‌شود."""
        if not await self._accounts.has_any(uow, company_id):
            return 0
        if not replace_unused:
            raise self._not_applicable("chart_not_empty")
        if await self._accounts.extensions(uow, company_id):
            raise self._not_applicable("extension_applied")
        if await self._accounts.is_used(uow, company_id):
            raise self._not_applicable("chart_in_use")
        return await self._accounts.clear_chart(uow, company_id)

    async def _copy_rules(self, uow: UnitOfWork, source: UUID, target: UUID) -> tuple[int, int, int]:
        """(قاعده‌های آمده، نیامده، و تفصیل‌های پیش‌فرضی که فقط مال شرکت مبدأ بودند)."""
        active = await self._mapping.active_rules(uow, source)
        rules = [r for r in active if not any(k == "branch" or k.startswith("dim:") for k in r["conditions"])]
        named = {UUID(value) for rule in rules for value in rule["dimension_defaults"].values()}
        shared = {
            str(value_id)
            for value_id, value in (await self._mapping.default_values(uow, named)).items()
            if value["company_id"] is None
        }
        accounts = await self._mapping.accounts_by_code(uow, target, {rule["account_code"] for rule in rules})
        kept = ("posting_key", "priority", "conditions", "valid_from", "valid_to", "note")
        rows = [
            {
                "company_id": target,
                "account_id": accounts[rule["account_code"]],
                "dimension_defaults": {c: v for c, v in rule["dimension_defaults"].items() if v in shared},
            }
            | {name: rule[name] for name in kept}
            for rule in rules
        ]
        if rows:
            await self._mapping.insert(uow, rows)
        dropped = sum(value not in shared for rule in rules for value in rule["dimension_defaults"].values())
        return len(rows), len(active) - len(rules), dropped

    @staticmethod
    def _not_applicable(reason: str) -> ProblemError:
        return ProblemError(ErrorCode.LEDGER_COA_TEMPLATE_NOT_APPLICABLE, params={"reason": reason})

    @staticmethod
    def _announce(
        uow: UnitOfWork,
        account: Mapping[Any, Any],
        change: Literal["created", "updated", "moved", "deleted"],
        fields: Iterable[str],
    ) -> None:
        uow.record_event(
            AccountChanged(account_id=account["id"], changed_fields=sorted(fields), change=change),
            aggregate_type="ledger.account",
            aggregate_id=account["id"],
            company_id=account["company_id"],
        )

    @staticmethod
    async def _announce_chart(
        uow: UnitOfWork, company_id: UUID, change: Literal["template_applied", "extension_applied", "copied"]
    ) -> None:
        """یک رویداد برای همهٔ حساب‌ها و قاعده‌ها؛ صدها رویداد تک‌تک، همان کش را صدها بار خالی می‌کرد."""
        config = await config_of(uow, company_id)
        if config is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        uow.record_event(
            ChartChanged(company_id=company_id, change=change),
            aggregate_type="ledger.company_config",
            aggregate_id=config["id"],
            company_id=company_id,
        )
