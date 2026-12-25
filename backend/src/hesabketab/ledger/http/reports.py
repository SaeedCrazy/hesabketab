"""گزارش‌ها و صورت‌های مالی (۰۳ §۶). هر پاسخ `basis` دارد: لحظهٔ داده، بازه، شرکت، ارز
و هر شرطی که معنی عددها را عوض می‌کند.

همه در یک تراکنش REPORT با REPEATABLE READ خوانده می‌شوند (INV-RPT-01)، پس جمع بالای صفحه و سطرهای پایین آن هرگز از دو
لحظهٔ جدا نیستند.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Final, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BeforeValidator

from hesabketab.kernel.context import Isolation, TxMode
from hesabketab.kernel.http.etag import IfMatch
from hesabketab.kernel.http.route import Idem, Uow, hk_route
from hesabketab.kernel.ratelimit import RateClass
from hesabketab.ledger.api.access import MAPPING_MANAGE, MAPPING_READ, permit
from hesabketab.ledger.api.account_ledger import AccountLedger, AccountLedgerAsk, AccountLedgerQuery
from hesabketab.ledger.api.books import BookQuery, GeneralLedgerBook, JournalBook
from hesabketab.ledger.api.reporting import PageRequest, ReportRange
from hesabketab.ledger.api.statements import (
    ControlReconciliation,
    PlacementsIn,
    PlacementsOut,
    Statement,
    StatementService,
    StatementTemplate,
)
from hesabketab.ledger.api.trial_balance import (
    AbnormalBalances,
    BalanceQuery,
    Breakdown,
    TrialBalance,
    TrialBalanceAsk,
    TrialBalanceQuery,
)
from hesabketab.ledger.http.report_params import IdList, ids_of, int_or_text, paged, ranged
from hesabketab.ledger.infra.balances import REPORT_READ
from hesabketab.ledger.infra.company import CompanyLock

__all__ = ["router"]

router = APIRouter(tags=["ledger"])
_trial = TrialBalanceQuery()
_cards = AccountLedgerQuery()
_books = BookQuery()
_balances = BalanceQuery()
_statements = StatementService()

RANGE: Final = ranged(closing=False)
CARD_RANGE: Final = ranged(closing=True)
CARD_PAGE: Final = paged(date, int, int, int, int, two_way=True)
JOURNAL_PAGE: Final = paged(date, int, int, int)
BOOK_PAGE: Final = paged(date, int, int, UUID)
Columns = Annotated[Literal[2, 4, 6, 8], BeforeValidator(int_or_text), Query()]
Level = Annotated[int | None, Query(ge=1, le=10, description="Chart level. Default: the accounts that take vouchers.")]
Currency = Annotated[str | None, Query(pattern="^[A-Z]{3}$", description="Only lines in this currency.")]
TemplateCode = Annotated[str, Path(max_length=64)]
Version = Annotated[int | None, Query(ge=1, description="Default: the latest published version.")]


@router.get("/ledger/reports/trial-balance", operation_id="ledger_report_trial_balance")
@hk_route(permission=REPORT_READ, tx=TxMode.REPORT, isolation=Isolation.REPEATABLE_READ, rate_class=RateClass.REPORT)
async def trial_balance(
    uow: Uow,
    asked: Annotated[ReportRange, Depends(RANGE)],
    columns: Columns = 4,
    level: Level = None,
    opening_as: Annotated[
        Literal["net", "gross"], Query(description="Opening columns as a balance or as turnover before `from`.")
    ] = "net",
    breakdown: Annotated[Breakdown, Query(description="A row for each value of this kind under an account.")] = "none",
    dimension_type_id: Annotated[UUID | None, Query(description="With `breakdown=dimension`.")] = None,
    account_id: IdList = None,
    dimension_value_id: IdList = None,
    branch_id: IdList = None,
    currency: Currency = None,
) -> TrialBalance:
    """Trial balance with 2, 4, 6 or 8 columns. A group account in `account_id` means every account below it."""
    return await _trial.get(
        uow,
        TrialBalanceAsk(
            range=asked,
            columns=columns,
            level=level,
            opening_as=opening_as,
            breakdown=breakdown,
            dimension_type_id=dimension_type_id,
            accounts=ids_of("account_id", account_id),
            dimensions=ids_of("dimension_value_id", dimension_value_id),
            branches=ids_of("branch_id", branch_id),
            currency=currency,
        ),
    )


@router.get("/ledger/reports/account-ledger", operation_id="ledger_report_account_ledger")
@hk_route(permission=REPORT_READ, tx=TxMode.REPORT, isolation=Isolation.REPEATABLE_READ, rate_class=RateClass.REPORT)
async def account_ledger(
    uow: Uow,
    asked: Annotated[ReportRange, Depends(CARD_RANGE)],
    page: Annotated[PageRequest, Depends(CARD_PAGE)],
    account_id: IdList = None,
    dimension_value_id: IdList = None,
    branch_id: IdList = None,
    currency: Currency = None,
) -> AccountLedger:
    """Lines of an account, of a detail such as a party, or of both, with the balance after each line.

    Values merged into the asked one are included. Go both ways with the two cursors of `page`.
    """
    ask = AccountLedgerAsk(
        range=asked,
        accounts=ids_of("account_id", account_id),
        dimensions=ids_of("dimension_value_id", dimension_value_id),
        branches=ids_of("branch_id", branch_id),
        currency=currency,
    )
    return await _cards.get(uow, ask, page)


@router.get("/ledger/reports/journal-book", operation_id="ledger_report_journal_book")
@hk_route(permission=REPORT_READ, tx=TxMode.REPORT, isolation=Isolation.REPEATABLE_READ, rate_class=RateClass.REPORT)
async def journal_book(
    uow: Uow,
    asked: Annotated[ReportRange, Depends(CARD_RANGE)],
    page: Annotated[PageRequest, Depends(JOURNAL_PAGE)],
    kind: Annotated[
        Literal["legal", "operational"],
        Query(description="`legal`: permanent vouchers in the order of their numbers."),
    ] = "legal",
    level: Annotated[int | None, Query(ge=1, le=10, description="Only with `kind=operational`.")] = None,
) -> JournalBook:
    """Journal book. The statutory one adds lines up at the book level of the company; permanent vouchers only."""
    return await _books.journal(uow, asked, page, legal=kind == "legal", level=level)


@router.get("/ledger/reports/general-ledger-book", operation_id="ledger_report_general_ledger_book")
@hk_route(permission=REPORT_READ, tx=TxMode.REPORT, isolation=Isolation.REPEATABLE_READ, rate_class=RateClass.REPORT)
async def general_ledger_book(
    uow: Uow,
    asked: Annotated[ReportRange, Depends(CARD_RANGE)],
    page: Annotated[PageRequest, Depends(BOOK_PAGE)],
    account_id: Annotated[UUID | None, Query(description="Only the book account of this account.")] = None,
) -> GeneralLedgerBook:
    """Statutory general ledger book: permanent vouchers under each book account, with the running balance."""
    return await _books.general_ledger(uow, asked, page, account_id=account_id)


@router.get("/ledger/reports/statements", operation_id="ledger_report_statement_list")
@hk_route(permission=REPORT_READ, tx=TxMode.READ)
async def statement_templates(uow: Uow) -> list[StatementTemplate]:
    """Published statements, each in its latest version."""
    return await _statements.templates(uow)


@router.get("/ledger/reports/statements/{template_code}", operation_id="ledger_report_statement_get")
@hk_route(permission=REPORT_READ, tx=TxMode.REPORT, isolation=Isolation.REPEATABLE_READ, rate_class=RateClass.REPORT)
async def statement(
    uow: Uow,
    template_code: TemplateCode,
    asked: Annotated[ReportRange, Depends(RANGE)],
    version: Version = None,
    comparative: Annotated[bool, Query(description="Add the column of the previous year.")] = True,
    with_accounts: Annotated[bool, Query(description="List the accounts of each row.")] = False,
) -> Statement:
    """A financial statement. Look at `checks` and `unplaced` first: a difference there makes the statement wrong."""
    return await _statements.evaluate(
        uow, template_code, asked, version=version, comparative=comparative, with_accounts=with_accounts
    )


@router.get("/ledger/reports/control-reconciliation", operation_id="ledger_report_control_reconciliation")
@hk_route(permission=REPORT_READ, tx=TxMode.REPORT, isolation=Isolation.REPEATABLE_READ, rate_class=RateClass.REPORT)
async def control_reconciliation(uow: Uow, asked: Annotated[ReportRange, Depends(RANGE)]) -> ControlReconciliation:
    """Each control account next to the details that another part of the program keeps for it, as of `to`."""
    return await _statements.reconcile(uow, asked)


@router.get("/ledger/reports/abnormal-balances", operation_id="ledger_report_abnormal_balances")
@hk_route(permission=REPORT_READ, tx=TxMode.REPORT, isolation=Isolation.REPEATABLE_READ, rate_class=RateClass.REPORT)
async def abnormal_balances(uow: Uow, asked: Annotated[ReportRange, Depends(RANGE)]) -> AbnormalBalances:
    """Accounts whose balance is on the wrong side, such as a cash account with a credit balance."""
    return await _balances.abnormal(uow, asked)


# ---------------------------------------------------------------- جای حساب در صورت مالی


@router.get("/ledger/companies/{id}/report-account-map", operation_id="ledger_report_account_map_get")
@hk_route(permission=MAPPING_READ, tx=TxMode.READ)
async def get_placements(
    uow: Uow,
    id: UUID,
    template_code: Annotated[str, Query(max_length=64)],
    template_version: Version = None,
) -> PlacementsOut:
    """Accounts that the company has placed in a statement row by hand, and accounts that still have no row."""
    await permit(uow, MAPPING_READ, id)
    return await _statements.placements(uow, id, template_code, template_version)


@router.put("/ledger/companies/{id}/report-account-map", operation_id="ledger_report_account_map_set")
@hk_route(permission=MAPPING_MANAGE, tx=TxMode.WRITE, idempotency=Idem.OPTIONAL)
async def set_placements(uow: Uow, id: UUID, body: PlacementsIn, expected_version: IfMatch) -> PlacementsOut:
    """Replace the placements of one template. A placement by hand wins over the tags of the account."""
    await permit(uow, MAPPING_MANAGE, id, CompanyLock.MAPPING)
    return await _statements.place(uow, id, body, expected_version)
