"""قرارداد نگهداری و حذف برای ماژول‌ها (۰۲ §۵.۱۶). هر ماژول قلاب خودش را در `ModuleSpec.retention` و `.erasure` می‌گذارد.

هر دو قلاب فقط جدول‌های ماژول خودشان را می‌خوانند و می‌نویسند.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol
from uuid import UUID

from pydantic import Field

from hesabketab.contracts.dto import Dto
from hesabketab.core.domain.retention import KeepReason, SubjectType
from hesabketab.kernel.db.uow import UnitOfWork

__all__ = [
    "DataLocation",
    "DataSubject",
    "ErasureHook",
    "ErasureResult",
    "KeepReason",
    "RetentionHook",
    "SubjectType",
]


@dataclass(frozen=True, slots=True)
class DataSubject:
    type: SubjectType
    id: UUID


class DataLocation(Dto):
    """یک جای نگهداری دادهٔ شخص، بی خود داده. همین در برنامهٔ درخواست ذخیره می‌شود."""

    module: str = Field(max_length=40)
    table: str = Field(max_length=130, description="`schema.table`")
    rows: int = Field(ge=0)
    fields: list[str] = Field(max_length=100)
    retention_class: str | None = Field(description="Null when no storage period applies.")
    action: Literal["erase", "keep"]
    reason: KeepReason | None = Field(description="Why it is kept. Null when it is erased.")


class ErasureResult(Dto):
    """نتیجهٔ حذف: چه چیزی پاک شد و چه چیزی با چه دلیلی ماند."""

    erased: list[DataLocation] = Field(max_length=1000)
    kept: list[DataLocation] = Field(max_length=1000)


class RetentionHook(Protocol):
    module: str

    def classes(self) -> Mapping[str, str]:
        """`schema.table` به کد `core.retention_class`. دو جدول با یک کلاس با یک صدا زدن پاک می‌شوند.

        هسته فقط پیوست‌های کلاس `attachment` را پاک می‌کند. ماژولی که برای پیوستش کلاس دیگری می‌گذارد `core.attachment` را
        با همان کلاس این‌جا می‌آورد، چون مبدأ دوره (بسته شدن کار، پایان سال مالی) را فقط خودش می‌داند."""
        ...

    async def purge_expired(self, uow: UnitOfWork, *, cls: str, cutoff: datetime, limit: int) -> int:
        """حداکثر `limit` ردیف کهنه‌تر از `cutoff` را پاک کند و شمارش را بدهد؛ ردیف زیر توقیف منبع یا شخص را رد کند.
        توقیف کسب‌وکار و شرکت را فراخوان سنجیده است."""
        ...


class ErasureHook(Protocol):
    module: str
    subject_types: frozenset[SubjectType]

    async def locate(self, uow: UnitOfWork, subject: DataSubject) -> list[DataLocation]:
        """همهٔ جاهایی که ماژول از این شخص چیزی دارد. فهرست خالی: این شخص را نمی‌شناسد."""
        ...

    async def read(
        self, uow: UnitOfWork, subject: DataSubject, table: str, *, limit: int
    ) -> Sequence[Mapping[str, Any]]:
        """خود داده برای درخواست دسترسی و صدور، فقط ستون‌های `fields` همان جا، تازه‌ترین نخست."""
        ...

    async def apply(self, uow: UnitOfWork, subject: DataSubject, plan: Sequence[DataLocation]) -> ErasureResult:
        """اجرای برنامهٔ تأییدشده در تراکنش فراخوان. وضعیت امروز هم دوباره سنجیده می‌شود: آنچه پس از تأیید نگه‌داشتنی شده
        پاک نمی‌شود."""
        ...
