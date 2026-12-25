"""ورود گروهی پیش‌نویس سند از فایل اکسل یا CSV (۰۳ §۷؛ INV-LED-41).

فایل یا به‌تمامی پیش‌نویس می‌شود یا هیچ: با یک ردیف نادرست، نتیجه فهرست ایرادها با شمارهٔ ردیف و نام ستون است. هیچ سندی در
دفتر نمی‌نشیند؛ هر پیش‌نویس مثل بقیه ارسال و اگر لازم باشد تأیید می‌شود. واحد مبلغ را همیشه کاربر می‌گوید و در پیش‌نویس
می‌ماند.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Final, Literal, Self
from uuid import UUID

from pydantic import Field, StrictInt, TypeAdapter, ValidationError
from sqlalchemy import RowMapping

from hesabketab.contracts.dto import Dto
from hesabketab.core.api import AttachmentService, DownloadTicket, actor_id
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.authorizer import ScopeRef, current_authorizer
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.money import Amount, AmountUnit, AmountUnitConverter, MoneyError, Qty, Rate
from hesabketab.ledger.api.access import audited, forbid_assistant_actor
from hesabketab.ledger.api.journal_access import JOURNAL_CREATE, permit_voucher
from hesabketab.ledger.domain.journal_import import (
    ACCOUNT,
    BRANCH,
    CREDIT,
    CURRENCY,
    DEBIT,
    QUANTITY,
    RATE,
    Columns,
    Faults,
    ImportedLine,
    ImportedVoucher,
    RowProblem,
)
from hesabketab.ledger.domain.posting import fits_amount, has_precision
from hesabketab.ledger.infra.company import base_currency_of, minor_units_of
from hesabketab.ledger.infra.drafts import CodeRepository, DraftRepository
from hesabketab.ledger.infra.tables_posting import DIMS
from hesabketab.rules.api import evaluator_for

__all__ = ["DraftImportService", "ImportDraftsIn", "ImportFile", "ImportRequest", "ImportResult"]

_OWN: Final = "ledger"
_REDENOMINATION: Final = "currency.redenomination.factor"
_AMOUNT: Final[TypeAdapter[Decimal]] = TypeAdapter(Amount)
_RATE: Final[TypeAdapter[Decimal]] = TypeAdapter(Rate)
_QTY: Final[TypeAdapter[Decimal]] = TypeAdapter(Qty)


class ImportDraftsIn(Dto):
    company_id: UUID
    attachment_id: UUID = Field(description="An uploaded Excel or CSV file that passed the scan.")
    amount_unit: AmountUnit = Field(
        description="What the amounts of the file are written in: rial, toman or new rial. It is never guessed."
    )


class ImportFile(Dto):
    """جای فایل در مخزن. اجازهٔ خواندنش هنگام درخواست سنجیده شده است؛ کار پس‌زمینه کاربر ندارد."""

    attachment_id: UUID
    object_key: str
    key_ref: str = Field(repr=False)
    file_name: str = Field(repr=False)
    content_type: str
    size: StrictInt

    @classmethod
    def of(cls, ticket: DownloadTicket) -> Self:
        return cls(**{name: getattr(ticket, name) for name in cls.model_fields})

    def ticket(self, tenant_id: UUID) -> DownloadTicket:
        return DownloadTicket(tenant_id=tenant_id, **self.model_dump())


class ImportRequest(Dto):
    """بار کار پس‌زمینه."""

    company_id: UUID
    amount_unit: AmountUnit
    requested_by: UUID
    # شعبه‌هایی که درخواست‌کننده در آن‌ها سند می‌سازد؛ None یعنی همهٔ شرکت، با سند بی‌شعبه
    branch_ids: list[UUID] | None
    file: ImportFile


class ImportResult(Dto):
    """نتیجهٔ کار؛ همان `result` کار پس‌زمینه است."""

    outcome: Literal["imported", "rejected"]
    drafts: StrictInt = Field(description="Number of drafts made; zero when the file was rejected.")
    lines: StrictInt
    problem_count: StrictInt
    problems: list[RowProblem] = Field(description="The first 200 problems, with their row and column.")


@dataclass(frozen=True, slots=True)
class _Books:
    """آنچه کدهای فایل به آن می‌رسند."""

    base_currency: str
    accounts: Mapping[str, RowMapping]
    branches: Mapping[str, UUID]
    values: Mapping[tuple[str, str], RowMapping]
    minor_units: Mapping[str, int | None]
    factors: Mapping[date, Decimal | None]


class DraftImportService:
    def __init__(self) -> None:
        self._codes = CodeRepository()
        self._drafts = DraftRepository()

    async def accept(self, uow: UnitOfWork, cmd: ImportDraftsIn) -> ImportRequest:
        """سنجش درخواست کاربر: مجوز ساخت سند، دیدن فایل، و واحد مبلغی که با ارز پایهٔ شرکت می‌خواند."""
        forbid_assistant_actor(uow)
        branch_ids = await self._creatable_branches(uow, cmd.company_id)
        ticket = await AttachmentService().open(uow, cmd.attachment_id)
        base = await base_currency_of(uow, cmd.company_id)
        if base != "IRR":  # تومان و ریال فقط برای ارز پایهٔ ریال معنی دارند
            raise _no_unit(cmd.amount_unit)
        request = ImportRequest(
            company_id=cmd.company_id,
            amount_unit=cmd.amount_unit,
            requested_by=actor_id(uow),
            branch_ids=branch_ids,
            file=ImportFile.of(ticket),
        )
        audited(
            uow,
            "ledger.journal_draft.import_requested",
            None,
            cmd.company_id,
            attachment_id=cmd.attachment_id,
            amount_unit=cmd.amount_unit,
        )
        return request

    async def dimension_names(self, uow: UnitOfWork) -> dict[str, str]:
        return await self._codes.dimension_names(uow)

    async def store(
        self,
        uow: UnitOfWork,
        request: ImportRequest,
        columns: Columns | None,
        vouchers: Sequence[ImportedVoucher],
        faults: Faults,
    ) -> ImportResult:
        """کدها را به رکورد می‌رساند و، اگر هیچ ایرادی نماند، همهٔ پیش‌نویس‌ها را در همین تراکنش می‌سازد."""
        drafts: list[dict[str, Any]] = []
        lines: list[dict[str, Any]] = []
        if columns is not None and not faults.count:
            books = await self._books(uow, request, vouchers)
            for voucher in vouchers:
                reader = _VoucherRows(request, columns, books, faults)
                drafts.append(reader.draft(voucher))
                lines += reader.lines(voucher, drafts[-1]["id"])
        if faults.count:
            return _result(faults)
        await self._drafts.insert(uow, drafts)
        await self._drafts.insert_lines(uow, lines)
        audited(
            uow,
            "ledger.journal_draft.imported",
            None,
            request.company_id,
            requested_by=request.requested_by,
            attachment_id=request.file.attachment_id,
            amount_unit=request.amount_unit,
            drafts=len(drafts),
            lines=len(lines),
        )
        return _result(faults, drafts=len(drafts), lines=len(lines))

    @staticmethod
    async def _creatable_branches(uow: UnitOfWork, company_id: UUID) -> list[UUID] | None:
        """None: همهٔ شرکت. فهرست: کاربری که فقط در این شعبه‌ها سند می‌سازد."""
        scope = await current_authorizer().scope_filter(uow, JOURNAL_CREATE)
        if scope.allows(ScopeRef(company_id=company_id)):
            await permit_voucher(uow, JOURNAL_CREATE, company_id, {None: "/company_id"})
            return None
        branches: set[UUID] = set()
        for grant in scope.grants:
            others = grant.keys() - {"company_id", "branch_id"}
            if company_id in grant.get("company_id", {company_id}) and not others:
                branches |= grant.get("branch_id", frozenset())
        if not branches or await base_currency_of(uow, company_id) is None:
            await permit_voucher(uow, JOURNAL_CREATE, company_id, {None: "/company_id"})  # ۴۰۳ یا ۴۰۴
        return sorted(branches)

    async def _books(self, uow: UnitOfWork, request: ImportRequest, vouchers: Sequence[ImportedVoucher]) -> _Books:
        lines = [line for voucher in vouchers for line in voucher.lines]
        company_id = request.company_id
        base = await base_currency_of(uow, company_id)
        if base is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        branches = {voucher.branch for voucher in vouchers if voucher.branch is not None}
        values = {(kind, code) for line in lines for kind, code in line.dimensions.items()}
        currencies = {base, *(line.currency for line in lines if line.currency is not None)}
        days = {voucher.on for voucher in vouchers} if request.amount_unit == "IRR_NEW" else set()
        return _Books(
            base_currency=base,
            accounts=await self._codes.accounts(uow, company_id, {line.account for line in lines}),
            branches=await self._codes.branches(uow, company_id, branches) if branches else {},
            values=await self._codes.dimension_values(uow, company_id, values) if values else {},
            minor_units=await minor_units_of(uow, currencies),
            factors=await _factors(uow, days),
        )


async def _factors(uow: UnitOfWork, days: Collection[date]) -> dict[date, Decimal | None]:
    """ضریب ریال جدید در هر روز؛ تا وقتی رسماً معین نشده، هیچ عددی جای آن نمی‌نشیند. همهٔ روزها یک بار خوانده می‌شود."""
    evaluator = evaluator_for(uow)
    factors: dict[date, Decimal | None] = {}
    for day in days:
        try:
            found = await evaluator.statutory(_REDENOMINATION, day)
        except ProblemError as exc:
            if exc.code is not ErrorCode.RULES_PARAMETER_UNAVAILABLE:
                raise
            factors[day] = None
        else:
            factors[day] = Decimal(found.value["v"])
    return factors


class _VoucherRows:
    """ردیف‌های جدول برای یک سند؛ هر ایراد با ردیف و ستون فایل ثبت می‌شود."""

    def __init__(self, request: ImportRequest, columns: Columns, books: _Books, faults: Faults) -> None:
        self._request = request
        self._columns = columns
        self._books = books
        self._faults = faults

    def draft(self, voucher: ImportedVoucher) -> dict[str, Any]:
        return {
            "id": uuid7(),
            "company_id": self._request.company_id,
            "branch_id": self._branch(voucher),
            "journal_date": voucher.on,
            "journal_type": "manual",
            "description": voucher.description or "",
            "input_amount_unit": self._request.amount_unit,
            "legacy_ref": voucher.number,  # شمارهٔ سند در فایل؛ شمارهٔ عطف را خود دفتر می‌دهد
            "created_via": "import",
            "created_by": self._request.requested_by,
        }

    def lines(self, voucher: ImportedVoucher, draft_id: UUID) -> list[dict[str, Any]]:
        return [self._line(voucher, draft_id, i, line) for i, line in enumerate(voucher.lines, start=1)]

    def _fail(self, row: int, name: str, code: ErrorCode, **params: Any) -> None:
        self._faults.add(row, self._columns.title(name), code, **params)

    def _branch(self, voucher: ImportedVoucher) -> UUID | None:
        allowed = self._request.branch_ids
        if voucher.branch is None:
            if allowed is not None:  # سند بی‌شعبه مال همهٔ شرکت است
                self._fail(voucher.row, BRANCH, ErrorCode.VALIDATION_MISSING)
            return None
        branch_id = self._books.branches.get(voucher.branch)
        if branch_id is None:
            self._fail(voucher.row, BRANCH, ErrorCode.REFERENCE_NOT_FOUND)
        elif allowed is not None and branch_id not in allowed:
            self._fail(voucher.row, BRANCH, ErrorCode.AUTH_FORBIDDEN)
        return branch_id

    def _line(self, voucher: ImportedVoucher, draft_id: UUID, number: int, line: ImportedLine) -> dict[str, Any]:
        base = self._books.base_currency
        currency = None if line.currency == base else line.currency
        return {
            "id": uuid7(),
            "draft_id": draft_id,
            "line_no": number,
            "company_id": self._request.company_id,
            "account_id": self._account(line),
            "currency": currency,
            "exchange_rate": self._rate(voucher, line, currency),
            "debit_txn": self._amount(voucher, line, DEBIT, line.debit, currency),
            "credit_txn": self._amount(voucher, line, CREDIT, line.credit, currency),
            "quantity": self._fitting(line, QUANTITY, line.quantity, _QTY),
            "description": line.description,
            **self._dimensions(line),
        }

    def _account(self, line: ImportedLine) -> UUID | None:
        account = self._books.accounts.get(line.account)
        if account is None:
            self._fail(line.row, ACCOUNT, ErrorCode.REFERENCE_NOT_FOUND)
            return None
        policy, modules = account["posting_policy"], account["allowed_source_modules"]
        if account["kind"] != "posting" or not account["is_active"]:
            self._fail(line.row, ACCOUNT, ErrorCode.LEDGER_ACCOUNT_NOT_POSTABLE, account=line.account)
        elif policy == "system_only" or (policy == "subledger_only" and _OWN not in modules):
            self._fail(line.row, ACCOUNT, ErrorCode.LEDGER_ACCOUNT_CONTROL_ONLY, account=line.account)
        account_id: UUID = account["id"]
        return account_id

    def _dimensions(self, line: ImportedLine) -> dict[str, UUID | None]:
        slots: dict[str, UUID | None] = dict.fromkeys(DIMS)
        for kind, code in line.dimensions.items():
            title = self._columns.titles[self._columns.dimensions[kind]]
            value = self._books.values.get((kind, code))
            if value is None:
                self._faults.add(line.row, title, ErrorCode.REFERENCE_NOT_FOUND)
                continue
            slot = value["slot"]
            reason = "group" if value["is_group"] else None if value["is_active"] else "inactive"
            if slots[DIMS[slot - 1]] is not None:
                reason = "slot_taken"
            if reason is not None:
                self._faults.add(line.row, title, ErrorCode.LEDGER_DIMENSION_INVALID, slot=slot, reason=reason)
            slots[DIMS[slot - 1]] = value["id"]
        return slots

    def _amount(
        self, voucher: ImportedVoucher, line: ImportedLine, name: str, value: Decimal, currency: str | None
    ) -> Decimal:
        """مبلغ به ارز سطر. واحد فایل فقط برای مبلغ ریالی است؛ مبلغ ارزی به همان ارز نوشته شده است."""
        minor = self._books.minor_units[currency or self._books.base_currency]
        if minor is None:
            if value:
                self._fail(line.row, CURRENCY, ErrorCode.REFERENCE_NOT_FOUND)
            return value
        amount = value if currency is not None else self._in_base(voucher, line, name, value)
        reason = None
        if not fits_amount(amount):  # پیش از سنجش رقم اعشار: عدد خیلی بلند در دقت محاسبه جا نمی‌شود
            reason = "too_large"
        elif not has_precision(amount, minor):
            reason = "precision"
        if reason is not None:
            code = ErrorCode.LEDGER_JOURNAL_LINE_AMOUNT_INVALID
            self._fail(line.row, name, code, line=line.row, reason=reason)
            return value
        fitting = self._fitting(line, name, amount, _AMOUNT)
        return value if fitting is None else fitting

    def _rate(self, voucher: ImportedVoucher, line: ImportedLine, currency: str | None) -> Decimal | None:
        """نرخ هم به همان واحد مبلغ فایل است: «دلار ۶۰٬۰۰۰» در فایل تومانی یعنی ۶۰۰٬۰۰۰ ریال."""
        if line.rate is None:
            return None
        if currency is None:  # نرخ بی ارز: یا ستون ارز جا مانده یا نرخ اضافی است
            self._fail(line.row, RATE, ErrorCode.VALIDATION_INVALID)
            return None
        return self._fitting(line, RATE, self._in_base(voucher, line, RATE, line.rate), _RATE)

    def _in_base(self, voucher: ImportedVoucher, line: ImportedLine, name: str, value: Decimal) -> Decimal:
        unit = self._request.amount_unit
        factor = self._books.factors.get(voucher.on)
        try:
            return AmountUnitConverter().to_currency(value, unit, self._books.base_currency, factor)
        except MoneyError:
            self._fail(line.row, name, ErrorCode.LEDGER_IMPORT_UNIT_NOT_AVAILABLE, unit=unit)
            return value

    def _fitting(
        self, line: ImportedLine, name: str, value: Decimal | None, kind: TypeAdapter[Decimal]
    ) -> Decimal | None:
        """مقداری که در ستونش جا می‌شود؛ رقم اعشار بیش از گنجایش گرد نمی‌شود و ایراد می‌گیرد."""
        if value is None:
            return None
        try:
            return kind.validate_python(value)
        except ValidationError:
            self._fail(line.row, name, ErrorCode.VALIDATION_INVALID)
            return None


def _result(faults: Faults, *, drafts: int = 0, lines: int = 0) -> ImportResult:
    return ImportResult(
        outcome="rejected" if faults.count else "imported",
        drafts=drafts,
        lines=lines,
        problem_count=faults.count,
        problems=faults.items,
    )


def _no_unit(unit: AmountUnit) -> ProblemError:
    return ProblemError(ErrorCode.LEDGER_IMPORT_UNIT_NOT_AVAILABLE, params={"unit": unit})
