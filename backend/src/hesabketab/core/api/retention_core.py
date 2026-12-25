"""قلاب‌های نگهداری و حذف خود core: اعلان، پیوست، بستهٔ خروجی و دادهٔ شخصی عضو (۰۲ §۵.۱۶)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, override

from hesabketab.core.api.attachments import AttachmentService
from hesabketab.core.api.retention_hooks import (
    DataLocation,
    DataSubject,
    ErasureHook,
    ErasureResult,
    RetentionHook,
    SubjectType,
)
from hesabketab.core.domain.retention import KeepReason
from hesabketab.core.infra.export import ExportRepository
from hesabketab.core.infra.notifications_runtime import service_runtime
from hesabketab.core.infra.retention_user import USER_PLACES, ExpiredRepository, UserDataRepository, UserPlace
from hesabketab.kernel.db.uow import UnitOfWork

__all__ = ["CoreRetention", "UserErasure"]


class CoreRetention(RetentionHook):
    module = "core"

    def __init__(self) -> None:
        self._rows = ExpiredRepository()

    @override
    def classes(self) -> Mapping[str, str]:
        return {
            "core.notification": "notification",
            "core.attachment": "attachment",
            "core.tenant_export": "tenant_export",
        }

    @override
    async def purge_expired(self, uow: UnitOfWork, *, cls: str, cutoff: datetime, limit: int) -> int:
        match cls:
            case "notification":
                return await self._rows.purge_notifications(uow, cutoff, limit)
            case "attachment":
                files = AttachmentService()
                expired = await self._rows.attachments(uow, cls, cutoff, limit)
                for attachment_id in expired:
                    await files.purge(uow, attachment_id)
                return len(expired)
            case "tenant_export":
                return await self._exports(uow, cutoff, limit)
            case _:
                raise ValueError(f"core has no data of class {cls}")

    @staticmethod
    async def _exports(uow: UnitOfWork, cutoff: datetime, limit: int) -> int:
        """مهلت هر بسته هنگام ساختش نوشته شده است؛ دوره‌ای که بعد کوتاه‌تر شده بسته‌های پیشین را هم می‌برد. ردیف می‌ماند تا
        معلوم باشد چه خروجی‌ای گرفته شده بود."""
        rows = ExportRepository()
        expired = await rows.expired(uow, cutoff, limit)
        await rows.forget(uow, [export_id for export_id, _ in expired])
        vault = service_runtime().export_vault

        async def discard() -> None:
            for _, object_key in expired:
                await vault.delete(object_key)

        uow.run_after_commit(discard)
        return len(expired)


class UserErasure(ErasureHook):
    """عضو کسب‌وکار. حساب ورود مال خود شخص است و این‌جا پاک نمی‌شود؛ ردیف ممیزی و تصمیم تأیید هم سند است و می‌ماند."""

    module = "core"
    subject_types: frozenset[SubjectType] = frozenset({"user"})

    def __init__(self) -> None:
        self._rows = UserDataRepository()

    @override
    async def locate(self, uow: UnitOfWork, subject: DataSubject) -> list[DataLocation]:
        status = await self._rows.status(uow, subject.id)
        if status is None:
            return []
        found = []
        for place in USER_PLACES.values():
            if rows := await self._rows.count(uow, place, subject.id):
                still = KeepReason.ACTIVE_MEMBER if status != "removed" else None
                found.append(_location(place, rows, place.keep or still))
        return found

    @override
    async def read(
        self, uow: UnitOfWork, subject: DataSubject, table: str, *, limit: int
    ) -> Sequence[Mapping[str, Any]]:
        return await self._rows.read(uow, USER_PLACES[table], subject.id, limit)

    @override
    async def apply(self, uow: UnitOfWork, subject: DataSubject, plan: Sequence[DataLocation]) -> ErasureResult:
        approved = {place.table for place in plan if place.action == "erase"}
        erased: list[DataLocation] = []
        kept: list[DataLocation] = []
        for now in await self.locate(uow, subject):
            place = USER_PLACES[now.table]
            if now.action == "keep":
                kept.append(now)
                continue
            if now.table not in approved:
                kept.append(_location(place, now.rows, KeepReason.NOT_APPROVED))
                continue
            done = await self._rows.erase(uow, now.table, subject.id)
            if done:
                erased.append(_location(place, done, None))
            if left := now.rows - done:
                kept.append(_location(place, left, KeepReason.IN_USE))
        return ErasureResult(erased=erased, kept=kept)


def _location(place: UserPlace, rows: int, keep: KeepReason | None) -> DataLocation:
    return DataLocation(
        module="core",
        table=place.name,
        rows=rows,
        fields=list(place.fields),
        retention_class=place.retention_class,
        action="erase" if keep is None else "keep",
        reason=keep,
    )
