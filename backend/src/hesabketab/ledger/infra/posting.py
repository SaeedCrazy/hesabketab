"""دسترسی موتور ثبت به پایگاه داده: زمینهٔ تاریخ سند، حساب‌ها و تفصیلی‌ها یک‌جا، نگاشت گروهی و درج سند.

هر پرسش برای همهٔ سطرهای سند یک بار اجرا می‌شود؛ سند ده‌هزارسطری همان تعداد رفت‌وبرگشت سند پنج‌سطری را دارد.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from types import NoneType
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    LargeBinary,
    RowMapping,
    SmallInteger,
    Text,
    Uuid,
    and_,
    any_,
    bindparam,
    func,
    literal,
    or_,
    select,
    true,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

from hesabketab.core.api import NumberedWrite
from hesabketab.kernel.db.fn import DbFn, call_many, call_one
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.money import RoundingMode
from hesabketab.ledger.domain.posting import VoucherLine
from hesabketab.ledger.infra.arrays import array_rows
from hesabketab.ledger.infra.mapping import ResolvedAccount
from hesabketab.ledger.infra.tables_master import (
    ACCOUNT,
    ACCOUNT_DIMENSION_RULE,
    COMPANY_CONFIG,
    DIMENSION_TYPE,
    DIMENSION_VALUE,
    FISCAL_PERIOD,
    FISCAL_YEAR,
    PERIOD_MODULE_LOCK,
    POSTING_RULE,
)
from hesabketab.ledger.infra.tables_posting import DIMS, JOURNAL, JOURNAL_LINE, JOURNAL_TYPE

__all__ = ["ClaimedSource", "DayRow", "EntityKey", "PostingRepository", "VoucherDocuments"]


@dataclass(frozen=True, slots=True)
class ClaimedSource:
    """سند باطل‌نشدهٔ همین مبدأ و رویداد."""

    journal_id: UUID
    request_hash: bytes | None


CLAIM_SOURCE = DbFn(
    "ledger.claim_source",
    {
        "p_company_id": Uuid(),
        "p_source_module": Text(),
        "p_source_doc_type": Text(),
        "p_source_doc_id": Uuid(),
        "p_source_event": Text(),
    },
    returns=ClaimedSource,
    many=True,
)
VOID_JOURNAL = DbFn(
    "ledger.void_journal",
    {
        "p_journal_id": Uuid(),
        "p_void_id": Uuid(),
        "p_reference_no": BigInteger(),
        "p_reference_text": Text(),
        "p_reason": Text(),
        "p_soft_close_override": Boolean(),
        "p_number_issued_id": Uuid(),
    },
    returns=UUID,
)
REVERSE_JOURNAL = DbFn(
    "ledger.reverse_journal",
    {
        "p_journal_id": Uuid(),
        "p_reversal_id": Uuid(),
        "p_date": Date(),
        "p_reference_no": BigInteger(),
        "p_reference_text": Text(),
        "p_description": Text(),
        "p_source_event": Text(),
        "p_soft_close_override": Boolean(),
        "p_number_issued_id": Uuid(),
    },
    returns=UUID,
)

INSERT_VOUCHER = DbFn(
    "ledger.insert_voucher",
    {
        "p_header": Text(),
        "p_lines": Text(),
        "p_request_hash": LargeBinary(),
        "p_reference_no": BigInteger(),
        "p_reference_text": Text(),
        "p_number_issued_id": Uuid(),
    },
    returns=NoneType,
)

type EntityKey = tuple[UUID, UUID]  # نوع بُعد، شناسهٔ رکورد ماژول صاحب

_J, _L, _T = JOURNAL.c, JOURNAL_LINE.c, JOURNAL_TYPE.c
_Y, _P, _M = FISCAL_YEAR.c, FISCAL_PERIOD.c, PERIOD_MODULE_LOCK.c
_C = COMPANY_CONFIG.c
_A, _AR = ACCOUNT.c, ACCOUNT_DIMENSION_RULE.c
_DT, _DV, _R = DIMENSION_TYPE.c, DIMENSION_VALUE.c, POSTING_RULE.c


@dataclass(frozen=True, slots=True)
class VoucherDocuments:
    """سند آمادهٔ درج؛ فقط شمارهٔ عطف مانده است."""

    header: str
    lines: str
    request_hash: bytes


@dataclass(frozen=True, slots=True)
class DayRow:
    """سال و دورهٔ یک تاریخ، با آنچه برای وضعیت ثبت لازم است."""

    fiscal_year_id: UUID
    period_id: UUID
    base_currency: str
    start_date: date
    end_date: date
    year_status: str
    opening_state: str
    previous_year_id: UUID | None
    finalized_through: date | None
    period_status: str
    minor_unit: int
    fx_rounding_mode: RoundingMode
    default_rate_type_id: UUID | None
    locked_modules: frozenset[str]


# دستورهای مسیر ثبت یک بار ساخته می‌شوند: ساختن دوبارهٔ درخت SQLAlchemy برای هر سند از خود پرسش‌ها گران‌تر بود
_DAY = (
    select(
        _Y.id.label("fiscal_year_id"),
        _P.id.label("period_id"),
        _Y.base_currency,
        _Y.start_date,
        _Y.end_date,
        _Y.status.label("year_status"),
        _Y.opening_state,
        _Y.previous_year_id,
        _Y.finalized_through,
        _P.status.label("period_status"),
        func.ledger.currency_minor_unit(_Y.base_currency, type_=SmallInteger()).label("minor_unit"),
        func.coalesce(_C.fx_rounding_mode, "half_up").label("fx_rounding_mode"),
        _C.default_rate_type_id,
    )
    .select_from(
        FISCAL_YEAR.join(FISCAL_PERIOD, _P.fiscal_year_id == _Y.id).outerjoin(
            COMPANY_CONFIG, _C.company_id == _Y.company_id
        )
    )
    .where(
        _Y.company_id == bindparam("p_company"),
        _Y.start_date <= bindparam("p_on", type_=Date()),
        _Y.end_date >= bindparam("p_on", type_=Date()),
        _P.start_date <= bindparam("p_on", type_=Date()),
        _P.end_date >= bindparam("p_on", type_=Date()),
    )
)
_DAY_LOCKED = _DAY.with_for_update(read=True, key_share=True, of=[FISCAL_YEAR, FISCAL_PERIOD])
_LOCKED_MODULES = select(_M.module).where(_M.period_id == bindparam("p_period"))
_ACCOUNTS = (
    select(
        _A.id,
        _A.code,
        _A.kind,
        _A.account_type,
        _A.posting_policy,
        _A.allowed_source_modules,
        _A.currency_policy,
        _A.fixed_currency,
        _A.branch_rule,
        _A.is_active,
    )
    .where(_A.company_id == bindparam("p_company"), _A.id == any_(bindparam("p_ids", type_=ARRAY(Uuid))))
    .order_by(_A.id)
)
_ACCOUNTS_LOCKED = _ACCOUNTS.with_for_update(read=True, key_share=True)
_DIMENSION_RULES = (
    select(_AR.account_id, _AR.dimension_type_id, _DT.code, _AR.requirement)
    .select_from(ACCOUNT_DIMENSION_RULE.join(DIMENSION_TYPE, _DT.id == _AR.dimension_type_id))
    .where(_AR.account_id == any_(bindparam("p_ids", type_=ARRAY(Uuid))))
)
_DIMENSION_TYPES = select(DIMENSION_TYPE).where(_DT.code == any_(bindparam("p_codes", type_=ARRAY(Text))))


def _effective_values(asked: Any | None = None) -> Any:
    """مقدار مؤثر هر مقدار خواسته: خودش یا، اگر ادغام شده، برنده‌اش."""
    chosen = DIMENSION_VALUE.alias("chosen")
    source: Any = chosen
    if asked is not None:
        same = and_(chosen.c.dimension_type_id == asked.c.type_id, chosen.c.source_entity_id == asked.c.entity_id)
        source = asked.join(chosen, same)
    stmt = select(
        chosen.c.id.label("asked"),
        chosen.c.source_entity_id.label("entity_id"),
        _DV.id,
        _DV.dimension_type_id.label("type_id"),
        _DV.slot,
        _DV.company_id,
        _DV.is_active,
        _DV.is_group,
    ).select_from(source.join(DIMENSION_VALUE, _DV.id == func.coalesce(chosen.c.merged_into_id, chosen.c.id)))
    return stmt if asked is not None else stmt.where(chosen.c.id == any_(bindparam("p_ids", type_=ARRAY(Uuid))))


_VALUES_BY_ID = _effective_values()
_VALUES_BY_ENTITY = _effective_values(array_rows("asked", type_id=Uuid(), entity_id=Uuid()))
_CONDITION = func.jsonb_object_keys(_R.conditions).table_valued("name").render_derived("asked")
_CONDITION_NAMES = (
    select(_R.posting_key, func.array_agg(_CONDITION.c.name.distinct()))
    .select_from(POSTING_RULE.join(_CONDITION, true()))
    .where(
        _R.company_id == bindparam("p_company"),
        _R.posting_key == any_(bindparam("p_keys", type_=ARRAY(Text))),
        _R.is_active,
        _R.valid_from <= bindparam("p_on", type_=Date()),
        _R.valid_to >= bindparam("p_on", type_=Date()),
    )
    .group_by(_R.posting_key)
)


def _resolve_many() -> Any:
    wanted = (
        func.unnest(bindparam("p_keys", type_=ARRAY(Text)), bindparam("p_attrs", type_=ARRAY(JSONB)), type_=Text())
        .table_valued("key", "attrs", with_ordinality="n")
        .render_derived("wanted")
    )
    found = (
        func.ledger.resolve_account(
            bindparam("p_company", type_=Uuid()),
            wanted.c.key,
            bindparam("p_on", type_=Date()),
            func.cast(wanted.c.attrs, JSONB),
        )
        .table_valued("rule_id", "account_id", "dimension_defaults")
        .lateral("found")
    )
    return (
        select(found.c.rule_id, found.c.account_id, found.c.dimension_defaults)
        .select_from(wanted.join(found, true()))
        .order_by(wanted.c.n)
    )


_RESOLVE_MANY = _resolve_many()


class PostingRepository:
    def __init__(self) -> None:
        self._kinds: dict[str, RowMapping] = {}

    # ------------------------------------------------------------ مبدأ

    async def claim(
        self, uow: UnitOfWork, company_id: UUID, module: str, doc_type: str, doc_id: UUID, event: str
    ) -> ClaimedSource | None:
        """قفل تراکنشی روی کلید مبدأ و سپس جست‌وجو؛ دو ثبت هم‌زمان یک مبدأ پشت سر هم انجام می‌شوند."""
        found = await call_many(
            uow,
            CLAIM_SOURCE,
            p_company_id=company_id,
            p_source_module=module,
            p_source_doc_type=doc_type,
            p_source_doc_id=doc_id,
            p_source_event=event,
        )
        return found[0] if found else None

    async def of_source(
        self, uow: UnitOfWork, company_id: UUID, module: str, doc_type: str, doc_id: UUID, event: str
    ) -> ClaimedSource | None:
        """همان جست‌وجو بی قفل، برای سنجش بی‌نوشتن."""
        stmt = select(_J.id, _J.request_hash).where(
            _J.company_id == company_id,
            _J.source_module == module,
            _J.source_doc_type == doc_type,
            _J.source_doc_id == doc_id,
            _J.source_event == event,
            _J.status != "voided",
        )
        row = (await uow.session.execute(stmt)).one_or_none()
        return None if row is None else ClaimedSource(row[0], row[1])

    # ------------------------------------------------------------ زمینهٔ سند

    async def journal_type(self, uow: UnitOfWork, code: str) -> RowMapping:
        """نوع سند جدول محصول است و فقط با مهاجرت عوض می‌شود؛ یک بار برای هر نمونه خوانده می‌شود."""
        if code not in self._kinds:
            stmt = select(JOURNAL_TYPE).where(_T.code == code)
            self._kinds[code] = (await uow.session.execute(stmt)).mappings().one()
        return self._kinds[code]

    async def day(self, uow: UnitOfWork, company_id: UUID, on: date, *, lock: bool) -> DayRow | None:
        """سال و دورهٔ تاریخ سند. با `lock` تا پایان تراکنش کسی وضعیت آن‌ها را عوض نمی‌کند، پس همین خواندن معتبر می‌ماند."""
        found = await uow.session.execute(_DAY_LOCKED if lock else _DAY, {"p_company": company_id, "p_on": on})
        row = found.mappings().one_or_none()
        if row is None:
            return None
        if row["minor_unit"] is None:
            raise RuntimeError(f"base currency {row['base_currency']} is not active")
        # پس از قفل: قفل ماژولی که ثبت پشت آن مانده بود با snapshot تازه دیده می‌شود
        locks = await uow.session.execute(_LOCKED_MODULES, {"p_period": row["period_id"]})
        return DayRow(**row, locked_modules=frozenset(locks.scalars()))

    # ------------------------------------------------------------ حساب، بُعد و نگاشت

    async def accounts(
        self, uow: UnitOfWork, company_id: UUID, account_ids: Collection[UUID], *, lock: bool
    ) -> dict[UUID, RowMapping]:
        """حساب‌های سند. قفل به ترتیب شناسه گرفته می‌شود؛ دو سند روی همان حساب‌ها با هر ترتیبی بن‌بست نمی‌سازند."""
        found = await uow.session.execute(
            _ACCOUNTS_LOCKED if lock else _ACCOUNTS, {"p_company": company_id, "p_ids": list(account_ids)}
        )
        return {row["id"]: row for row in found.mappings()}

    async def dimension_rules(
        self, uow: UnitOfWork, account_ids: Collection[UUID]
    ) -> dict[UUID, dict[UUID, tuple[str, str]]]:
        """حساب ← نوع بُعد ← (کد نوع، اجبار)."""
        rules: dict[UUID, dict[UUID, tuple[str, str]]] = {}
        found = await uow.session.execute(_DIMENSION_RULES, {"p_ids": list(account_ids)})
        for account_id, type_id, code, requirement in found:
            rules.setdefault(account_id, {})[type_id] = (code, requirement)
        return rules

    async def dimension_types(self, uow: UnitOfWork, codes: Collection[str]) -> dict[str, RowMapping]:
        found = await uow.session.execute(_DIMENSION_TYPES, {"p_codes": list(codes)})
        return {row["code"]: row for row in found.mappings()}

    async def dimension_values(self, uow: UnitOfWork, value_ids: Collection[UUID]) -> dict[UUID, RowMapping]:
        """مقدار مؤثر هر شناسه: مقداری که ادغام شده با برنده‌اش در سند می‌نشیند (`id`)."""
        found = await uow.session.execute(_VALUES_BY_ID, {"p_ids": list(value_ids)})
        return {row["asked"]: row for row in found.mappings()}

    async def entity_values(self, uow: UnitOfWork, keys: Collection[EntityKey]) -> dict[EntityKey, RowMapping]:
        """مقدار مؤثر رکوردهای ماژول‌های دیگر، برای هر (نوع، رکورد) که در دفتر کل مقدار دارد."""
        if not keys:
            return {}
        types, entities = zip(*keys, strict=True)
        found = await uow.session.execute(_VALUES_BY_ENTITY, {"type_id": list(types), "entity_id": list(entities)})
        return {(row["type_id"], row["entity_id"]): row for row in found.mappings()}

    async def condition_names(
        self, uow: UnitOfWork, company_id: UUID, keys: Collection[str], on: date
    ) -> dict[str, frozenset[str]]:
        """ویژگی‌هایی که شرط قاعده‌های هر کلید می‌پرسند. ویژگی دیگر در نتیجهٔ نگاشت اثر ندارد و کش را نمی‌شکافد."""
        found = await uow.session.execute(_CONDITION_NAMES, {"p_company": company_id, "p_keys": list(keys), "p_on": on})
        names = {row[0]: frozenset(row[1]) for row in found}
        return {key: names.get(key, frozenset()) for key in keys}

    async def resolve_many(
        self, uow: UnitOfWork, company_id: UUID, on: date, asked: Sequence[tuple[str, Mapping[str, str]]]
    ) -> list[ResolvedAccount]:
        """`ledger.resolve_account` برای چند (کلید، ویژگی) در یک دستور. یک کلید بی‌نگاشت همهٔ دستور را رد می‌کند."""
        values = {
            "p_company": company_id,
            "p_on": on,
            "p_keys": [key for key, _ in asked],
            "p_attrs": [dict(attributes) for _, attributes in asked],
        }
        found = await uow.session.execute(_RESOLVE_MANY, values)
        return [ResolvedAccount(row[0], row[1], row[2]) for row in found]

    # ------------------------------------------------------------ سند

    async def journal(self, uow: UnitOfWork, journal_id: UUID, *, lock: str | None = None) -> RowMapping | None:
        """`lock="void"` برای ابطال (FOR UPDATE) و `lock="reverse"` برای برگشت و بررسی (FOR NO KEY UPDATE).

        هر دو با هم تعارض دارند، پس ابطال، برگشت و بررسی یک سند پشت سر هم انجام می‌شوند و وضعیت تازه را می‌بینند.
        """
        stmt = select(JOURNAL).where(_J.id == journal_id)
        if lock is not None:
            stmt = stmt.with_for_update(key_share=lock == "reverse")
        return (await uow.session.execute(stmt)).mappings().one_or_none()

    async def mirror_of(self, uow: UnitOfWork, journal_id: UUID) -> RowMapping | None:
        """برگشت فعال سند، یا سند ابطالش."""
        stmt = select(JOURNAL).where(
            or_(
                and_(_J.reversal_of_journal_id == journal_id, _J.status != "voided"),
                _J.void_of_journal_id == journal_id,
            )
        )
        return (await uow.session.execute(stmt)).mappings().one_or_none()

    async def company_has(self, uow: UnitOfWork, company_id: UUID, journal_id: UUID, *, lock: bool) -> bool:
        """سندی از همین شرکت؟ `lock` همان قفلی را که کلید خارجی هنگام درج می‌گیرد پیش از شمارهٔ عطف می‌گیرد: ابطال، سند
        را قفل می‌کند و سپس منتظر شماره می‌ماند و ترتیب وارونه بن‌بست می‌شد."""
        stmt = select(literal(1)).select_from(JOURNAL).where(_J.id == journal_id, _J.company_id == company_id)
        if lock:
            stmt = stmt.with_for_update(read=True, key_share=True)
        return await uow.session.scalar(stmt) is not None

    async def posted_lines(self, uow: UnitOfWork, journal_id: UUID) -> list[RowMapping]:
        stmt = (
            select(
                _L.line_no,
                _L.account_id,
                _L.posting_key,
                _L.posting_rule_id,
                _L.source_line_ref,
                _L.debit_base,
                _L.credit_base,
            )
            .where(_L.journal_id == journal_id)
            .order_by(_L.line_no)
        )
        return list((await uow.session.execute(stmt)).mappings())

    @staticmethod
    def voucher_documents(header: Mapping[str, Any], lines: Iterable[VoucherLine]) -> VoucherDocuments:
        """سرسند و سطرها به شکل JSON، بی هیچ رفت‌وبرگشتی و پیش از قفل شماره. مبلغ و نرخ رشته‌اند، نه عدد JSON."""
        given = {name: value for name, value in header.items() if name != "request_hash"}
        rows = [_line_values(number, line) for number, line in enumerate(lines, start=1)]
        return VoucherDocuments(_document(given), _document(rows), header["request_hash"])

    @staticmethod
    def voucher_write(documents: VoucherDocuments) -> NumberedWrite:
        """نوشتن سرسند و همهٔ سطرها، همراه شماره با یک رفت‌وبرگشت (`NumberingService.allocate`).

        شمارهٔ عطف تا پایان تراکنش قفل است و ثبت‌های همین سال پشت آن صف می‌کشند، پس هرچه پیش از گرفتن شماره معلوم است پیش
        از آن آماده شده است (`voucher_documents`). یک پارامتر برای هر خانه شدنی نبود: پروتکل PostgreSQL بیش از ۶۵٬۵۳۵
        پارامتر نمی‌پذیرد.
        """
        return NumberedWrite(
            INSERT_VOUCHER,
            {
                "p_header": documents.header,
                "p_lines": documents.lines,
                "p_request_hash": documents.request_hash,
            },
        )

    async def void(self, uow: UnitOfWork, journal_id: UUID, **values: Any) -> UUID:
        found: UUID = await call_one(uow, VOID_JOURNAL, p_journal_id=journal_id, **values)
        return found

    async def reverse(self, uow: UnitOfWork, journal_id: UUID, **values: Any) -> UUID:
        found: UUID = await call_one(uow, REVERSE_JOURNAL, p_journal_id=journal_id, **values)
        return found


def _document(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _line_values(number: int, line: VoucherLine) -> dict[str, Any]:
    """ستون‌های یک سطر؛ ستون خالی نمی‌آید تا سند ده‌هزارسطری کوچک بماند."""
    values = {
        "line_no": number,
        "is_memo": line.is_memo,
        "account_id": line.account_id,
        "branch_id": line.branch_id,
        "currency": line.currency,
        "exchange_rate": line.rate,
        "rate_type_id": line.rate_type_id,
        "debit_txn": line.debit_txn,
        "credit_txn": line.credit_txn,
        "debit_base": line.debit_base,
        "credit_base": line.credit_base,
        "line_kind": line.kind,
        "quantity": line.quantity,
        "description": line.description,
        "posting_key": line.posting_key,
        "posting_rule_id": line.posting_rule_id,
        "source_line_ref": line.source_line_ref,
    }
    values |= zip(DIMS, line.dims, strict=True)
    return {name: value for name, value in values.items() if value is not None}
