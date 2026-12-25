"""دسترسی به دادهٔ کدینگ: قالب‌ها، سطح‌ها، حساب‌ها و قاعدهٔ بُعد هر حساب."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    Integer,
    RowMapping,
    Select,
    Text,
    Uuid,
    all_,
    and_,
    delete,
    exists,
    func,
    insert,
    literal,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import insert as upsert

from hesabketab.kernel.db.fn import DbFn, call_many, call_one
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.db.versioned import update_versioned
from hesabketab.ledger.domain.accounts import MAX_LEVEL, CodeMode, Level, Requirement
from hesabketab.ledger.infra.tables_master import (
    ACCOUNT,
    ACCOUNT_DIMENSION_RULE,
    BALANCE_BUCKET,
    COA_EXTENSION_APPLIED,
    COA_LEVEL,
    COA_TEMPLATE,
    COMPANY_CONFIG,
    DIMENSION_TYPE,
    ELEDGER_EXPORT,
    FISCAL_YEAR,
    JOURNAL_LINE,
    POSTING_KEY,
    POSTING_RULE,
    SUBLEDGER_SOURCE,
)

__all__ = ["AccountRepository", "ChartNode", "CoveredKey"]

APPLY_COA_TEMPLATE = DbFn(
    "ledger.apply_coa_template",
    {"p_company_id": Uuid(), "p_code": Text(), "p_version": Integer(), "p_modules": ARRAY(Text)},
    returns=int,
)
APPLY_COA_EXTENSION = DbFn(
    "ledger.apply_coa_extension",
    {"p_company_id": Uuid(), "p_code": Text(), "p_version": Integer()},
    returns=int,
)

# همان چهار سنجهٔ HK_LEDGER_TEMPLATE_CONFLICT در `ledger.apply_coa_extension`، برای همهٔ حساب‌ها یک‌جا
_EXTENSION_CONFLICTS = text("""
    SELECT a.code
      FROM ledger.account a
      LEFT JOIN ledger.account p ON p.tenant_id = a.tenant_id AND p.id = a.parent_id
     WHERE a.company_id = :company
       AND (EXISTS (
              SELECT 1 FROM ledger.coa_template_account t
               WHERE t.template_code = :code AND t.template_version = :version
                 AND (t.parent_code = a.code AND NOT a.is_active
                      OR t.code = a.code AND (NOT a.is_active OR p.code IS DISTINCT FROM t.parent_code
                         OR (t.kind, t.account_type, t.level) IS DISTINCT FROM (a.kind, a.account_type, a.level))))
            OR EXISTS (
              SELECT 1 FROM ledger.coa_template_posting_rule t
                LEFT JOIN ledger.posting_rule own
                  ON own.company_id = a.company_id AND own.posting_key = t.posting_key AND own.is_active
                 AND own.priority = t.priority AND own.conditions = t.conditions
               WHERE t.template_code = :code AND t.template_version = :version
                 AND (t.account_code = a.code AND NOT a.is_active
                      OR own.account_id = a.id AND a.code <> t.account_code)))
     ORDER BY a.code
     LIMIT 20
