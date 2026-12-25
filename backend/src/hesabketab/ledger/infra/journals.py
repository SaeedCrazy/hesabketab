"""خواندن سند و پیش‌نویس به یک شکل.

پیش‌نویس و سندی که از آن ساخته می‌شود یک شناسه دارند و برای کاربر یک چیزند، پس `VOUCHERS` هر دو جدول را با ستون‌های
هم‌نام کنار هم می‌گذارد. شرط روی سطرها هم روی هر دو جدول سطر است (`VOUCHER_LINES`).
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    ColumnElement,
    DateTime,
    Integer,
    Numeric,
    RowMapping,
    Select,
    Text,
    Uuid,
    and_,
    cast,
    false,
    func,
    literal,
    null,
    or_,
    select,
    union_all,
    update,
)

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.authorizer import ScopeFilter
from hesabketab.ledger.infra.tables_master import ACCOUNT, DIMENSION_TYPE, DIMENSION_VALUE, RATE_TYPE
from hesabketab.ledger.infra.tables_posting import DIMS, JOURNAL, JOURNAL_DRAFT, JOURNAL_DRAFT_LINE, JOURNAL_LINE

__all__ = ["VOUCHERS", "JournalRepository"]

_J, _L = JOURNAL.c, JOURNAL_LINE.c
_D, _DL = JOURNAL_DRAFT.c, JOURNAL_DRAFT_LINE.c
_A, _RT = ACCOUNT.c, RATE_TYPE.c
_DV, _DT = DIMENSION_VALUE.c, DIMENSION_TYPE.c


def _none(kind: Any, name: str) -> ColumnElement[Any]:
    return cast(null(), kind).label(name)


# نوع هر ستون در دو طرف باید درست یکی باشد (دامنه و char(3) هم نه)؛ وگرنه برنامه‌ریز اجتماع را باز نمی‌کند و هر صفحهٔ فهرست
# همهٔ سندهای شرکت را می‌خواند.
VOUCHERS = union_all(
    select(
        _J.tenant_id,
        _J.id,
        cast(literal("journal"), Text).label("kind"),
        _J.status,
        _J.company_id,
        _J.branch_id,
        _J.journal_date,
        _J.journal_type,
        _J.reference_no,
        _J.reference_text,
        _J.permanent_no,
        _J.daily_no,
        _J.description,
        _J.source_module,
        _J.source_doc_type,
        _J.source_doc_id,
        _J.source_doc_no,
        cast(_J.total_debit_base, Numeric).label("total_debit_base"),
        cast(_J.base_currency, Text).label("base_currency"),
        _J.line_count,
        _J.posted_by.label("author_id"),
        _J.posted_at.label("recorded_at"),
        _J.reviewed_at,
        _J.legacy_ref,
    ),
    select(
        _D.tenant_id,
        _D.id,
        cast(literal("draft"), Text),
        _D.status,
        _D.company_id,
        _D.branch_id,
        _D.journal_date,
        _D.journal_type,
        _none(BigInteger, "reference_no"),
        _none(Text, "reference_text"),
        _none(Integer, "permanent_no"),
        _none(Integer, "daily_no"),
        _D.description,
        cast(literal("ledger"), Text),
        _none(Text, "source_doc_type"),
        _none(Uuid, "source_doc_id"),
        _none(Text, "source_doc_no"),
        _none(Numeric, "total_debit_base"),
        _none(Text, "base_currency"),
        select(cast(func.count(), Integer)).where(_DL.draft_id == _D.id).correlate(JOURNAL_DRAFT).scalar_subquery(),
        _D.created_by,
        _D.created_at,
        _none(DateTime(timezone=True), "reviewed_at"),
        _D.legacy_ref,
    ),
).subquery("voucher")
_V = VOUCHERS.c

_POINTS = ("account_id", "branch_id", *DIMS)
VOUCHER_LINES = union_all(
    select(_L.journal_id.label("voucher_id"), _L.company_id, *(_L[name] for name in _POINTS)),
    select(_DL.draft_id, _DL.company_id, *(_DL[name] for name in _POINTS)),
).subquery("voucher_line")
_VL = VOUCHER_LINES.c

_SHOWN = (
    "line_no", "account_id", "branch_id", *DIMS, "currency", "exchange_rate", "rate_type_id", "debit_txn", "credit_txn",
    "debit_base", "credit_base", "quantity", "description",
)  # fmt: skip


class JournalRepository:
    # ------------------------------------------------------------ فهرست

    @staticmethod
    def listing(uow: UnitOfWork, company_id: UUID) -> Select[Any]:
        """شرط کسب‌وکار را RLS هم می‌گذارد، ولی زیر اجتماع دو جدول؛ برنامه‌ریز فقط با شرط بیرونی می‌فهمد که نمایهٔ تاریخ
        ترتیب فهرست را دارد و همهٔ سندها را نمی‌خواند."""
        return select(VOUCHERS).where(_V.tenant_id == uow.tenant_id, _V.company_id == company_id)

    @staticmethod
    def hidden(scope: ScopeFilter) -> ColumnElement[bool] | None:
        """سندی که دست‌کم یک سطرش در شعبه‌ای بیرون از دامنهٔ کاربر است؛ None وقتی هیچ انتسابی به شعبه محدود نیست."""
        if not any("branch_id" in grant for grant in scope.grants):
            return None
        seen = [
            and_(
                *([_VL.company_id.in_(grant["company_id"])] if "company_id" in grant else []),
                *([_VL.branch_id.in_(grant["branch_id"])] if "branch_id" in grant else []),
            )
            for grant in scope.grants
        ]
        return (
            select(literal(1)).where(_VL.voucher_id == _V.id, _VL.branch_id.is_not(None), ~or_(false(), *seen)).exists()
        )

    async def with_account(self, uow: UnitOfWork, company_id: UUID, account_id: UUID) -> ColumnElement[bool]:
        """سندی که سطری در این حساب یا، اگر حساب گروه است، در یکی از زیرحساب‌هایش دارد.

        شناسه‌ها جدا خوانده می‌شوند تا برنامه‌ریز از شمار سطرهای همان حساب‌ها خبر داشته باشد.
        """
        tree = select(_A.id).where(_A.company_id == company_id, _A.id == account_id).cte("account_tree", recursive=True)
        child = ACCOUNT.alias("child")
        tree = tree.union_all(select(child.c.id).join(tree, child.c.parent_id == tree.c.id))
        accounts = list(await uow.session.scalars(select(tree.c.id)))
        return self._with_line(company_id, _VL.account_id.in_(accounts)) if accounts else false()

    async def with_dimension(self, uow: UnitOfWork, company_id: UUID, value_id: UUID) -> ColumnElement[bool]:
        """سندی که سطری با این تفصیلی یا با مقداری دارد که در آن ادغام شده است."""
        family = select(_DV.id, _DV.slot).where(or_(_DV.id == value_id, _DV.merged_into_id == value_id))
        rows = (await uow.session.execute(family)).all()
        if not rows:
            return false()
        slot = _VL[DIMS[rows[0].slot - 1]]
        return self._with_line(company_id, slot.in_([row.id for row in rows]))

    @staticmethod
    def _with_line(company_id: UUID, condition: ColumnElement[bool]) -> ColumnElement[bool]:
        return _V.id.in_(select(_VL.voucher_id).where(_VL.company_id == company_id, condition))

    # ------------------------------------------------------------ یک سند

    async def journal(self, uow: UnitOfWork, journal_id: UUID) -> RowMapping | None:
        """سند با شمارهٔ سند برگشت یا ابطالش."""
        mirror = JOURNAL.alias("mirror")
        reversal = (
            select(mirror.c.id)
            .where(mirror.c.reversal_of_journal_id == _J.id, mirror.c.status != "voided")
            .scalar_subquery()
        )
        void = select(mirror.c.id).where(mirror.c.void_of_journal_id == _J.id).scalar_subquery()
        stmt = select(JOURNAL, reversal.label("reversed_by_journal_id"), void.label("voided_by_journal_id")).where(
            _J.id == journal_id
        )
        return (await uow.session.execute(stmt)).mappings().one_or_none()

    async def branches(self, uow: UnitOfWork, voucher_id: UUID) -> set[UUID | None]:
        """شعبه‌های مؤثر سند یا پیش‌نویس: شعبهٔ سرسند و هر شعبه‌ای که سطری نام برده است."""
        header = select(_V.branch_id).where(_V.id == voucher_id)
        lines = select(_VL.branch_id).where(_VL.voucher_id == voucher_id, _VL.branch_id.is_not(None))
        return set((await uow.session.scalars(union_all(header, lines))).all())

    async def ids_of_source(
        self, uow: UnitOfWork, company_id: UUID, module: str, doc_type: str, doc_id: UUID
    ) -> list[UUID]:
        """سندهای یک سند مبدأ، سند برگشت و ابطالشان هم، به ترتیب ثبت."""
        own = select(_J.id).where(
            _J.company_id == company_id,
            _J.source_module == module,
            _J.source_doc_type == doc_type,
            _J.source_doc_id == doc_id,
        )
        mirrors = select(_J.id).where(or_(_J.reversal_of_journal_id.in_(own), _J.void_of_journal_id.in_(own)))
        stmt = select(_J.id).where(or_(_J.id.in_(own), _J.id.in_(mirrors))).order_by(_J.posted_at, _J.id)
        return list(await uow.session.scalars(stmt))

    async def rows(self, uow: UnitOfWork, voucher_ids: Collection[UUID]) -> dict[UUID, RowMapping]:
        stmt = select(VOUCHERS).where(_V.id.in_(voucher_ids))
        return {row["id"]: row for row in (await uow.session.execute(stmt)).mappings()}

    # ------------------------------------------------------------ سطرها

    @staticmethod
    def journal_lines(journal_id: UUID) -> Select[Any]:
        return (
            select(
                _L.id,
                *(_L[name] for name in _SHOWN),
                _L.line_kind,
                _L.is_memo,
                _L.posting_key,
                _L.source_line_ref,
                _A.code.label("account_code"),
                _A.name.label("account_name"),
                _RT.code.label("rate_type"),
            )
            .select_from(
                JOURNAL_LINE.join(ACCOUNT, _A.id == _L.account_id).outerjoin(RATE_TYPE, _RT.id == _L.rate_type_id)
            )
            .where(_L.journal_id == journal_id)
        )

    @staticmethod
    def draft_lines(draft_id: UUID) -> Select[Any]:
        return (
            select(
                _DL.id,
                *(_DL[name] for name in _SHOWN),
                literal("normal").label("line_kind"),
                func.coalesce(_A.account_type == "memo", False).label("is_memo"),
                _none(Text, "posting_key"),
                _none(Text, "source_line_ref"),
                _A.code.label("account_code"),
                _A.name.label("account_name"),
                _RT.code.label("rate_type"),
            )
            .select_from(
                JOURNAL_DRAFT_LINE.outerjoin(ACCOUNT, _A.id == _DL.account_id).outerjoin(
                    RATE_TYPE, _RT.id == _DL.rate_type_id
                )
            )
            .where(_DL.draft_id == draft_id)
        )

    async def dimensions(self, uow: UnitOfWork, value_ids: Collection[UUID]) -> dict[UUID, RowMapping]:
        """نام و نوع تفصیلی‌ها برای نمایش سطر."""
        if not value_ids:
            return {}
        stmt = (
            select(_DV.id, _DT.code.label("type_code"), _DV.code, _DV.name)
            .select_from(DIMENSION_VALUE.join(DIMENSION_TYPE, _DT.id == _DV.dimension_type_id))
            .where(_DV.id.in_(value_ids))
        )
        return {row["id"]: row for row in (await uow.session.execute(stmt)).mappings()}

    # ------------------------------------------------------------ بررسی

    async def mark_reviewed(self, uow: UnitOfWork, journal_id: UUID, reviewer: UUID) -> None:
        """فقط سند موقت بررسی‌نشده؛ فراخوان ردیف را قفل کرده است."""
        stmt = (
            update(JOURNAL)
            .where(_J.id == journal_id, _J.status == "temporary", _J.reviewed_at.is_(None))
            .values(reviewed_at=func.now(), reviewed_by=reviewer)
        )
        await uow.session.execute(stmt)
