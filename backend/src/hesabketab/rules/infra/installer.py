"""نوشتن بسته در جدول‌های سراسری `rules.*` با نقش `hk_migrator`. قاعده‌ها را تریگرهای `50_compliance.sql` اجرا می‌کنند."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Integer, Interval, Uuid, bindparam, func, insert, select, text, update
from sqlalchemy.engine import RowMapping
from sqlalchemy.ext.asyncio import AsyncConnection

from hesabketab.rules.domain.evaluation import PackageRef, ParamDef, RuleData, RuleTable
from hesabketab.rules.domain.golden import GoldenReport, GoldenTest
from hesabketab.rules.domain.package import HkrulesPayload
from hesabketab.rules.infra.base import definition_of, load_package_values
from hesabketab.rules.infra.tables_base import (
    GOLDEN_RUN,
    GOLDEN_TEST,
    PACKAGE,
    PACKAGE_EVENT,
    PARAM_DEF,
    PARAM_VALUE,
)

__all__ = ["PackageStore"]

_P = PACKAGE.c
_LOCK_SPACE = 0x686B7275  # «hkru»: فضای قفل advisory نصب بسته
_VALUES_PER_INSERT = 500
_APP_VERSION = text("SELECT app_version FROM core.deployment_info")
_FAN_OUT = text("SELECT rules.package_fanout(:event_id, :batch)").bindparams(
    bindparam("event_id", type_=Uuid), bindparam("batch", type_=Integer)
)
_FAILURE_FAN_OUT = text("SELECT rules.golden_failure_fanout(:run_id, :batch)").bindparams(
    bindparam("run_id", type_=Uuid), bindparam("batch", type_=Integer)
)
# رویدادی که از این جوان‌تر است هنوز در هیچ کسب‌وکاری پاک نشده؛ پیرتر از آن «نرسیده» را از «رسیده و پاک‌شده» نمی‌شود شناخت
_NEWS_KEPT = text("SELECT min_period FROM core.retention_class WHERE code = 'outbox'").columns(min_period=Interval)


class PackageStore:
    async def lock(self, conn: AsyncConnection, code: str) -> None:
        """دو نصب هم‌زمان یک کد پشت سر هم اجرا می‌شوند؛ قفل با تراکنش آزاد می‌شود."""
        await conn.execute(select(func.pg_advisory_xact_lock(_LOCK_SPACE, func.hashtext(code))))

    async def engine_version(self, conn: AsyncConnection) -> str | None:
        return (await conn.execute(_APP_VERSION)).scalar_one_or_none()

    async def catalog(self, conn: AsyncConnection) -> tuple[dict[str, ParamDef], frozenset[str]]:
        rows = (await conn.execute(select(PARAM_DEF))).mappings().all()
        return (
            {row["key"]: definition_of(row) for row in rows},
            frozenset(row["key"] for row in rows if row["deprecated_at"] is not None),
        )

    async def find(self, conn: AsyncConnection, package_id: UUID) -> RowMapping | None:
        return (await conn.execute(select(PACKAGE).where(_P.id == package_id))).mappings().one_or_none()

    async def of_code(self, conn: AsyncConnection, code: str) -> list[RowMapping]:
        return list((await conn.execute(select(PACKAGE).where(_P.code == code))).mappings())

    async def active(self, conn: AsyncConnection) -> list[RowMapping]:
        return list((await conn.execute(select(PACKAGE).where(_P.status == "active").order_by(_P.code))).mappings())

    async def active_of(self, conn: AsyncConnection, code: str) -> RowMapping | None:
        found = select(PACKAGE).where(_P.code == code, _P.status == "active")
        return (await conn.execute(found)).mappings().one_or_none()

    async def insert(self, conn: AsyncConnection, payload: HkrulesPayload, *, via: str) -> None:
        c = payload.content
        await conn.execute(
            insert(PACKAGE).values(
                id=c.package_id, code=c.code, jurisdiction=c.jurisdiction, version=c.version, seq=c.seq,
                covers_from=c.covers_from, covers_to=c.covers_to, status="installing",
                min_engine_version=c.min_engine_version, payload_sha256=payload.payload_sha256,
                hksb_sha256=payload.hksb_sha256, signer_kid=payload.signer_kid, published_at=payload.published_at,
                authored_by=c.authored_by, approved_by=list(c.approved_by), review_due_on=c.review_due_on,
                changelog_fa=c.changelog_fa, installed_via=via,
            )
        )  # fmt: skip
        values = [
            {
                "package_id": c.package_id, "key": v.key, "qualifier": v.qualifier, "effective_from": v.effective_from,
                "effective_to": v.effective_to, "value": v.value, "approved_on": v.approved_on,
                "source_ref": v.source_ref, "source_url": v.source_url,
                "source_doc_sha256": bytes.fromhex(v.source_doc_sha256) if v.source_doc_sha256 else None,
                "confidence": v.confidence, "verified_official": v.verified_official, "note_fa": v.note_fa,
            }
            for v in c.values
        ]  # fmt: skip
        for start in range(0, len(values), _VALUES_PER_INSERT):
            await conn.execute(insert(PARAM_VALUE).values(values[start : start + _VALUES_PER_INSERT]))
        await conn.execute(
            insert(GOLDEN_TEST).values(
                [
                    {
                        "package_id": c.package_id, "code": t.code, "calculator": t.calculator, "as_of": t.as_of,
                        "input": t.input, "expected": t.expected, "signed_by": t.signed_by,
                    }
                    for t in c.golden_tests
                ]
            )
        )  # fmt: skip
        await self.set_status(conn, c.package_id, "installed")

    async def set_status(self, conn: AsyncConnection, package_id: UUID, status: str, reason: str | None = None) -> None:
        values: dict[str, Any] = {"status": status} | ({"end_reason": reason} if reason is not None else {})
        await conn.execute(update(PACKAGE).where(_P.id == package_id).values(**values))

    # ------------------------------------------------------------ آزمون طلایی

    async def tests(self, conn: AsyncConnection, package_id: UUID) -> list[GoldenTest]:
        t = GOLDEN_TEST.c
        columns = (t.code, t.calculator, t.as_of, t.input, t.expected)
        rows = await conn.execute(select(*columns).where(t.package_id == package_id).order_by(t.code))
        return [GoldenTest(**row) for row in rows.mappings()]

    async def table_for(self, conn: AsyncConnection, package: RowMapping) -> RuleTable:
        """نمایی که پس از فعال شدن همین بسته برقرار است: خود بسته به‌جای نسخهٔ فعال همان کد، و بسته‌های فعال کدهای دیگر."""
        data = RuleData(defs=(await self.catalog(conn))[0], whole_catalog=True)
        data.packages = {definition.package_code: None for definition in data.defs.values()}
        others = [row for row in await self.active(conn) if row["code"] != package["code"]]
        for row in [*others, package]:
            ref = PackageRef(row["id"], row["code"], row["version"], row["seq"], row["covers_from"], row["covers_to"])
            await load_package_values(conn, data, ref)
        for key in data.defs:
            data.loaded(key)  # کلیدی که بستهٔ فعال ندارد هم «بار شده» است: پاسخش نبود مقدار است
        return RuleTable(data)

    async def record_run(
        self,
        conn: AsyncConnection,
        package_id: UUID,
        *,
        engine: str,
        runner: str,
        report: GoldenReport,
        started: datetime,
    ) -> UUID:
        run = insert(GOLDEN_RUN).values(
            package_id=package_id, engine_version=engine, runner=runner, total=report.total, passed=report.passed,
            failed=report.failed, outcome="passed" if report.ok else "failed", failures=list(report.failures),
            started_at=started, finished_at=func.clock_timestamp(),
        )  # fmt: skip
        run_id: UUID = (await conn.execute(run.returning(GOLDEN_RUN.c.id))).scalar_one()
        return run_id

    async def passed_on(self, conn: AsyncConnection, package_id: UUID, engine: str) -> bool:
        r = GOLDEN_RUN.c
        found = select(r.id).where(r.package_id == package_id, r.engine_version == engine, r.outcome == "passed")
        return (await conn.execute(found.limit(1))).scalar_one_or_none() is not None

    # ------------------------------------------------------------ خبر فعال شدن

    async def activation_event(self, conn: AsyncConnection, package_id: UUID) -> UUID | None:
        e = PACKAGE_EVENT.c
        found = select(e.id).where(e.package_id == package_id, e.to_status == "active").order_by(e.id.desc()).limit(1)
        return (await conn.execute(found)).scalar_one_or_none()

    async def fresh_activations(self, conn: AsyncConnection) -> list[UUID]:
        """فعال شدن هر بستهٔ فعال، تا وقتی می‌شود گفت خبرش به کدام کسب‌وکار نرسیده است. هر بسته یک بار فعال می‌شود."""
        e = PACKAGE_EVENT.c
        news = (
            select(e.id)
            .join_from(PACKAGE_EVENT, PACKAGE, _P.id == e.package_id)
            .where(_P.status == "active", e.to_status == "active")
            .where(e.occurred_at > func.now() - _NEWS_KEPT.scalar_subquery())
        )
        return list((await conn.execute(news.order_by(e.id))).scalars())

    async def fan_out_failure(self, conn: AsyncConnection, run_id: UUID, batch: int) -> int:
        return int((await conn.execute(_FAILURE_FAN_OUT, {"run_id": run_id, "batch": batch})).scalar_one())

    async def fan_out(self, conn: AsyncConnection, event_id: UUID, batch: int) -> int:
        return int((await conn.execute(_FAN_OUT, {"event_id": event_id, "batch": batch})).scalar_one())
