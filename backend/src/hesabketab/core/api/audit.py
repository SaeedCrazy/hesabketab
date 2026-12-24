"""ممیزی (۰۲ §۵.۶، §۵.۷، §۵.۸): دیدن رد کارها، راستی‌آزمایی زنجیره، checkpoint و خروجی قابل سنجش بیرون از سامانه.

نوشتن ردیف کار `UnitOfWork.record_audit` است و این‌جا نیست. راستی‌آزمایی دو پیاده‌سازی جدا دارد: `AuditService.verify` تابع
SQL را صدا می‌زند و `verify_chain` پایتون خالص است؛ `hk verify audit` فقط دومی را به کار می‌برد.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from contextlib import aclosing
from datetime import time
from typing import Any, Literal, Self, cast, override
from uuid import UUID

import structlog
from pydantic import AwareDatetime, Field, JsonValue, StrictBool, StrictInt, field_serializer
from sqlalchemy import RowMapping, Select
from sqlalchemy.ext.asyncio import AsyncEngine

from hesabketab.contracts.dto import Dto
from hesabketab.contracts.events.core import AuditChainBroken, AuditCheckpointCreated
from hesabketab.core.api.authz import ScopeColumns, ScopedQuery
from hesabketab.core.api.settings import SettingKey
from hesabketab.core.domain.audit import (
    AuditRow,
    ChainHead,
    ChainProblem,
    ChainVerifier,
    ExportFileError,
    Verdict,
    export_footer,
    export_header,
    export_row,
    genesis_hash,
    ip_text,
    verify_chain,
    verify_file,
)
from hesabketab.core.domain.settings import Level
from hesabketab.core.infra.audit import AuditRepository, CheckpointRow, HoursRule, outside_hours
from hesabketab.core.infra.settings import SettingsRepository
from hesabketab.core.infra.tables_audit import AUDIT_LOG
from hesabketab.kernel.context import TenantRef
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork
from hesabketab.kernel.http.authorizer import ScopeRef, current_authorizer
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError
from hesabketab.kernel.time.clock import Clock, SystemClock

__all__ = [
    "AuditCheckpointOut",
    "AuditEntryDetail",
    "AuditEntryOut",
    "AuditExportIn",
    "AuditProblem",
    "AuditRow",
    "AuditService",
    "AuditVerifyIn",
    "AuditVerifyReport",
    "ChainProblem",
    "ExportFileError",
    "Verdict",
    "audited_tenants",
    "verify_chain",
    "verify_file",
    "verify_stored",
]

READ = "core.audit.read"
EXPORT = "core.audit.export"
_ENTRIES = ScopedQuery(READ, ScopeColumns(company_id=AUDIT_LOG.c.company_id, branch_id=AUDIT_LOG.c.branch_id))
MAX_PROBLEMS = 100  # زنجیرهٔ سراسر خراب میلیون‌ها ناهمخوانی دارد؛ شمارش کامل می‌آید و فهرست فقط آغاز آن است
MAX_EXPORT_ROWS = 20_000
MAX_EXPORT_BYTES = 32 * 1024 * 1024
log = structlog.get_logger(__name__)


# ---------------------------------------------------------------- ورودی و خروجی


class AuditEntryOut(Dto):
    """یک رد کار. `actor_kind = assistant` یعنی دستیار به نیابت از `actor_user_id`."""

    id: UUID
    seq: int
    occurred_at: AwareDatetime
    recorded_at: AwareDatetime
    actor_kind: str
    actor_user_id: UUID | None
    act_staff_id: UUID | None = Field(description="Platform support member who acted for the user.")
    impersonation_session_id: UUID | None
    api_key_id: UUID | None
    device_id: UUID | None
    request_id: str | None
    ip: str | None
    user_agent: str | None
    action: str
    resource_type: str | None
    resource_id: UUID | None
    company_id: UUID | None
    branch_id: UUID | None
    outcome: Literal["success", "denied", "failed"]
    reason: str | None

    @classmethod
    def from_row(cls, row: Mapping[Any, Any] | RowMapping) -> Self:
        return cls(**_shown(cls, row))


class AuditEntryDetail(AuditEntryOut):
    session_id: UUID | None
    details: dict[str, JsonValue]
    details_sha256: str
    prev_hash: str
    row_hash: str

    @classmethod
    @override
    def from_row(cls, row: Mapping[Any, Any] | RowMapping) -> Self:
        values = _shown(cls, row)
        # عدد اعشاری در متن ذخیره‌شده فقط به شکل رشته به مرورگر می‌رسد
        values["details"] = json.loads(values["details"], parse_float=str)
        return cls(**values | {name: values[name].hex() for name in ("details_sha256", "prev_hash", "row_hash")})


def _shown(model: type[Dto], row: Mapping[Any, Any] | RowMapping) -> dict[str, Any]:
    values = {name: row[name] for name in model.model_fields}
    return values | {"ip": None if row["ip"] is None else ip_text(row["ip"])}


class AuditVerifyIn(Dto):
    full: StrictBool = Field(
        default=False, description="Check the whole chain, not only what is new since the last check."
    )


class AuditProblem(Dto):
    seq: int
    problem: str


class AuditVerifyReport(Dto):
    """نتیجهٔ راستی‌آزمایی یک بازه. `problems` فقط ناهمخوانی‌های نخست است و `problem_count` همهٔ آن‌ها."""

    chain_no: int
    from_seq: int
    to_seq: int | None = Field(description="Null means up to the head of the chain.")
    problem_count: int
    problems: list[AuditProblem]

    @property
    def ok(self) -> bool:
        return self.problem_count == 0


class AuditAnchorOut(Dto):
    """جایی بیرون از این پایگاه داده که hash این checkpoint در آن مانده است."""

    target: str
    anchor_ref: str
    published_at: AwareDatetime


class AuditCheckpointOut(Dto):
    id: UUID
    seq: int
    row_hash: str
    verified_from_seq: int
    result: Literal["ok", "broken"]
    problem_count: int
    problems: list[AuditProblem]
    verified_at: AwareDatetime
    anchors: list[AuditAnchorOut]

    @classmethod
    def from_row(cls, row: Mapping[Any, Any] | RowMapping) -> Self:
        found = row["problems"]
        return cls(
            id=row["id"],
            seq=row["seq"],
            row_hash=row["row_hash"].hex(),
            verified_from_seq=row["verified_from_seq"],
            result=row["result"],
            problem_count=len(found),
            problems=[AuditProblem(seq=p["seq"], problem=p["problem"]) for p in found[:MAX_PROBLEMS]],
            verified_at=row["verified_at"],
            anchors=[AuditAnchorOut(**anchor) for anchor in row["anchors"]],
        )


class AuditExportIn(Dto):
    from_seq: StrictInt = Field(default=1, ge=1, le=2**53 - 1)
    to_seq: StrictInt | None = Field(default=None, ge=1, le=2**53 - 1, description="Null means up to the newest entry.")


# ---------------------------------------------------------------- سرویس


class BusinessHours(Dto):
    """`core.audit.business_hours`. آغاز و پایان برابر یعنی همهٔ روز؛ پایان زودتر از آغاز یعنی شیفت شب."""

    start: time
    end: time
    weekend: list[int]  # شمارهٔ ISO روز هفته؛ ۵ جمعه است

    @field_serializer("start", "end")
    def _hour_and_minute(self, value: time) -> str:
        """همان شکلی که طرح JSON این تنظیم می‌پذیرد (بی ثانیه)."""
        return f"{value:%H:%M}"


BUSINESS_HOURS = SettingKey.json("core.audit.business_hours", BusinessHours)


class AuditService:
    def __init__(
        self,
        repository: AuditRepository | None = None,
        settings: SettingsRepository | None = None,
        clock: Clock | None = None,
    ) -> None:
        self._clock = clock or SystemClock()
        self._audit = repository or AuditRepository()
        self._settings = settings or SettingsRepository()

    # ------------------------------------------------------------ دیدن

    async def list_entries(self, uow: UnitOfWork, *, outside_business_hours: bool | None = None) -> Select[Any]:
        """رد کارها در دامنهٔ مجاز کاربر. کسی که به یک شرکت یا شعبه محدود است ردهای بی شرکت را نمی‌بیند."""
        stmt = await _ENTRIES.apply(uow, self._audit.entries())
        if outside_business_hours is None:
            return stmt
        outside = outside_hours(*await self._hours(uow))
        return stmt.where(outside if outside_business_hours else ~outside)

    async def get(self, uow: UnitOfWork, entry_id: UUID) -> AuditEntryDetail:
        found = await uow.session.execute(await _ENTRIES.apply(uow, self._audit.entry(entry_id)))
        row = found.mappings().one_or_none()
        if row is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return AuditEntryDetail.from_row(row)

    def checkpoints(self) -> Select[Any]:
        return self._audit.checkpoints()

    async def _hours(self, uow: UnitOfWork) -> tuple[list[HoursRule], HoursRule]:
        key = BUSINESS_HOURS.name
        definition = await self._settings.definition(uow, key)
        if definition is None:
            raise LookupError(f"setting {key} is not in core.setting_def")
        rules = [
            _hours_rule(stored.value, stored.scope.company_id, stored.scope.branch_id)
            for stored in await self._settings.every(uow, key)
            if stored.scope.level is not Level.USER
        ]
        return rules, _hours_rule(definition.default_value)

    # ------------------------------------------------------------ راستی‌آزمایی

    async def verify(
        self, uow: UnitOfWork, *, chain_no: int = 0, from_seq: int = 1, to_seq: int | None = None
    ) -> AuditVerifyReport:
        """راستی‌آزمایی همین حالا با `core.audit_verify`؛ برای زنجیرهٔ بلند `request_verification` را به کار ببرید."""
        verdict = await self._audit.verify(uow, chain_no=chain_no, from_seq=from_seq, to_seq=to_seq, limit=MAX_PROBLEMS)
        return AuditVerifyReport(
            chain_no=chain_no,
            from_seq=from_seq,
            to_seq=to_seq,
            problem_count=verdict.count,
            problems=[AuditProblem(seq=p.seq, problem=p.problem) for p in verdict.first],
        )

    async def create_checkpoint(self, uow: UnitOfWork, *, full: bool = False) -> AuditCheckpointOut | None:
        """از آخرین checkpoint سالم (یا با `full` از آغاز) تا سر زنجیره را می‌سنجد و نتیجه را ثبت می‌کند.

        None یعنی یا هنوز ردی نیست، یا آخرین ردیف‌ها چنان حذف شده‌اند که ردیفی برای checkpoint نمانده است؛ در حالت دوم هم
        هشدار `core.audit.chain_broken` می‌رود.
        """
        row: CheckpointRow | None = None
        try:
            async with uow.savepoint():
                row = await self._audit.create_checkpoint(uow, full=full)
        except ProblemError as exc:
            if exc.code is not ErrorCode.AUDIT_CHECKPOINT_MISMATCH:
                raise
        if row is None:
            report = await self.verify(uow)
            if not report.ok:
                head = await self._audit.head(uow.session)
                self._alarm(uow, report.problem_count, report.problems[0], head.last_hash)
            return None
        checkpoint = AuditCheckpointOut.from_row(
            {name: getattr(row, name) for name in _CHECKPOINT_FIELDS} | {"anchors": []}
        )
        uow.record_event(
            AuditCheckpointCreated(chain_no=0, seq=checkpoint.seq, hash=checkpoint.row_hash, result=checkpoint.result),
            aggregate_type="core.audit_checkpoint",
            aggregate_id=checkpoint.id,
            company_id=None,
        )
        if checkpoint.problems:
            self._alarm(uow, checkpoint.problem_count, checkpoint.problems[0], cast("bytes", row.row_hash))
        return checkpoint

    @staticmethod
    def _alarm(uow: UnitOfWork, count: int, first: AuditProblem, head_hash: bytes | None) -> None:
        uow.record_event(
            AuditChainBroken(
                chain_no=0,
                seq=first.seq,
                hash=None if head_hash is None else head_hash.hex(),
                problem=first.problem,
                problem_count=count,
            ),
            aggregate_type="core.tenant",
            aggregate_id=uow.tenant_id,
            company_id=None,
        )
        log.critical(
            "audit_chain_broken",
            tenant_id=str(uow.tenant_id),
            seq=first.seq,
            problem=first.problem,
            problem_count=count,
        )

    # ------------------------------------------------------------ خروجی

    async def export(self, uow: UnitOfWork, body: AuditExportIn) -> bytes:
        """یک سطر JSON برای هر ردیف با متن متعارف و hashها؛ گیرنده بی دسترسی به سامانه درستی آن را می‌سنجد.

        زنجیره ردیف‌های همهٔ شرکت‌ها را با هم دارد، پس جز مجوز خروجی خواندن ممیزی بی قید شرکت و شعبه هم لازم است.
        خروجی سقف دارد. سطر آخر می‌گوید آیا ردیف دیگری مانده است (`more`)؛ خروجی بعدی از شمارهٔ پس از آخرین ردیف است.
        """
        for permission in (EXPORT, READ):
            await current_authorizer().require(uow, permission, ScopeRef())
        if body.to_seq is not None and body.to_seq < body.from_seq:
            raise _bad_range("/to_seq")
        if body.from_seq > (await self._audit.head(uow.session)).last_seq + 1:
            raise _bad_range("/from_seq")  # پیوند ردیف پیشین در دست نیست و گیرنده فایل را «دست‌خورده» می‌خواند
        prev_hash = await self._previous_hash(uow, body.from_seq)
        marks = await self._audit.checkpoint_hashes(uow.session, from_seq=body.from_seq - 1)
        lines: list[bytes] = []
        size, last_seq, more, head = 0, body.from_seq - 1, False, ChainHead(0, None)
        found = self._audit.chain(uow.session, from_seq=body.from_seq, to_seq=body.to_seq, limit=MAX_EXPORT_ROWS + 1)
        async with aclosing(found) as stream:
            async for current, row in stream:
                head = current
                if row is None:
                    break
                line = export_row(row)
                if len(lines) == MAX_EXPORT_ROWS or (lines and size + len(line) > MAX_EXPORT_BYTES):
                    more = True
                    break
                lines.append(line)
                size += len(line)
                last_seq = row.seq
        to_head = not more and (body.to_seq is None or body.to_seq >= head.last_seq)
        header = export_header(
            uow.tenant_id, from_seq=body.from_seq, prev_hash=prev_hash, exported_at=self._clock.now()
        )
        footer = export_footer(
            rows=len(lines),
            to_seq=None if to_head else last_seq if more else body.to_seq,
            head=head if to_head else None,
            checkpoints=[(seq, stored) for seq, stored in marks if to_head or seq <= last_seq],
            more=more,
        )
        details = {"from_seq": body.from_seq, "to_seq": last_seq, "rows": len(lines)}
        uow.record_audit(AuditEntry(action="core.audit.export", resource_type="core.audit_log", details=details))
        return b"".join([header, *lines, footer])

    async def _previous_hash(self, uow: UnitOfWork, from_seq: int) -> bytes | None:
        if from_seq == 1:
            return genesis_hash(uow.tenant_id)
        return await self._audit.row_hash(uow.session, from_seq - 1)


def _bad_range(pointer: str) -> ProblemError:
    code = ErrorCode.AUDIT_RANGE_INVALID
    return ProblemError(code, errors=[FieldError(pointer=pointer, code=code)])


_CHECKPOINT_FIELDS = ("id", "seq", "row_hash", "verified_from_seq", "result", "problems", "verified_at")


def _hours_rule(value: Any, company_id: UUID | None = None, branch_id: UUID | None = None) -> HoursRule:
    hours = BUSINESS_HOURS.parse(value)
    return HoursRule(hours.start, hours.end, tuple(hours.weekend), company_id, branch_id)


# ---------------------------------------------------------------- راستی‌آزمایی مستقل


async def verify_stored(uow: UnitOfWork, repository: AuditRepository | None = None) -> Verdict:
    """همهٔ زنجیرهٔ مستأجر جاری را ردیف‌به‌ردیف می‌خواند و بی هیچ تابع SQL می‌سنجد (`hk verify audit`)."""
    audit = repository or AuditRepository()
    # اول checkpointها: هر checkpointی که حالا هست ردیفش هم حالا هست، پس نوشتن هم‌زمان ناهمخوانی دروغین نمی‌سازد
    verifier = ChainVerifier(uow.tenant_id, checkpoints=await audit.checkpoint_hashes(uow.session))
    head = ChainHead(0, None)
    async with aclosing(audit.chain(uow.session)) as stream:
        async for current, row in stream:
            head = current
            if row is not None:
                verifier.feed(row)
    problems = tuple(verifier.finish(head))
    return Verdict(uow.tenant_id, verifier.rows, 1, verifier.last_seq, problems)


async def audited_tenants(dispatcher: AsyncEngine, *, cell_id: str) -> list[TenantRef]:
    """همهٔ مستأجرهای این سلول، با هر وضعیتی؛ ممیزی مستأجر بایگانی‌شده هم باید سالم بماند."""
    async with dispatcher.connect() as conn:
        return await AuditRepository().tenants(conn, cell_id=cell_id)
