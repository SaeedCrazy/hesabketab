"""صورت‌های مالی با ستون سال پیش، ردیف‌های کنترلی و حساب‌های جامانده، و تطبیق حساب‌های کنترلی (۰۳ §۵-۱۱؛ INV-LED-34، 35).

هیچ اختلافی پنهان نمی‌شود: ردیف کنترلی که صفر نیست یادداشت خطا دارد، حسابی که در هیچ سطری نیست با نامش می‌آید، و قالبی که
حسابدار رسمی تأییدش نکرده همین را می‌گوید.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal
from typing import Any, Final, Literal
from uuid import UUID

from pydantic import Field, StrictInt
from sqlalchemy import RowMapping

from hesabketab.contracts.dto import Dto
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.db.versioned import update_versioned
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError
from hesabketab.kernel.installed import installed_modules
from hesabketab.kernel.money import Amount
from hesabketab.ledger.api.access import audited, forbid_assistant_actor, same_version
from hesabketab.ledger.api.account_ledger import ReportAccount
from hesabketab.ledger.api.reporting import Frame, ReportBasis, ReportRange, open_frame
from hesabketab.ledger.api.trial_balance import ReportDimension
from hesabketab.ledger.domain.report_notices import NoticeCode
from hesabketab.ledger.domain.reporting import Chart, a_year_earlier
from hesabketab.ledger.infra.balances import movements
from hesabketab.ledger.infra.calendar import CalendarRepository
from hesabketab.ledger.infra.company import CompanyLock, config_of, lock_company
from hesabketab.ledger.infra.integrity import ControlDifference, IntegrityRepository
from hesabketab.ledger.infra.report_statements import CoverageProblem, ReportStatementRepository
from hesabketab.ledger.infra.reports import ReportRepository
from hesabketab.ledger.infra.tables_master import COMPANY_CONFIG

__all__ = [
    "ControlAccount",
    "ControlDifferenceOut",
    "ControlReconciliation",
    "PlacementIn",
    "PlacementOut",
    "PlacementRow",
    "PlacementsIn",
    "PlacementsOut",
    "PreviousRange",
    "Statement",
    "StatementCheck",
    "StatementRowOut",
    "StatementService",
    "StatementTemplate",
    "UnplacedAccount",
]

type StatementKind = Literal["balance_sheet", "profit_loss", "cash_flow", "equity_changes", "custom"]
MAX_DIFFERENCES: Final = 200
_statements = ReportStatementRepository()
_reports = ReportRepository()
_calendar = CalendarRepository()
_checks = IntegrityRepository()


class StatementTemplate(Dto):
    code: str
    version: int
    kind: StatementKind
    name: str
    standard_ref: str | None
    confidence: Literal["high", "medium", "low"] = Field(
        description="`low` until an official accountant has approved the layout."
    )


class StatementRowOut(Dto):
    row_code: str
    label: str
    indent: int
    row_type: Literal["heading", "accounts", "formula", "pl_result"]
    is_check_row: bool = Field(description="Must be zero. A difference is an error of the books or of the layout.")
    value: Amount | None = Field(description="Null only for a heading.")
    previous: Amount | None = Field(description="The same row of the previous year; null when there is none.")
    account_ids: list[UUID] | None = Field(description="Accounts added up in this row; only when asked.")


class StatementCheck(Dto):
    row_code: str
    label: str
    difference: Amount
    ok: bool


class UnplacedAccount(Dto):
    account: ReportAccount
    problem: Literal["unmapped", "multi_mapped"]
    rows: list[str] = Field(description="Rows where it is counted, as `template:row`.")
    has_balance: bool


class PreviousRange(Dto):
    fiscal_year_code: str
    from_date: date
    to_date: date


class Statement(Dto):
    basis: ReportBasis
    template: StatementTemplate
    previous: PreviousRange | None = Field(description="What the column of the previous year is made of.")
    rows: list[StatementRowOut]
    checks: list[StatementCheck]
    unplaced: list[UnplacedAccount] = Field(description="Accounts without a row, or counted in more than one row.")


class ControlDifferenceOut(Dto):
    dimension: ReportDimension | None
    currency: str
    ledger: Amount = Field(description="Balance in the general ledger, in the base currency.")
    subledger: Amount
    ledger_in_currency: Amount
    subledger_in_currency: Amount


class ControlAccount(Dto):
    account: ReportAccount
    subledger_kind: str
    owner_module: str | None
    balance: Amount
    state: Literal["ok", "difference", "not_compared"]
    differences: list[ControlDifferenceOut] = Field(description="At most 200.")
    difference_count: int


class ControlReconciliation(Dto):
    basis: ReportBasis
    data: list[ControlAccount]


class PlacementIn(Dto):
    account_id: UUID
    row_code: str = Field(min_length=1, max_length=60)


class PlacementsIn(Dto):
    template_code: str = Field(min_length=1, max_length=64)
    template_version: StrictInt | None = Field(default=None, ge=1, description="Default: the latest published one.")
    placements: list[PlacementIn] = Field(max_length=5000, description="Replaces every placement of this template.")


class PlacementRow(Dto):
    row_code: str
    label: str
    indent: int


class PlacementOut(Dto):
    account: ReportAccount
    row_code: str


class PlacementsOut(Dto):
    company_id: UUID
    template: StatementTemplate
    rows: list[PlacementRow] = Field(description="Rows of the template that accounts can be placed in.")
    placements: list[PlacementOut]
    unplaced: list[UnplacedAccount]
    row_version: int


class StatementService:
    async def templates(self, uow: UnitOfWork) -> list[StatementTemplate]:
        return [_template(row) for row in await _statements.templates(uow)]

    async def evaluate(
        self,
        uow: UnitOfWork,
        code: str,
        asked: ReportRange,
        *,
        version: int | None = None,
        comparative: bool = True,
        with_accounts: bool = False,
    ) -> Statement:
        """یک صورت مالی. صورت نیمه بی‌معناست، پس مجوز گزارش روی همهٔ شرکت لازم است."""
        template = await self.template(uow, code, version)
        frame = await open_frame(uow, asked, whole=True, from_buckets=True)
        placed: Mapping[str, list[UUID]] = {}
        if with_accounts:
            placed = await _statements.row_accounts(uow, frame.company_id, code, template["version"])
        rows = await _statements.rows(uow, code, template["version"])
        values = await self._values(uow, frame, template, frame.since, frame.counted_through)
        previous = await self._previous(uow, frame, template) if comparative else None
        earlier: dict[str, Decimal | None] = {}
        if previous is not None:
            earlier = await self._values(uow, frame, template, previous.from_date, previous.to_date)
        shown = [
            StatementRowOut(
                row_code=row["row_code"],
                label=row["label_fa"],
                indent=row["indent"],
                row_type=row["row_type"],
                is_check_row=row["is_check_row"],
                value=None if row["row_type"] == "heading" else values.get(row["row_code"]) or Decimal(0),
                previous=None if row["row_type"] == "heading" or previous is None else earlier.get(row["row_code"]),
                account_ids=sorted(placed.get(row["row_code"], [])) if with_accounts else None,
            )
            for row in rows
        ]
        checks = _checked(frame, shown)
        unplaced = await self.unplaced(uow, frame, {code: template["version"]})
        if template["confidence"] != "high":
            frame.note("template_unapproved")
        return Statement(
            basis=frame.basis(),
            template=_template(template),
            previous=previous,
            rows=shown,
            checks=checks,
            unplaced=unplaced,
        )

    async def unplaced(self, uow: UnitOfWork, frame: Frame, versions: Mapping[str, int]) -> list[UnplacedAccount]:
        """حساب‌های جامانده با نامشان؛ یادداشت فقط برای آن‌هایی است که مانده یا گردش دارند و صورت را نادرست می‌کنند."""
        problems = await _statements.coverage(uow, frame.company_id, versions)
        if not problems:
            return []
        chart = await _reports.chart(uow, frame.company_id)
        sel = frame.selection(accounts=[p.account_id for p in problems])
        moved = {m.account_id for m in await movements(uow, sel, frame.periods) if m.base}
        found = [_unplaced(problem, chart, moved) for problem in problems]
        kinds: tuple[tuple[NoticeCode, str], ...] = (
            ("unplaced_accounts", "unmapped"),
            ("shared_accounts", "multi_mapped"),
        )
        for code, kind in kinds:
            if count := sum(item.problem == kind and item.has_balance for item in found):
                frame.note(code, accounts=count)
        return found

    async def template(self, uow: UnitOfWork, code: str, version: int | None) -> RowMapping:
        row = await _statements.template(uow, code, version)
        if row is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return row

    async def _values(
        self, uow: UnitOfWork, frame: Frame, template: RowMapping, since: date, to: date
    ) -> dict[str, Decimal | None]:
        if to < since:  # هنوز هیچ سند قطعی در این بازه نیست
            return {}
        return await _statements.values(
            uow, frame.company_id, template["code"], template["version"], since, to, frame.asked.include_closing
        )

    async def _previous(self, uow: UnitOfWork, frame: Frame, template: RowMapping) -> PreviousRange | None:
        """ستون مقایسه‌ای: ترازنامه با پایان سال پیش مقایسه می‌شود و سود و زیان و جریان نقد با همین بازه در سال پیش."""
        year_id = frame.year["previous_year_id"]
        year = None if year_id is None else await _calendar.year(uow, year_id)
        if year is None:
            frame.note("no_previous_year")
            return None
        if year["base_currency"] != frame.currency:
            frame.note("previous_currency_differs", currency=year["base_currency"])
            return None
        first, last = year["start_date"], year["end_date"]
        if template["kind"] == "balance_sheet":
            return PreviousRange(fiscal_year_code=year["code"], from_date=first, to_date=last)
        since = min(max(a_year_earlier(frame.since), first), last)
        to = last if frame.to == frame.year["end_date"] else min(max(a_year_earlier(frame.to), since), last)
        return PreviousRange(fiscal_year_code=year["code"], from_date=since, to_date=to)

    # ------------------------------------------------------------ جای حساب‌ها

    async def placements(
        self, uow: UnitOfWork, company_id: UUID, code: str, version: int | None = None
    ) -> PlacementsOut:
        """جای حساب‌هایی که شرکت خودش در صورت مالی تعیین کرده، و حساب‌هایی که هنوز جایی ندارند. مجوز را مسیر می‌سنجد."""
        template = await self.template(uow, code, version)
        version = template["version"]
        config = await config_of(uow, company_id)
        if config is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        placed = await _statements.placements(uow, company_id, code, version)
        problems = await _statements.coverage(uow, company_id, {code: version})
        chart = await _reports.chart(uow, company_id) if problems else Chart(())
        return PlacementsOut(
            company_id=company_id,
            template=_template(template),
            rows=[
                PlacementRow(row_code=row["row_code"], label=row["label_fa"], indent=row["indent"])
                for row in await _statements.rows(uow, code, version)
                if row["row_type"] == "accounts"
            ],
            placements=[
                PlacementOut(
                    account=ReportAccount(id=row["account_id"], code=row["account_code"], name=row["account_name"]),
                    row_code=row["row_code"],
                )
                for row in placed
            ],
            unplaced=[_unplaced(problem, chart, None) for problem in problems],
            row_version=config["row_version"],
        )

    async def place(self, uow: UnitOfWork, company_id: UUID, cmd: PlacementsIn, row_version: int) -> PlacementsOut:
        """همهٔ جاهای صریح یک قالب را عوض می‌کند. جای صریح بر برچسب حساب مقدم است؛ برای کدینگی که از برنامهٔ دیگر آمده."""
        forbid_assistant_actor(uow)
        await lock_company(uow, company_id, CompanyLock.MAPPING)
        template = await self.template(uow, cmd.template_code, cmd.template_version)
        code, version = template["code"], template["version"]
        config = await config_of(uow, company_id)
        if config is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        same_version(config, row_version)
        await self._check_placements(uow, company_id, code, version, cmd.placements)
        before = {
            row["account_id"]: row["row_code"] for row in await _statements.placements(uow, company_id, code, version)
        }
        after = {item.account_id: item.row_code for item in cmd.placements}
        if before != after:
            await _statements.replace_placements(uow, company_id, code, version, sorted(after.items()))
            # ردیف پیکربندی نسخهٔ این فهرست را هم نگه می‌دارد، مثل سطح‌های کدینگ
            await update_versioned(
                uow,
                COMPANY_CONFIG,
                id=config["id"],
                expected_version=row_version,
                values={"code_mode": config["code_mode"]},
            )
            changed = {a for a in before.keys() | after.keys() if before.get(a) != after.get(a)}
            audited(
                uow,
                "ledger.report_account_map.updated",
                config["id"],
                company_id,
                template=f"{code}:{version}",
                accounts={str(a): [before.get(a), after.get(a)] for a in sorted(changed)[:_AUDITED]},
                changed=len(changed),
            )
        return await self.placements(uow, company_id, code, version)

    async def _check_placements(
        self, uow: UnitOfWork, company_id: UUID, code: str, version: int, items: Sequence[PlacementIn]
    ) -> None:
        rows = {r["row_code"] for r in await _statements.rows(uow, code, version) if r["row_type"] == "accounts"}
        accounts = await _statements.accounts_of(uow, company_id, {item.account_id for item in items})
        errors: list[FieldError] = []
        seen: set[UUID] = set()
        for index, item in enumerate(items):
            account = accounts.get(item.account_id)
            at = f"/placements/{index}"
            if account is None:
                errors.append(FieldError(pointer=f"{at}/account_id", code=ErrorCode.RESOURCE_NOT_FOUND))
            elif account["kind"] != "posting" or account["account_type"] == "memo":
                errors.append(FieldError(pointer=f"{at}/account_id", code=ErrorCode.LEDGER_ACCOUNT_NOT_POSTABLE))
            elif item.account_id in seen:
                errors.append(FieldError(pointer=f"{at}/account_id", code=ErrorCode.VALIDATION_INVALID))
            if item.row_code not in rows:
                errors.append(FieldError(pointer=f"{at}/row_code", code=ErrorCode.VALIDATION_CHOICE))
            seen.add(item.account_id)
        if errors:
            raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=errors[:100])

    # ------------------------------------------------------------ تطبیق حساب کنترلی

    async def reconcile(self, uow: UnitOfWork, asked: ReportRange) -> ControlReconciliation:
        """ماندهٔ هر حساب کنترلی کنار ریز آن. بخشی که هنوز فعال نیست مقایسه نمی‌شود و همین گفته می‌شود."""
        frame = await open_frame(uow, asked, whole=True)
        chart = await _reports.chart(uow, frame.company_id)
        owners = await _checks.subledger_owners(uow)
        found: dict[UUID, list[ControlDifference]] = {}
        for item in await _checks.control_accounts(uow, frame.company_id, frame.to):
            found.setdefault(item.account_id, []).append(item)
        controls = await _reports.controls(uow, frame.company_id)
        sel = frame.selection(accounts=[row["id"] for row in controls], include_closing=False)
        balances = {m.account_id: m.base.cumulative.net for m in await movements(uow, sel, frame.periods)}
        dims = await _reports.values(uow, {d.dim_value_id for ds in found.values() for d in ds if d.dim_value_id})
        data: list[ControlAccount] = []
        for control in controls:
            node = chart[control["id"]]
            owner = owners.get(control["subledger_kind"])
            compared = compares(owner)
            differences = found.get(node.id, []) if compared else []
            if not compared:
                frame.note("module_inactive", account=f"{node.code} {node.name}")
            data.append(
                ControlAccount(
                    account=ReportAccount(id=node.id, code=node.code, name=node.name),
                    subledger_kind=control["subledger_kind"],
                    owner_module=owner,
                    balance=balances.get(node.id, Decimal(0)),
                    state="not_compared" if not compared else "difference" if differences else "ok",
                    differences=[_difference(d, dims) for d in differences[:MAX_DIFFERENCES] if d.currency],
                    difference_count=len(differences),
                )
            )
        return ControlReconciliation(basis=frame.basis(), data=data)


_AUDITED: Final = 200


def compares(owner: str | None) -> bool:
    """ریز این حساب را ماژولی نگه می‌دارد که در این نسخه کار می‌کند؟

    شناسنامهٔ ماژولی که هنوز ساخته نشده هست ولی هیچ مجوزی ندارد؛ دفترش خالی است و «اختلاف» با آن معنا ندارد.
    """
    return any(spec.name == owner and spec.permissions for spec in installed_modules())


def _template(row: RowMapping) -> StatementTemplate:
    return StatementTemplate(
        code=row["code"],
        version=row["version"],
        kind=row["kind"],
        name=row["name_fa"],
        standard_ref=row["standard_ref"],
        confidence=row["confidence"],
    )


def _checked(frame: Frame, rows: Sequence[StatementRowOut]) -> list[StatementCheck]:
    checks = []
    for row in rows:
        if not row.is_check_row:
            continue
        for difference in (row.value, row.previous):
            if difference:
                frame.note("check_failed", row=row.label, difference=difference)
        value = row.value or Decimal(0)
        checks.append(StatementCheck(row_code=row.row_code, label=row.label, difference=value, ok=not value))
    return checks


def _unplaced(problem: CoverageProblem, chart: Chart, moved: set[UUID] | None) -> UnplacedAccount:
    node = chart[problem.account_id]
    values: dict[str, Any] = {"problem": problem.problem, "rows": sorted(problem.row_codes or ())}
    return UnplacedAccount(
        account=ReportAccount(id=node.id, code=node.code, name=node.name),
        has_balance=moved is not None and node.id in moved,
        **values,
    )


def _difference(item: ControlDifference, dims: Mapping[UUID, RowMapping]) -> ControlDifferenceOut:
    dim = dims.get(item.dim_value_id) if item.dim_value_id else None
    return ControlDifferenceOut(
        dimension=None
        if dim is None
        else ReportDimension(id=dim["target_id"], type_code=dim["type_code"], code=dim["code"], name=dim["name"]),
        currency=item.currency or "",
        ledger=item.gl_base or Decimal(0),
        subledger=item.sub_base or Decimal(0),
        ledger_in_currency=item.gl_txn or Decimal(0),
        subledger_in_currency=item.sub_txn or Decimal(0),
    )
