"""ورود پیش‌نویس‌ها از فایل: درخواست، کار پس‌زمینه، همه یا هیچ، و دامنهٔ کاربر (INV-LED-41، INV-LED-09)."""

from __future__ import annotations

import io
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from openpyxl import Workbook
from openpyxl.worksheet.worksheet import Worksheet
from tests.support.approvals import approver_role, holder, make_policy, step
from tests.support.attachments import FILES, Desk, desk_for, send, workbook
from tests.support.ledger import Books, add_company, member_with, once, refusal
from tests.support.runtime import Bench, bench
from tests.support.tenants import Member
from tests.support.vouchers import (
    CREATE,
    WRITERS,
    add_branch,
    clerk,
    count,
    dimension,
    drafted,
    journal,
    statements,
    submit,
)

from hesabketab.core.jobs.attachments import ATTACHMENT_CLEANUP, ATTACHMENT_SCAN
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.http.errors import ErrorCode
from hesabketab.kernel.settings import Settings
from hesabketab.ledger.api.journal_import import ImportDraftsIn
from hesabketab.ledger.api.journals import JournalQuery
from hesabketab.ledger.jobs.journal_import import IMPORT_DRAFTS, import_drafts

pytestmark = pytest.mark.db
API = "/api/v1/ledger/journals/import"
HEAD = ("شماره سند", "تاریخ", "کد حساب", "بدهکار", "بستانکار", "شرح سند")
GOOD = (
    ("۱۰۱", "۱۴۰۵/۰۹/۰۱", "۱۳۰۵", "۱٬۰۰۰", None, "سند نخست"),
    ("۱۰۱", None, "۷۲۰۵", None, "۱٬۰۰۰", None),
    ("۱۰۲", "1405/09/02", 1305, 250, None, "سند دوم"),
    ("۱۰۲", None, 7205, None, 250, None),
)


def sheet(*rows: Sequence[Any], head: Sequence[Any] = HEAD) -> bytes:
    book = Workbook()
    page = book.active
    assert isinstance(page, Worksheet)
    for row in (head, *rows):
        page.append(list(row))
    out = io.BytesIO()
    book.save(out)
    book.close()
    return out.getvalue()


@dataclass
class Office:
    books: Books
    desk: Desk
    worker: Bench

    async def upload(self, content: bytes, name: str = "سندها.xlsx") -> UUID:
        return await self.desk.stored(content, name)

    async def request(self, file: UUID, unit: str = "IRR", by: Member | None = None, **ctx: Any) -> UUID:
        cmd = ImportDraftsIn.model_validate(
            {"company_id": self.books.company_id, "attachment_id": file, "amount_unit": unit}
        )
        async with self.books.write(by, **ctx) as uow:
            return await import_drafts(uow, cmd)

    async def refused(self, file: UUID, by: Member | None = None, **changes: Any) -> ErrorCode | None:
        base = {"company_id": self.books.company_id, "attachment_id": file, "amount_unit": "IRR"}
        async with self.books.write(by) as uow:
            error = await refusal(uow, import_drafts(uow, ImportDraftsIn.model_validate(base | changes)))
        return error.code if error else None

    async def result(self, job_id: UUID) -> dict[str, Any]:
        await self.worker.work()
        [job] = self.books.rows("SELECT * FROM core.job WHERE id = %s", job_id)
        assert job["status"] == "succeeded", job
        found: dict[str, Any] = job["result"]
        return found

    async def run(self, content: bytes, unit: str = "IRR", by: Member | None = None, name: str = "f.xlsx") -> Any:
        return await self.result(await self.request(await self.upload(content, name), unit, by))

    def drafts(self) -> list[dict[str, Any]]:
        return self.books.rows(
            "SELECT * FROM ledger.journal_draft WHERE company_id = %s ORDER BY legacy_ref", self.books.company_id
        )

    def lines(self, draft_id: UUID) -> list[dict[str, Any]]:
        return self.books.rows("SELECT * FROM ledger.journal_draft_line WHERE draft_id = %s ORDER BY line_no", draft_id)


