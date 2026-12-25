"""مسیرهای سند (۰۳ §۶): فهرست، پیش‌نویس، ارسال، بررسی، ابطال، برگشت، رونوشت و ورود گروهی.

سند ماژول‌ها از این‌جا ساخته نمی‌شود: هیچ مسیری `PostingRequest` نمی‌پذیرد، پس هیچ درخواستی از کنار تأیید سند دستی
نمی‌گذرد.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status

from hesabketab.core.api import JobOut, JobService
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.http.etag import IfMatch
from hesabketab.kernel.http.listing import ListRequest
from hesabketab.kernel.http.page import Page
from hesabketab.kernel.http.route import Idem, Uow, hk_route
from hesabketab.kernel.ratelimit import RateClass
from hesabketab.ledger.api.drafts import (
    DraftCopy,
    DraftCreate,
    DraftUpdate,
    DraftValidation,
    JournalReverseIn,
    JournalVoidIn,
    ManualJournalService,
    SubmitOut,
)
from hesabketab.ledger.api.journal_access import (
    JOURNAL_CREATE,
    JOURNAL_POST,
    JOURNAL_READ,
    JOURNAL_REVERSE,
    JOURNAL_REVIEW,
    JOURNAL_VOID,
)
from hesabketab.ledger.api.journal_import import ImportDraftsIn
from hesabketab.ledger.api.journals import JOURNALS, LINES, JournalLineOut, JournalOut, JournalQuery, JournalRow
from hesabketab.ledger.api.posting import PostingResult
from hesabketab.ledger.jobs.journal_import import import_drafts

__all__ = ["router"]

router = APIRouter(tags=["ledger"])
_manual = ManualJournalService()
_query = JournalQuery()
_jobs = JobService()


def _located(response: Response, journal_id: UUID) -> None:
    response.headers["Location"] = f"/api/v1/ledger/journals/{journal_id}"


# ---------------------------------------------------------------- خواندن


@router.get("/ledger/journals", operation_id="ledger_journal_list")
@hk_route(permission=JOURNAL_READ, tx=TxMode.READ)
async def list_journals(
    uow: Uow,
    company_id: Annotated[UUID, Query()],
    req: Annotated[ListRequest, Depends(JOURNALS.request)],
    account_id: Annotated[UUID | None, Query(description="A group account means every account below it.")] = None,
    dimension_value_id: Annotated[UUID | None, Query(description="Values merged into it are included.")] = None,
) -> Page[JournalRow]:
    """Vouchers and drafts of a company, newest date first. A voucher with a line outside your branches is not shown."""
    return await _query.list(uow, company_id, req, account_id=account_id, dimension_value_id=dimension_value_id)


@router.get("/ledger/journals/{id}", operation_id="ledger_journal_get")
@hk_route(permission=JOURNAL_READ, tx=TxMode.READ)
async def get_journal(uow: Uow, id: UUID) -> JournalOut:
    """A draft or a voucher with its lines. A posted draft keeps its id."""
    return await _query.get(uow, id)


@router.get("/ledger/journals/{id}/lines", operation_id="ledger_journal_line_list")
@hk_route(permission=JOURNAL_READ, tx=TxMode.READ)
async def list_lines(uow: Uow, id: UUID, req: Annotated[ListRequest, Depends(LINES.request)]) -> Page[JournalLineOut]:
    """Lines of a posted voucher, page by page, for vouchers longer than one answer."""
    return await _query.lines(uow, id, req)


# ---------------------------------------------------------------- پیش‌نویس


@router.post("/ledger/journals", operation_id="ledger_journal_create", status_code=status.HTTP_201_CREATED)
@hk_route(permission=JOURNAL_CREATE, tx=TxMode.WRITE, idempotency=Idem.REQUIRED)
async def create_draft(uow: Uow, body: DraftCreate, response: Response) -> JournalOut:
    """Make a draft. It may be unbalanced or unfinished; nothing is in the ledger until it is submitted."""
    draft = await _manual.create_draft(uow, body)
    _located(response, draft.id)
    return draft


@router.post("/ledger/journals/validate", operation_id="ledger_journal_validate")
@hk_route(permission=JOURNAL_CREATE, tx=TxMode.READ)
async def validate_draft(uow: Uow, body: DraftCreate) -> DraftValidation:
    """Every problem that submitting this voucher would meet, with its place in the body. Nothing is written."""
    return DraftValidation(problems=await _manual.validate(uow, body))


@router.post("/ledger/journals/import", operation_id="ledger_journal_import", status_code=status.HTTP_202_ACCEPTED)
@hk_route(permission=JOURNAL_CREATE, tx=TxMode.WRITE, idempotency=Idem.REQUIRED, rate_class=RateClass.BULK)
async def import_journals(uow: Uow, body: ImportDraftsIn, response: Response) -> JobOut:
    """Make drafts from an Excel or CSV file: all of them or, when a row is wrong, none.

    The `result` of the job has `outcome` (`imported` or `rejected`), `drafts`, `lines`, `problem_count` and `problems`
    with `row`, `column` and `code`.
    """
    job = await _jobs.get(uow, await import_drafts(uow, body))
    response.headers["Location"] = f"/api/v1/core/jobs/{job.id}"
    return job


@router.put("/ledger/journals/{id}", operation_id="ledger_journal_update")
@hk_route(permission=JOURNAL_CREATE, tx=TxMode.WRITE, idempotency=Idem.OPTIONAL)
async def update_draft(uow: Uow, id: UUID, body: DraftUpdate, row_version: IfMatch) -> JournalOut:
    """Replace a draft. An open approval request is withdrawn and an earlier approval no longer counts."""
    return await _manual.update_draft(uow, id, body, row_version)


@router.delete("/ledger/journals/{id}", operation_id="ledger_journal_delete", status_code=status.HTTP_204_NO_CONTENT)
@hk_route(permission=JOURNAL_CREATE, tx=TxMode.WRITE, idempotency=Idem.OPTIONAL)
async def delete_draft(uow: Uow, id: UUID, row_version: IfMatch) -> None:
    """Discard a draft. A posted voucher is never deleted: void or reverse it."""
    await _manual.discard_draft(uow, id, row_version)


@router.post("/ledger/journals/{id}/submit", operation_id="ledger_journal_submit")
@hk_route(permission=JOURNAL_POST, tx=TxMode.WRITE, idempotency=Idem.REQUIRED, money_moving=True)
async def submit_draft(uow: Uow, id: UUID, row_version: IfMatch) -> SubmitOut:
    """Post a draft as a temporary voucher, or ask for its approval. After the approval, submit it once more."""
    return await _manual.submit(uow, id, row_version)


@router.post("/ledger/journals/{id}/copy", operation_id="ledger_journal_copy", status_code=status.HTTP_201_CREATED)
@hk_route(permission=JOURNAL_CREATE, tx=TxMode.WRITE, idempotency=Idem.OPTIONAL)
async def copy_journal(uow: Uow, id: UUID, body: DraftCopy, response: Response) -> JournalOut:
    """A new draft with the lines of a voucher, as they are or with the sides exchanged."""
    draft = await _manual.copy_to_draft(uow, id, body)
    _located(response, draft.id)
    return draft


# ---------------------------------------------------------------- سند ثبت‌شده


@router.post("/ledger/journals/{id}/review", operation_id="ledger_journal_review")
@hk_route(permission=JOURNAL_REVIEW, tx=TxMode.WRITE, idempotency=Idem.OPTIONAL)
async def review_journal(uow: Uow, id: UUID) -> JournalOut:
    """Mark a temporary voucher as reviewed, once. The person who posted it cannot review it."""
    await _manual.mark_reviewed(uow, id)
    return await _query.get(uow, id)


@router.post("/ledger/journals/{id}/void", operation_id="ledger_journal_void")
@hk_route(permission=JOURNAL_VOID, tx=TxMode.WRITE, idempotency=Idem.REQUIRED, money_moving=True)
async def void_journal(uow: Uow, id: UUID, body: JournalVoidIn) -> PostingResult:
    """Void a temporary manual voucher with a mirror voucher of the same date. The answer is the mirror."""
    return await _manual.void(uow, id, reason=body.reason)


@router.post("/ledger/journals/{id}/reverse", operation_id="ledger_journal_reverse")
@hk_route(permission=JOURNAL_REVERSE, tx=TxMode.WRITE, idempotency=Idem.REQUIRED, money_moving=True)
async def reverse_journal(uow: Uow, id: UUID, body: JournalReverseIn) -> PostingResult:
    """Reverse a manual voucher on a date. The answer is the reversing voucher; the original stays as it is."""
    return await _manual.reverse(uow, id, on=body.date, description=body.description)
