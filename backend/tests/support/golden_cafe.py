"""سال ۱۴۰۵ یک کافهٔ خیالی، از `testdata/ledger/golden_cafe_1405.json` تا دفتر واقعی.

سندهای ماژول‌ها با `LedgerPostingService` و سندهای دستی از راه پیش‌نویس می‌آیند؛ درست همان دو راهی که در محصول هست.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from datetime import date
from decimal import Decimal
from itertools import batched
from pathlib import Path
from typing import Any, Final
from uuid import UUID, uuid5

from tests.support.ledger import Books
from tests.support.vouchers import add_branch, dimension

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.time.jalali import from_jalali
from hesabketab.ledger.api.drafts import DraftCreate, DraftLine, ManualJournalService
from hesabketab.ledger.api.posting import AccountRef, DimensionRef, LedgerPostingService, PostingLine, PostingRequest

__all__ = ["GoldenCafe", "day_of", "golden_cafe"]

_FILE: Final = Path(__file__).resolve().parents[3] / "testdata" / "ledger" / "golden_cafe_1405.json"
_NAMES: Final = UUID("8a5e0a52-6f0a-4c0e-9d5b-1405c4fe0001")
_BATCH: Final = 40


def golden_cafe() -> dict[str, Any]:
    found: dict[str, Any] = json.loads(_FILE.read_text(encoding="utf-8"))
    return found


def day_of(jalali: str) -> date:
    year, month, day = (int(part) for part in jalali.split("/"))
    return from_jalali(year, month, day)


class GoldenCafe:
    """داده را در دفتر `books` می‌نشاند؛ `ids`: نام سند در داده ← شناسهٔ سند در دفتر."""

    def __init__(self, books: Books, data: Mapping[str, Any]) -> None:
        self.books = books
        self.ids: dict[str, UUID] = {}
        self._data = data
        self._ledger = LedgerPostingService()
        self._manual = ManualJournalService()
        self.branches = _branches(books, data["branches"])
        self.values = {(d["type"], d["code"]): dimension(books, d["type"], d["code"]) for d in data["dimensions"]}

    async def post(self) -> None:
        """همهٔ سندهای سال، به ترتیب تاریخ."""
        for some in batched(self._data["vouchers"], _BATCH, strict=False):
            async with self.books.write() as uow:
                for voucher in some:
                    self.ids[voucher["ref"]] = await self._post(uow, voucher)

    async def _post(self, uow: UnitOfWork, voucher: Mapping[str, Any]) -> UUID:
        match voucher:
            case {"action": "void"}:
                return (await self._manual.void(uow, self.ids[voucher["of"]], reason=voucher["reason"])).journal_id
            case {"action": "reverse"}:
                on, text = day_of(voucher["date"]), voucher["description"]
                return (await self._manual.reverse(uow, self.ids[voucher["of"]], on=on, description=text)).journal_id
            case {"module": "ledger"}:
                draft = await self._manual.create_draft(uow, self._draft(voucher))
                sent = await self._manual.submit(uow, draft.id, draft.row_version)
                assert sent.posting is not None
                return sent.posting.journal_id
        return (await self._ledger.post(uow, self.request(voucher))).journal_id

    def request(self, voucher: Mapping[str, Any]) -> PostingRequest:
        """درخواست ماژول؛ شناسهٔ سند مبدأ از نام آن ساخته می‌شود تا تکرار همان داده همان درخواست باشد."""
        return PostingRequest(
            company_id=self.books.company_id,
            source_module=voucher["module"],
            source_doc_type=voucher["doc_type"],
            source_doc_id=uuid5(_NAMES, voucher["ref"]),
            source_doc_no=voucher["ref"],
            journal_date=day_of(voucher["date"]),
            branch_id=self._branch(voucher),
            description=voucher["description"],
            lines=tuple(self._line(line) for line in voucher["lines"]),
        )

    def _line(self, line: Mapping[str, Any]) -> PostingLine:
        side: Any = "debit" if "debit" in line else "credit"
        code = line.get("account")
        return PostingLine(
            account=AccountRef(posting_key=line["key"])
            if code is None
            else AccountRef(account_id=self.books.account(code)),
            side=side,
            amount=Decimal(line[side]),
            currency=line.get("currency"),
            exchange_rate=_rate(line),
            branch_id=self._branch(line),
            dimensions=tuple(DimensionRef(type_code=t, value_id=v) for t, v in self._dimensions(line).items()),
            attributes=line.get("attributes", {}),
        )

    def _draft(self, voucher: Mapping[str, Any]) -> DraftCreate:
        return DraftCreate(
            company_id=self.books.company_id,
            branch_id=self._branch(voucher),
            journal_date=day_of(voucher["date"]),
            journal_type=voucher.get("type", "manual"),
            description=voucher["description"],
            lines=[
                DraftLine(
                    account_id=self.books.account(line["account"]),
                    debit=Decimal(line.get("debit", 0)),
                    credit=Decimal(line.get("credit", 0)),
                    branch_id=self._branch(line),
                    dimensions=self._dimensions(line),
                )
                for line in voucher["lines"]
            ],
        )

    def _branch(self, place: Mapping[str, Any]) -> UUID | None:
        return self.branches[place["branch"]] if "branch" in place else None

    def _dimensions(self, line: Mapping[str, Any]) -> dict[str, UUID]:
        return {kind: self.values[kind, code] for kind, code in line.get("dimensions", {}).items()}


def _branches(books: Books, codes: Iterable[str]) -> dict[str, UUID]:
    """شعبه‌ها با کد؛ شعبهٔ اصلی را خود شرکت دارد."""
    own = books.rows("SELECT code, id FROM core.branch WHERE company_id = %s", books.company_id)
    found: dict[str, UUID] = {row["code"]: row["id"] for row in own}
    return {code: found.get(code) or add_branch(books, code) for code in codes}


def _rate(line: Mapping[str, Any]) -> Decimal | None:
    return Decimal(line["rate"]) if "rate" in line else None