@pytest.fixture
async def office(books: Books, app_settings: Settings, db_router: DbRouter, tmp_path: Path) -> AsyncIterator[Office]:
    async with desk_for(app_settings, books.db, db_router, books.tenant, tmp_path) as desk:
        desk.worker = bench(books.db, db_router, ATTACHMENT_SCAN, ATTACHMENT_CLEANUP, IMPORT_DRAFTS)
        yield Office(books, desk, desk.worker)


def problems(result: dict[str, Any]) -> list[tuple[Any, Any, str]]:
    assert result["outcome"] == "rejected"
    assert result["drafts"] == 0
    return [(item["row"], item["column"], item["code"]) for item in result["problems"]]


# ---------------------------------------------------------------- فایل درست


@pytest.mark.inv("INV-LED-41")
async def test_inv_led_41_a_file_in_toman_becomes_drafts_in_rial(office: Office) -> None:
    """مبلغ به ریال می‌نشیند و واحد فایل در پیش‌نویس و سپس در سند می‌ماند؛ چیزی در دفتر ثبت نمی‌شود تا کسی بفرستد."""
    result = await office.run(sheet(*GOOD), "IRT")
    assert result == {"outcome": "imported", "drafts": 2, "lines": 4, "problem_count": 0, "problems": []}
    first, second = office.drafts()
    assert (first["legacy_ref"], first["description"], first["created_via"]) == ("101", "سند نخست", "import")
    assert (first["input_amount_unit"], first["created_by"], first["status"]) == (
        "IRT", office.books.tenant.owner.user_id, "editing",
    )  # fmt: skip
    assert [(line["debit_txn"], line["credit_txn"]) for line in office.lines(first["id"])] == [(10_000, 0), (0, 10_000)]
    assert [(line["debit_txn"], line["credit_txn"]) for line in office.lines(second["id"])] == [(2500, 0), (0, 2500)]
    assert count(office.books, "journal") == 0
    async with office.books.read() as uow:
        shown = await JournalQuery().get(uow, first["id"])
    assert (await submit(office.books, shown)).outcome == "posted"
    row = journal(office.books, first["id"])
    assert (row["input_amount_unit"], row["legacy_ref"], row["total_debit_base"]) == ("IRT", "101", 10_000)
    [audit] = office.books.audits("ledger.journal_draft.imported")
    assert audit["details"]["requested_by"] == str(office.books.tenant.owner.user_id)
    assert (audit["details"]["drafts"], audit["details"]["amount_unit"]) == (2, "IRT")


@pytest.mark.inv("INV-LED-41")
async def test_inv_led_41_rial_stays_rial_and_foreign_money_stays_foreign(office: Office) -> None:
    """واحد فایل برای مبلغ ریالی و نرخ است: «دلار ۶۰٬۰۰۰» در فایل تومانی یعنی ۶۰۰٬۰۰۰ ریال، ولی ۱۰ دلار همان ۱۰ دلار."""
    dimension(office.books, "bank_account", "B1")
    kind = office.books.rows(
        "SELECT name FROM ledger.dimension_type WHERE tenant_id = %s AND code = 'bank_account'", office.books.tenant.id
    )[0]["name"]
    head = (*HEAD, "ارز", "نرخ ارز", kind)
    rows = [
        (1, "1405/09/01", 1102, 10.5, None, None, "USD", 60_000, "B1"),
        (1, None, 7205, None, 630_000, None, "IRR", None, None),
    ]
    assert (await office.run(sheet(*rows, head=head), "IRT"))["outcome"] == "imported"
    [draft] = office.drafts()
    dollar, rial = office.lines(draft["id"])
    assert (dollar["currency"], dollar["debit_txn"], dollar["exchange_rate"]) == ("USD", Decimal("10.5"), 600_000)
    assert (rial["currency"], rial["credit_txn"]) == (None, 6_300_000)


async def test_a_text_file_works_too(office: Office) -> None:
    text = "\n".join(";".join(str(cell or "") for cell in row) for row in (HEAD, *GOOD))
    assert (await office.run(text.encode("utf-8-sig"), name="f.csv"))["drafts"] == 2


# ---------------------------------------------------------------- همه یا هیچ


