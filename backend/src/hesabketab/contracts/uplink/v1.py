"""دستهٔ uplink: `POST /internal/v1/uplink/batches` (۰۱ §۵-۷، ۰۹ §۵-۶-۳؛ INV-OPS-14).

شناسه فقط تابع مستأجر، نوع و مجموعهٔ رویدادهاست، پس فرستادن دوبارهٔ همان مجموعه همان دسته است و صفحهٔ کنترل آن را
بی‌اثر می‌پذیرد. زمان ارسال یا هر فیلد متغیر دیگری در دسته نیست.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Literal
from uuid import UUID, uuid5

from pydantic import Field, JsonValue

from hesabketab.contracts.dto import Dto

__all__ = ["MAX_ITEMS", "NS_HK_UPLINK", "SourceKind", "UplinkBatch", "UplinkKind", "uplink_batch_id"]

# فضای نام ثابت؛ عوض شدنش یعنی دستهٔ تکراری دیگر شناخته نمی‌شود
NS_HK_UPLINK = UUID("4b5e58e4-2116-48ab-895c-821e1f94c750")
MAX_ITEMS = 5000

SourceKind = Literal["cell", "installation"]
UplinkKind = Literal["events", "usage", "health", "moadian_stats", "login_directory", "ack", "usage_report_file"]


def uplink_batch_id(tenant_id: UUID | None, kind: UplinkKind, item_ids: Iterable[UUID]) -> UUID:
    """`item_ids` در هر ترتیبی همان شناسه را می‌دهد. دستهٔ سطح سلول مستأجر ندارد."""
    ids = ",".join(sorted(str(i) for i in item_ids))
    return uuid5(NS_HK_UPLINK, f"{tenant_id or ''}|{kind}|{ids}")


class UplinkBatch(Dto):
    batch_id: UUID
    source_kind: SourceKind
    source_id: str = Field(min_length=1, max_length=64)
    tenant_id: UUID | None
    kind: UplinkKind
    items: tuple[dict[str, JsonValue], ...] = Field(max_length=MAX_ITEMS)
    # Base64 امضای Ed25519 کلید سلول یا نصب روی sha256(JCS(items))
    signature: str = Field(pattern=r"^[A-Za-z0-9+/]{86}==$")