""")


@dataclass(frozen=True, slots=True)
class CoveredKey:
    """کلیدی که قالب برایش حساب پیش‌فرض ندارد."""

    posting_key: str
    owner_module: str
    is_required: bool


POSTING_KEY_COVERAGE = DbFn(
    "ledger.posting_key_coverage",
    {"p_code": Text(), "p_version": Integer(), "p_modules": ARRAY(Text)},
    returns=CoveredKey,
    many=True,
)

_A = ACCOUNT.c
_R = ACCOUNT_DIMENSION_RULE.c
_T = DIMENSION_TYPE.c
# ستون‌هایی که رونوشت کدینگ به شرکت دیگر می‌برد؛ کد و مسیر نرم‌افزار قبلی مال همان شرکت مبدأ است
_COPIED = (
    "level", "code", "name", "name_en", "kind", "account_type", "nature", "role", "tags", "posting_policy",
    "allowed_source_modules", "subledger_kind", "currency_policy", "fixed_currency", "revalue_fx", "branch_rule",
    "is_active", "description",
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class ChartNode:
    """یک گره درخت حساب به اندازه‌ای که صفحهٔ کدینگ لازم دارد؛ ۵۰۰۰ تای آن در یک پاسخ جا می‌شود."""

    id: UUID
    parent_id: UUID | None
    level: int
    code: str
    name: str
    kind: str
    account_type: str
    nature: str
    posting_policy: str
    is_active: bool
    row_version: int


_NODE = tuple(_A[name] for name in ChartNode.__slots__)


class AccountRepository:
    # ------------------------------------------------------------ قالب

    def templates(self) -> Select[Any]:
        return select(COA_TEMPLATE).where(COA_TEMPLATE.c.status == "published")

    async def extensions_of(
        self, uow: UnitOfWork, base: tuple[str, int], packs: Collection[str]
    ) -> list[tuple[str, int]]:
        """افزونه‌های این صنف‌ها برای این قالب پایه: (کد، نسخه)."""
        own = COA_TEMPLATE.c
        stmt = (
            self.templates()
            .where(own.extends_code == base[0], own.extends_version == base[1], own.industry_pack.in_(packs))
            .order_by(own.code, own.version)
        )
        return [(row["code"], row["version"]) for row in (await uow.session.execute(stmt)).mappings()]

    async def template(self, uow: UnitOfWork, code: str, version: int) -> RowMapping | None:
        columns = COA_TEMPLATE.c
        stmt = select(COA_TEMPLATE).where(columns.code == code, columns.version == version)
        return (await uow.session.execute(stmt.where(columns.status == "published"))).mappings().one_or_none()

    async def apply_template(
        self, uow: UnitOfWork, company_id: UUID, code: str, version: int, modules: Collection[str] | None
    ) -> int:
        chosen = None if modules is None else sorted(set(modules))
        return await call_one(
            uow, APPLY_COA_TEMPLATE, p_company_id=company_id, p_code=code, p_version=version, p_modules=chosen
        )

    async def apply_extension(self, uow: UnitOfWork, company_id: UUID, code: str, version: int) -> int:
        return await call_one(uow, APPLY_COA_EXTENSION, p_company_id=company_id, p_code=code, p_version=version)

    async def extension_conflicts(self, uow: UnitOfWork, company_id: UUID, code: str, version: int) -> list[str]:
        """کد حساب‌هایی از شرکت که نمی‌گذارند این افزونه اعمال شود؛ چند نمونه بس است."""
        values = {"company": company_id, "code": code, "version": version}
        return list((await uow.session.execute(_EXTENSION_CONFLICTS, values)).scalars())

    async def uncovered_keys(
        self, uow: UnitOfWork, code: str, version: int, modules: Collection[str] | None
    ) -> list[CoveredKey]:
        chosen = None if modules is None else sorted(set(modules))
        return await call_many(uow, POSTING_KEY_COVERAGE, p_code=code, p_version=version, p_modules=chosen)

    async def extensions(self, uow: UnitOfWork, company_id: UUID) -> list[RowMapping]:
        columns = COA_EXTENSION_APPLIED.c
        stmt = select(COA_EXTENSION_APPLIED).where(columns.company_id == company_id).order_by(columns.template_code)
        return list((await uow.session.execute(stmt)).mappings())

    # ------------------------------------------------------------ سطح

    async def levels(self, uow: UnitOfWork, company_id: UUID) -> list[RowMapping]:
        stmt = select(COA_LEVEL).where(COA_LEVEL.c.company_id == company_id).order_by(COA_LEVEL.c.level_no)
        return list((await uow.session.execute(stmt)).mappings())

    async def replace_levels(self, uow: UnitOfWork, company_id: UUID, levels: Sequence[Mapping[str, Any]]) -> None:
        await uow.session.execute(delete(COA_LEVEL).where(COA_LEVEL.c.company_id == company_id))
        own = {"tenant_id": uow.tenant_id, "company_id": company_id}
        await uow.session.execute(insert(COA_LEVEL), [own | dict(level) for level in levels])

    async def misplaced(
        self, uow: UnitOfWork, company_id: UUID, mode: CodeMode, levels: Sequence[Level]
    ) -> list[tuple[str, int]]:
        """(کد، سطح) حساب‌هایی که با این سطح‌ها و این روش کدگذاری نمی‌خوانند؛ چند نمونه بس است."""
        parent = ACCOUNT.alias("parent")
        wrong: list[ColumnElement[bool]] = [_A.level.not_in([item.level_no for item in levels])]
        if mode == "hierarchical":
            wrong.append(_A.code.op("!~")("^[0-9]+$"))
            wrong.append(func.left(_A.code, func.char_length(parent.c.code)) != parent.c.code)
            total = 0
            for item in levels:
                if item.segment_length is None:
                    break
                total += item.segment_length
                wrong.append(and_(_A.level == item.level_no, func.char_length(_A.code) != total))
        stmt = (
            select(_A.code, _A.level)
            .select_from(ACCOUNT.outerjoin(parent, parent.c.id == _A.parent_id))
            .where(_A.company_id == company_id, or_(*wrong))
            .order_by(_A.code)
            .limit(5)
        )
        return [(row[0], row[1]) for row in await uow.session.execute(stmt)]

    # ------------------------------------------------------------ خواندن حساب

    def listing(self, company_id: UUID) -> Select[Any]:
        return select(ACCOUNT).where(_A.company_id == company_id)

    def tree(self, company_id: UUID) -> Select[Any]:
        """سطح به سطح: با کدگذاری آزاد، کد فرزند می‌تواند از کد والد کوچک‌تر باشد."""
        return select(*_NODE).where(_A.company_id == company_id).order_by(_A.level, _A.code)

    async def get(self, uow: UnitOfWork, account_id: UUID, *, lock: bool = False) -> RowMapping | None:
        stmt = select(ACCOUNT).where(_A.id == account_id)
        if lock:
            stmt = stmt.with_for_update(key_share=True)
        return (await uow.session.execute(stmt)).mappings().one_or_none()

    async def lock_out_postings(self, uow: UnitOfWork, account_id: UUID) -> None:
        """منتظر سندهای در جریان این حساب می‌ماند و تا پایان تراکنش سند تازه‌ای رویش نمی‌نشیند."""
        await uow.session.execute(select(_A.id).where(_A.id == account_id).with_for_update())

    async def first_posting_level(self, uow: UnitOfWork, company_id: UUID) -> int | None:
        stmt = select(func.min(_A.level)).where(_A.company_id == company_id, _A.kind == "posting")
        level: int | None = await uow.session.scalar(stmt)
        return level

    async def by_code(self, uow: UnitOfWork, company_id: UUID, code: str) -> UUID | None:
        found: UUID | None = await uow.session.scalar(select(_A.id).where(_A.company_id == company_id, _A.code == code))
        return found

    async def has_any(self, uow: UnitOfWork, company_id: UUID) -> bool:
        return bool(await uow.session.scalar(select(exists().where(_A.company_id == company_id))))

    async def children(self, uow: UnitOfWork, account_id: UUID, *, active_only: bool = False) -> int:
        stmt = select(func.count()).select_from(ACCOUNT).where(_A.parent_id == account_id)
        if active_only:
            stmt = stmt.where(_A.is_active)
        return int(await uow.session.scalar(stmt) or 0)

    async def subtree(self, uow: UnitOfWork, account_id: UUID) -> list[tuple[UUID, int, str]]:
        """(شناسه، سطح، کد) خود حساب و همهٔ زیرمجموعه‌اش، از بالا به پایین. ردیف‌ها تا پایان تراکنش قفل‌اند."""
        root = select(_A.id, literal(0).label("depth")).where(_A.id == account_id).cte("subtree", recursive=True)
        below = root.union_all(
            select(_A.id, root.c.depth + 1)
            .select_from(ACCOUNT.join(root, _A.parent_id == root.c.id))
            .where(root.c.depth < MAX_LEVEL)
        )
        stmt = select(_A.id, _A.level, _A.code).where(_A.id.in_(select(below.c.id))).order_by(_A.level, _A.code)
        return [(row[0], row[1], row[2]) for row in await uow.session.execute(stmt.with_for_update())]

    # ------------------------------------------------------------ نوشتن حساب

    async def insert(self, uow: UnitOfWork, values: Mapping[str, Any]) -> RowMapping:
        stmt = insert(ACCOUNT).values(tenant_id=uow.tenant_id, **values).returning(ACCOUNT)
        return (await uow.session.execute(stmt)).mappings().one()

    async def update(
        self, uow: UnitOfWork, account_id: UUID, values: Mapping[str, Any], expected_version: int
    ) -> RowMapping:
        return await update_versioned(uow, ACCOUNT, id=account_id, expected_version=expected_version, values=values)

    async def move(self, uow: UnitOfWork, account_id: UUID, parent_id: UUID, code: str) -> None:
        await uow.session.execute(update(ACCOUNT).where(_A.id == account_id).values(parent_id=parent_id, code=code))

    async def recode(self, uow: UnitOfWork, codes: Mapping[UUID, str]) -> None:
        """کد تازهٔ چند حساب یک سطح. سطح بالاتر باید پیش‌تر نوشته شده باشد: تریگر کد هر فرزند را با والدش می‌سنجد."""
        fresh = (
            select(
                func.unnest(literal(list(codes), ARRAY(Uuid))).label("id"),
                func.unnest(literal(list(codes.values()), ARRAY(Text))).label("code"),
            )
        ).subquery("fresh")
        await uow.session.execute(update(ACCOUNT).where(_A.id == fresh.c.id).values(code=fresh.c.code))

    async def delete(self, uow: UnitOfWork, account_id: UUID, expected_version: int) -> bool:
        stmt = delete(ACCOUNT).where(_A.id == account_id, _A.row_version == expected_version).returning(_A.id)
        return await uow.session.scalar(stmt) is not None

    async def copy_accounts(self, uow: UnitOfWork, source: UUID, target: UUID) -> int:
        """همهٔ حساب‌های یک شرکت، سطح به سطح؛ والد هر حساب همان کد در شرکت مقصد است."""
        copied = 0
        parent, new_parent = ACCOUNT.alias("parent"), ACCOUNT.alias("new_parent")
        for level in range(1, MAX_LEVEL + 1):
            rows = (
                select(literal(uow.tenant_id, Uuid), literal(target, Uuid), new_parent.c.id, *(_A[n] for n in _COPIED))
                .select_from(
                    ACCOUNT.outerjoin(parent, parent.c.id == _A.parent_id).outerjoin(
                        new_parent, and_(new_parent.c.company_id == target, new_parent.c.code == parent.c.code)
                    )
                )
                .where(_A.company_id == source, _A.level == level)
            )
            stmt = (
                insert(ACCOUNT).from_select(["tenant_id", "company_id", "parent_id", *_COPIED], rows).returning(_A.id)
            )
            found = len((await uow.session.execute(stmt)).all())
            if not found:
                break
            copied += found
        return copied

    # ------------------------------------------------------------ سند و نگاشت روی حساب

    async def has_postings(self, uow: UnitOfWork, account_ids: Collection[UUID]) -> bool:
        lines = JOURNAL_LINE.c
        return bool(await uow.session.scalar(select(exists().where(lines.account_id.in_(account_ids)))))

    async def posted_currencies(self, uow: UnitOfWork, account_id: UUID) -> set[str]:
        stmt = select(BALANCE_BUCKET.c.currency).where(BALANCE_BUCKET.c.account_id == account_id).distinct()
        return set((await uow.session.execute(stmt)).scalars())

    async def fx_balances(self, uow: UnitOfWork, account_id: UUID, base: str | None) -> list[str]:
        """ارزهایی که این حساب در آن‌ها مانده دارد، یا به ارز پایه تفاوت تسعیر نشده برایشان مانده است."""
        bucket = BALANCE_BUCKET.c
        stmt = (
            select(bucket.currency)
            .where(bucket.account_id == account_id, bucket.currency != base)
            .group_by(bucket.currency)
            .having(
                or_(
                    func.sum(bucket.debit_txn - bucket.credit_txn) != 0,
                    func.sum(bucket.debit_base - bucket.credit_base) != 0,
                )
            )
        )
        return sorted((await uow.session.execute(stmt)).scalars())

    async def subledger(self, uow: UnitOfWork, kind: str) -> RowMapping | None:
        """زیردفتری که حساب کنترلی با آن مقایسه می‌شود: ماژول صاحب و جایگاه تفصیلی."""
        stmt = select(SUBLEDGER_SOURCE).where(SUBLEDGER_SOURCE.c.subledger_kind == kind)
        return (await uow.session.execute(stmt)).mappings().one_or_none()

    async def books_in_use(self, uow: UnitOfWork, company_id: UUID) -> bool:
        """آیا دفتری از این شرکت قطعی، بسته یا به سامانه فرستاده شده است؟"""
        years = FISCAL_YEAR.c
        settled = or_(years.status != "open", years.finalized_through.is_not(None))
        if await uow.session.scalar(select(exists().where(years.company_id == company_id, settled))):
            return True
        return await self.has_eledger_export(uow, company_id)

    async def has_eledger_export(self, uow: UnitOfWork, company_id: UUID) -> bool:
        return bool(await uow.session.scalar(select(exists().where(ELEDGER_EXPORT.c.company_id == company_id))))

    async def lock_years(self, uow: UnitOfWork, company_id: UUID) -> None:
        """بُرش قطعی و بستن سال ردیف سال را انحصاری می‌گیرند، پس تا پایان این تراکنش صبر می‌کنند؛ ثبت سند نه."""
        columns = FISCAL_YEAR.c
        stmt = select(columns.id).where(columns.company_id == company_id).order_by(columns.start_date)
        await uow.session.execute(stmt.with_for_update(read=True, key_share=True))

    async def has_settled_postings(self, uow: UnitOfWork, account_ids: Collection[UUID]) -> bool:
        """آیا سندی از این حساب‌ها دائم شده یا در سالی است که دیگر باز نیست؟"""
        lines, years = JOURNAL_LINE.c, FISCAL_YEAR.c
        settled = or_(years.status != "open", lines.journal_date <= years.finalized_through)
        stmt = select(exists().where(lines.account_id.in_(account_ids), years.id == lines.fiscal_year_id, settled))
        return bool(await uow.session.scalar(stmt))

    async def mapped_keys(self, uow: UnitOfWork, account_ids: Collection[UUID], today: date) -> list[str]:
        """کلیدهایی که هنوز ممکن است به این حساب‌ها برسند؛ سند سال باز با قاعدهٔ همان تاریخ زده می‌شود، نه امروز."""
        rule, years = POSTING_RULE.c, FISCAL_YEAR.c
        first_open = (
            select(func.min(years.start_date))
            .where(years.company_id == rule.company_id, years.status.in_(("open", "closing")))
            .correlate(POSTING_RULE)
            .scalar_subquery()
        )
        stmt = select(rule.posting_key).where(
            rule.account_id.in_(account_ids), rule.is_active, rule.valid_to >= func.least(first_open, today)
        )
        return sorted(set((await uow.session.execute(stmt)).scalars()))

    async def keys_refusing_type(self, uow: UnitOfWork, account_id: UUID, account_type: str) -> list[str]:
        """کلیدهایی که قاعدهٔ فعالشان، با شرط یا بی شرط، به این حساب می‌رسد ولی حساب این نوع را نمی‌پذیرند."""
        rule, key = POSTING_RULE.c, POSTING_KEY.c
        stmt = (
            select(rule.posting_key)
            .select_from(POSTING_RULE.join(POSTING_KEY, key.key == rule.posting_key))
            .where(
                rule.account_id == account_id,
                rule.is_active,
                key.expected_account_types != [],
                literal(account_type) != all_(key.expected_account_types),
            )
        )
        return sorted(set((await uow.session.execute(stmt)).scalars()))

    async def active_keys(self, uow: UnitOfWork, account_id: UUID, keys: Collection[str]) -> list[str]:
        """کدام‌یک از این کلیدها قاعدهٔ فعالی به این حساب دارد؟"""
        rule = POSTING_RULE.c
        stmt = select(rule.posting_key).where(rule.account_id == account_id, rule.is_active, rule.posting_key.in_(keys))
        return sorted(set((await uow.session.execute(stmt)).scalars()))

    async def has_rules(self, uow: UnitOfWork, account_id: UUID) -> bool:
        """هر قاعده‌ای، حتی پایان‌یافته."""
        return bool(await uow.session.scalar(select(exists().where(POSTING_RULE.c.account_id == account_id))))

    async def is_used(self, uow: UnitOfWork, company_id: UUID) -> bool:
        """آیا سندی در این شرکت هست؟ پیش‌نویس و سند تکرارشونده را کلید خارجی خود حساب نگه می‌دارد."""
        return bool(await uow.session.scalar(select(exists().where(JOURNAL_LINE.c.company_id == company_id))))

    # ------------------------------------------------------------ همهٔ کدینگ یک شرکت

    async def clear_chart(self, uow: UnitOfWork, company_id: UUID) -> int:
        """قاعده‌ها، حساب‌ها از پایین به بالا و سطح‌ها. تعداد حساب‌ها را برمی‌گرداند."""
        await uow.session.execute(delete(POSTING_RULE).where(POSTING_RULE.c.company_id == company_id))
        own = select(_A.id).where(_A.company_id == company_id)
        await uow.session.execute(delete(ACCOUNT_DIMENSION_RULE).where(_R.account_id.in_(own)))
        removed = 0
        for level in range(MAX_LEVEL, 0, -1):
            stmt = delete(ACCOUNT).where(_A.company_id == company_id, _A.level == level).returning(_A.id)
            removed += len((await uow.session.execute(stmt)).all())
        await uow.session.execute(delete(COA_LEVEL).where(COA_LEVEL.c.company_id == company_id))
        return removed

    async def start_free_chart(
        self, uow: UnitOfWork, company_id: UUID, template: Mapping[Any, Any], modules: Collection[str] | None
    ) -> None:
        """پیکربندی کدینگ «حفظ‌شده»: سطح‌های قالب با نام خودشان، ولی کد هر حساب آزاد است (۰۸ D-MG12)."""
        config = {
            "code_mode": "free",
            "coa_template_code": template["code"],
            "coa_template_version": template["version"],
            "mapped_modules": None if modules is None else sorted(modules),
        }
        await self._save_config(uow, company_id, config)
        levels = [
            {"level_no": item["level"], "name_fa": item["name_fa"], "segment_length": item.get("segment_length")}
            for item in template["levels"]
        ]
        await self.replace_levels(uow, company_id, levels)

    async def copy_setup(self, uow: UnitOfWork, source: Mapping[Any, Any], target: UUID) -> None:
        """پیکربندی و سطح‌های شرکت مبدأ."""
        kept = [c.name for c in COMPANY_CONFIG.c if c.name not in {"tenant_id", "id", "company_id", "row_version"}]
        await self._save_config(uow, target, {name: source[name] for name in kept})
        names = ("level_no", "name_fa", "segment_length")
        levels = [{name: row[name] for name in names} for row in await self.levels(uow, source["company_id"])]
        await self.replace_levels(uow, target, levels)

    async def copy_extensions(self, uow: UnitOfWork, source: UUID, target: UUID) -> None:
        """افزونه‌هایی که کدینگ مبدأ دارد در مقصد هم اعمال‌شده‌اند؛ وگرنه همان افزونه دوباره روی همان حساب‌ها می‌آمد."""
        own = COA_EXTENSION_APPLIED.c
        kept = ("template_code", "template_version", "accounts_added", "rules_added")
        rows = select(literal(uow.tenant_id, Uuid), literal(target, Uuid), *(own[name] for name in kept)).where(
            own.company_id == source
        )
        stmt = insert(COA_EXTENSION_APPLIED).from_select(["tenant_id", "company_id", *kept], rows)
        await uow.session.execute(stmt)

    async def _save_config(self, uow: UnitOfWork, company_id: UUID, values: Mapping[str, Any]) -> None:
        stmt = upsert(COMPANY_CONFIG).values(tenant_id=uow.tenant_id, company_id=company_id, **values)
        stmt = stmt.on_conflict_do_update(index_elements=["tenant_id", "company_id"], set_=dict(values))
        await uow.session.execute(stmt)

    # ------------------------------------------------------------ قاعدهٔ بُعد

    async def dimension_rules(self, uow: UnitOfWork, account_id: UUID) -> dict[str, Requirement]:
        stmt = (
            select(_T.code, _R.requirement)
            .select_from(ACCOUNT_DIMENSION_RULE.join(DIMENSION_TYPE, _T.id == _R.dimension_type_id))
            .where(_R.account_id == account_id)
            .order_by(_T.slot, _T.code)
        )
        return {row[0]: row[1] for row in await uow.session.execute(stmt)}

    async def replace_dimension_rules(
        self, uow: UnitOfWork, account_id: UUID, rules: Mapping[UUID, Requirement]
    ) -> None:
        await uow.session.execute(delete(ACCOUNT_DIMENSION_RULE).where(_R.account_id == account_id))
        if rules:
            rows = [
                {"tenant_id": uow.tenant_id, "account_id": account_id, "dimension_type_id": t, "requirement": r}
                for t, r in rules.items()
            ]
            await uow.session.execute(insert(ACCOUNT_DIMENSION_RULE), rows)

    async def copy_dimension_rules(self, uow: UnitOfWork, source: UUID, target: UUID) -> None:
        twin = ACCOUNT.alias("twin")
        rows = (
            select(literal(uow.tenant_id, Uuid), twin.c.id, _R.dimension_type_id, _R.requirement)
            .select_from(
                ACCOUNT_DIMENSION_RULE.join(ACCOUNT, _A.id == _R.account_id).join(
                    twin, and_(twin.c.company_id == target, twin.c.code == _A.code)
                )
            )
            .where(_A.company_id == source)
        )
        names = ["tenant_id", "account_id", "dimension_type_id", "requirement"]
        await uow.session.execute(insert(ACCOUNT_DIMENSION_RULE).from_select(names, rows))