@pytest.mark.inv("INV-LED-41")
async def test_inv_led_41_one_bad_row_stops_the_whole_file(office: Office) -> None:
    """همهٔ ایرادها با ردیف و ستون می‌آید و حتی سندهای درست همان فایل ساخته نمی‌شود."""
    add_branch(office.books, "b1")
    dimension(office.books, "cost_center", "OFF", is_active=False)
    head = (*HEAD, "کد شعبه", "مرکز هزینه", "ارز", "نرخ ارز")
    rows = [
        *(row + (None,) * 4 for row in GOOD),
        (3, "1405/09/01", "9999", 5, None, None, None, None, None, None),
        (4, "1405/09/01", "13", 5, None, None, "b9", None, None, None),
        (5, "1405/09/01", "1201", 5, None, None, "b1", None, None, None),
        (6, "1405/09/01", "7202", 5, None, None, None, "OFF", None, None),
        (7, "1405/09/01", "7202", 5, None, None, None, "NONE", None, None),
        (8, "1405/09/01", "1305", 5.5, None, None, None, None, None, None),
        (9, "1405/09/01", "1305", 5, None, None, None, None, "XXX", None),
        (10, "1405/09/01", "1305", 5, None, None, None, None, None, 7),
        (11, "1405/09/01", "1305", "9" * 90, None, None, None, None, None, None),
        (12, "1405/09/01", "1305", None, "1" + "0" * 20, None, None, None, None, None),
        (13, "1405/09/01", "1102", 5, None, None, None, None, "USD", "9" * 90),
    ]
    found = problems(await office.run(sheet(*rows, head=head)))
    missing = ErrorCode.REFERENCE_NOT_FOUND.value
    assert found == [
        (6, "کد حساب", missing),
        (7, "کد شعبه", missing),
        (7, "کد حساب", ErrorCode.LEDGER_ACCOUNT_NOT_POSTABLE.value),
        (8, "کد حساب", ErrorCode.LEDGER_ACCOUNT_CONTROL_ONLY.value),
        (9, "مرکز هزینه", ErrorCode.LEDGER_DIMENSION_INVALID.value),
        (10, "مرکز هزینه", missing),
        (11, "بدهکار", ErrorCode.LEDGER_JOURNAL_LINE_AMOUNT_INVALID.value),
        (12, "ارز", missing),
        (13, "نرخ ارز", ErrorCode.VALIDATION_INVALID.value),
        (14, "بدهکار", ErrorCode.LEDGER_JOURNAL_LINE_AMOUNT_INVALID.value),
        (15, "بستانکار", ErrorCode.LEDGER_JOURNAL_LINE_AMOUNT_INVALID.value),
        (16, "نرخ ارز", ErrorCode.VALIDATION_INVALID.value),
    ]
    assert office.drafts() == []
    assert office.books.audits("ledger.journal_draft.imported") == []


@pytest.mark.parametrize(
    ("content", "code"),
    [
        (sheet(), ErrorCode.LEDGER_IMPORT_NO_ROWS),
        (sheet((1, "1405/09/01", 1305, "=1+1", None, None)), ErrorCode.LEDGER_IMPORT_FORMULA_CELL),
        (workbook(), ErrorCode.LEDGER_IMPORT_FILE_UNREADABLE),
        (sheet(*GOOD, head=("الف", "ب", "ج", "د", "ه", "و")), ErrorCode.LEDGER_IMPORT_COLUMN_INVALID),
        # بی ردیف عنوان، و با عنوان گزارش و تاریخ واقعی اکسل بالای ردیف عنوان
        (sheet(*GOOD, head=(1, date(2026, 11, 22), 1305, 5, None, None)), ErrorCode.LEDGER_IMPORT_COLUMN_INVALID),
        (sheet(HEAD, *GOOD, head=("گزارش", date(2026, 11, 22))), ErrorCode.LEDGER_IMPORT_COLUMN_INVALID),
        (sheet((1, date(1405, 9, 1), 1305, 5, None, None)), ErrorCode.VALIDATION_INVALID),
    ],
    ids=["empty", "formula", "damaged", "titles", "no-header", "report-title", "jalali-in-a-date-cell"],
)
async def test_an_unusable_file_ends_with_an_answer(office: Office, content: bytes, code: ErrorCode) -> None:
    """کار شکست نمی‌خورد و دوباره تلاش نمی‌شود: پاسخش می‌گوید فایل چه ایرادی دارد."""
    result = await office.run(content)
    assert code.value in {found for _, _, found in problems(result)}


@pytest.mark.inv("INV-LED-41")
async def test_inv_led_41_the_new_rial_waits_for_its_official_factor(office: Office) -> None:
    """ریال جدید تا ضریب رسمی نداشته باشد پذیرفته نیست؛ هیچ ضریبی حدس زده نمی‌شود."""
    result = await office.run(sheet(*GOOD), "IRR_NEW")
    codes = {code for _, _, code in problems(result)}
    assert codes == {ErrorCode.LEDGER_IMPORT_UNIT_NOT_AVAILABLE.value}


async def test_a_file_asks_the_same_questions_however_varied_it_is(office: Office) -> None:
    """ارز، روز، حساب و تفصیلی تازه پرسش تازه‌ای نمی‌سازد: فایلِ صد ارز و صد روز مثل فایلِ یک ارز و یک روز است."""
    kind = office.books.rows(
        "SELECT name FROM ledger.dimension_type WHERE tenant_id = %s AND code = 'cost_center'", office.books.tenant.id
    )[0]["name"]

    async def asked(rows: int) -> int:
        days = [date(2026, 4, 1) + timedelta(days=n) for n in range(rows)]
        content = sheet(
            *((n, day, f"9{n}", 5, None, None, f"A{chr(65 + n // 26)}{chr(65 + n % 26)}", 7, f"V{n}")
              for n, day in enumerate(days)),
            head=(*HEAD, "ارز", "نرخ ارز", kind),
        )  # fmt: skip
        job_id = await office.request(await office.upload(content), "IRR_NEW")
        with statements() as seen:
            assert (await office.result(job_id))["problem_count"] >= rows
        return len(seen)

    few, many = await asked(1), await asked(100)
    assert many <= few + 3  # خود کار هنگام پیشرفت هم چند دستور دارد


async def test_a_long_file_reports_its_progress(office: Office) -> None:
    """پنج‌هزار ردیف: پیشرفت در خود کار دیده می‌شود و همهٔ سندها با هم ساخته می‌شود."""
    rows = [
        row
        for number in range(2500)
        for row in ((number, "1405/09/01", 1305, 5, None, None), (number, None, 7205, None, 5, None))
    ]
    job_id = await office.request(await office.upload(sheet(*rows)))
    assert (await office.result(job_id))["lines"] == 5000
    [job] = office.books.rows("SELECT progress FROM core.job WHERE id = %s", job_id)
    assert job["progress"] == {"done": 5000, "total": 5000}
    assert count(office.books, "journal_draft") == 2500


# ---------------------------------------------------------------- چه کسی، کدام شرکت، کدام شعبه


async def test_who_may_import(office: Office) -> None:
    """مجوز ساخت سند، دیدن خود فایل، و شرکتی که کاربر می‌بیند."""
    books = office.books
    file = await office.upload(sheet(*GOOD))
    reader = clerk(books, "ledger.journal.read", "core.attachment.read")
    assert await office.refused(file, reader) is ErrorCode.AUTH_FORBIDDEN
    blind = clerk(books, CREATE)
    assert await office.refused(file, blind) is not None  # فایل را نمی‌بیند
    assert await office.refused(uuid4()) is ErrorCode.RESOURCE_NOT_FOUND
    other = add_company(books.db, books.tenant)
    assert await office.refused(file, company_id=uuid4()) is ErrorCode.RESOURCE_NOT_FOUND
    foreign = clerk(books, *WRITERS, "core.attachment.read", company=[other])
    assert await office.refused(file, foreign) is ErrorCode.RESOURCE_NOT_FOUND


@pytest.mark.inv("INV-LED-38")
async def test_inv_led_38_a_branch_clerk_imports_only_into_that_branch(office: Office) -> None:
    """دامنهٔ همان لحظهٔ درخواست با کار می‌رود: شعبهٔ دیگر و سند بی‌شعبه با ردیف خودش رد می‌شود."""
    books = office.books
    first, _ = add_branch(books, "b1"), add_branch(books, "b2")
    member = clerk(books, *WRITERS, "core.attachment.read", "core.attachment.upload", branch=[first])
    head = (*HEAD, "کد شعبه")
    rows = [
        (1, "1405/09/01", 1305, 5, None, None, "b1"), (1, None, 7205, None, 5, None, None),
        (2, "1405/09/01", 1305, 5, None, None, "b2"), (3, "1405/09/01", 1305, 5, None, None, None),
    ]  # fmt: skip
    file = await _own_upload(office, member, sheet(*rows, head=head))
    assert problems(await office.result(await office.request(file, by=member))) == [
        (4, "کد شعبه", ErrorCode.AUTH_FORBIDDEN.value),
        (5, "کد شعبه", ErrorCode.VALIDATION_MISSING.value),
    ]
    good = await _own_upload(office, member, sheet(*rows[:2], head=head))
    assert (await office.result(await office.request(good, by=member)))["drafts"] == 1
    [draft] = office.drafts()
    assert (draft["branch_id"], draft["created_by"]) == (first, member.user_id)


async def _own_upload(office: Office, member: Member, content: bytes) -> UUID:

    answer = await send(await office.desk.api(member), content, "f.xlsx")
    assert answer.status_code == 201, answer.text
    await office.desk.scan()
    return UUID(answer.json()["id"])


@pytest.mark.inv("INV-LED-09")
async def test_inv_led_09_an_imported_draft_waits_for_approval(office: Office) -> None:
    """فایل راه دور زدن تأیید نیست."""
    books = office.books
    role = approver_role(books.db, books.tenant)
    holder(books.db, books.tenant, role)
    await make_policy(books.tenant, step(role))
    await office.run(sheet(*GOOD))
    for draft in office.drafts():
        async with books.read() as uow:
            shown = await JournalQuery().get(uow, draft["id"])
        assert (await submit(books, shown)).outcome == "pending_approval"
    assert count(books, "journal") == 0


async def test_the_same_file_twice_at_once(office: Office) -> None:
    """تا کار فایل تمام نشده، همان فایل دوباره پذیرفته نمی‌شود؛ پس دوبار زدن دکمه پیش‌نویس‌ها را دوبرابر نمی‌کند."""
    file = await office.upload(sheet(*GOOD))
    job_id = await office.request(file)
    assert await office.refused(file) is ErrorCode.JOB_ALREADY_QUEUED
    await office.result(job_id)
    assert len(office.drafts()) == 2


async def test_the_route_gives_a_job_to_follow(office: Office) -> None:
    file = await office.upload(sheet(*GOOD))
    api = await office.desk.api()
    body = {"company_id": str(office.books.company_id), "attachment_id": str(file), "amount_unit": "IRT"}
    headers = once()
    answer = await api.post(API, json=body, headers=headers)
    assert answer.status_code == 202, answer.text
    job = answer.json()
    assert answer.headers["Location"] == f"/api/v1/core/jobs/{job['id']}"
    again = await api.post(API, json=body, headers=headers)
    assert (again.status_code, again.json()["id"]) == (202, job["id"])
    await office.worker.work()
    done = (await api.get(answer.headers["Location"])).json()
    assert (done["status"], done["result"]["drafts"]) == ("succeeded", 2)
    assert (await api.post(API, json=body | {"amount_unit": None}, headers=once())).status_code == 422


async def test_the_ready_made_accountant_needs_no_other_role(office: Office) -> None:
    """نقش آمادهٔ حسابدار برای همهٔ کار سند بس است: فایل می‌فرستد، به سند می‌بندد، وارد می‌کند و نتیجهٔ کار را می‌بیند."""
    books = office.books
    accountant = member_with(books.db, books.tenant, role="accountant")
    api = await office.desk.api(accountant)
    invoice = await _own_upload(office, accountant, sheet(*GOOD))
    voucher = await drafted(books, by=accountant)
    owner = {"owner_type": "ledger.journal", "owner_id": str(voucher.id)}
    assert (await api.post(f"{FILES}/{invoice}/links", json=owner)).status_code == 201
    body = {"company_id": str(books.company_id), "attachment_id": str(invoice), "amount_unit": "IRR"}
    asked = await api.post(API, json=body, headers=once())
    assert asked.status_code == 202, asked.text
    await office.worker.work()
    done = await api.get(asked.headers["Location"])
    assert (done.status_code, done.json()["result"]["drafts"]) == (200, 2)
