"""قرارداد ماژول‌ها با صدور و درون‌ریزی `.hkx` (۰۲ §۵.۱۵، ۱۰:C-AS-20؛ ADR 0018).

هر ماژول در `ModuleSpec` می‌گوید چه دارد:

- `export_tables`: جدول‌هایی که خود صادرکننده ردیف‌به‌ردیف می‌برد (`rows`) یا نمی‌برد (`skip`).
- `export_hooks`: یک شیء `ExportHook` برای هر جدول `hook`؛ جدولی که شکل ردیفش در مقصد باید فرق کند یا پرونده و راز دارد.
- `control_totals`: جمع‌هایی که در مبدأ و مقصد باید برابر باشند (تراز، سر زنجیرهٔ ممیزی، شمارندهٔ شماره‌ها).
- `import_hook`: یک شیء `ImportHook` که پس از درج، ناورداهای تریگری ماژول را از نو می‌سنجد؛ در درون‌ریزی هیچ تریگری
  کار نمی‌کند.

همهٔ خروجی یک صدور از یک snapshot است. قلاب فقط می‌خواند، تراکنش باز نمی‌کند و ردیف‌ها را جریانی می‌دهد تا کسب‌وکار بزرگ در
حافظه جمع نشود.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, NamedTuple, Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncConnection

from hesabketab.contracts.control import ExportPurpose

__all__ = [
    "ControlTotals",
    "ExportContext",
    "ExportHook",
    "HookFile",
    "HookInput",
    "HookOutput",
    "ImportConflict",
    "ImportContext",
    "ImportHook",
    "ImportReport",
]


@dataclass(frozen=True, slots=True)
class ExportContext:
    export_id: UUID
    tenant_id: UUID
    purpose: ExportPurpose
    requested_by_user_id: UUID | None  # عضو درخواست‌دهنده، یا
    requested_by_staff_id: UUID | None  # کارمند پلتفرم؛ هر دو None: فرمان خط فرمان روی همین نصب
    recipient_fingerprint: str | None  # None: بسته هیچ رازی نخواهد داشت
    snapshot: str


class ImportContext(NamedTuple):
    import_id: UUID
    tenant_id: UUID
    source_manifest: Mapping[str, Any]
    purpose: str
    check: bool = False  # True: همه‌چیز اجرا و سپس برگردانده می‌شود؛ قلاب چیزی بیرون از پایگاه داده نمی‌نویسد


@dataclass(frozen=True, slots=True)
class HookFile:
    """پرونده‌ای که با بسته می‌رود. `sha256` از محتوای باز است و صادرکننده هنگام نوشتن دوباره می‌سنجد."""

    name: str
    size: int
    sha256: str
    handle: Mapping[str, str] = field(default_factory=dict, repr=False)  # آنچه `read` برای باز کردن لازم دارد


@dataclass(frozen=True, slots=True)
class HookOutput:
    """`lines` و `files` پیش از پایان snapshot خوانده می‌شوند؛ `read` و `secrets` پس از بسته شدن آن.

    پس قلاب فهرست رازها را (به همان شکل مهرشده یا hash) در خود `export` و از همان اتصال می‌خواند و `secrets` فقط بازشان
    می‌کند. رازی که پس از snapshot ساخته شده ردیفی در بسته ندارد و مقصد کل بسته را رد می‌کرد. `read` برای پرونده‌ای که پس
    از snapshot حذف شده `core.export.source_changed` می‌دهد تا بسته از snapshot تازه ساخته شود.

    هر خط یک شیء JSON در یک سطر است؛ بهتر است همان متن `to_jsonb(...)::text` پایگاه داده باشد تا عدد اعشاری از `float`
    نگذرد.
    """

    lines: AsyncIterator[str] | None = None
    files: AsyncIterator[HookFile] | None = None
    read: Callable[[HookFile], AsyncIterator[bytes]] | None = None
    secrets: Callable[[], AsyncIterator[Mapping[str, Any]]] | None = None  # فقط وقتی بسته گیرنده دارد صدا زده می‌شود


@dataclass(frozen=True, slots=True)
class HookInput:
    """همان خروجی قلاب در مقصد، پس از راستی‌آزمایی کامل بسته."""

    lines: Callable[[], Iterator[str]]
    files: Mapping[str, HookFile]
    read: Callable[[str], AsyncIterator[bytes]]
    secrets: Sequence[Mapping[str, Any]] | None  # None: بسته راز ندارد یا کلید گیرنده داده نشده است
    undo: Callable[[Callable[[], Awaitable[None]]], None]  # کاری که اگر تراکنش نهایی نشد باید انجام شود


@dataclass(frozen=True, slots=True)
class ImportConflict:
    """چیزی که درون‌ریزی را نگه نمی‌دارد ولی اجراکننده باید بداند. `subject` شناسه است، نه نام یا شماره."""

    code: str
    subject: UUID


@dataclass(frozen=True, slots=True)
class ImportReport:
    rows: Mapping[str, int] = field(default_factory=dict)  # "schema.table" ← شمار
    files: int = 0
    conflicts: tuple[ImportConflict, ...] = ()

    def plus(self, other: ImportReport) -> ImportReport:
        rows = {name: self.rows.get(name, 0) + other.rows.get(name, 0) for name in {**self.rows, **other.rows}}
        return ImportReport(rows, self.files + other.files, (*self.conflicts, *other.conflicts))


class ExportHook(Protocol):
    @property
    def name(self) -> str:
        """`core.identity`؛ نام پروندهٔ قلاب در بسته."""

    @property
    def tables(self) -> tuple[str, ...]:
        """جدول‌های `hook` رجیستری که این قلاب می‌برد."""

    async def export(self, conn: AsyncConnection, ctx: ExportContext) -> HookOutput: ...

    async def import_(self, conn: AsyncConnection, ctx: ImportContext, data: HookInput) -> ImportReport:
        """اتصال `hk_migrator` است و تریگر و RLS کار نمی‌کنند: `tenant_id` هر ردیف را از `ctx` بگذارید، نه از خط."""
        ...


class ControlTotals(Protocol):
    @property
    def key(self) -> str:
        """`ledger.trial_balance`."""

    async def compute(self, conn: AsyncConnection, tenant_id: UUID) -> list[dict[str, Any]]:
        """ترتیب ثابت و مبلغ به رشته؛ دو سوی بسته متن به متن مقایسه می‌شوند."""
        ...


class ImportHook(Protocol):
    async def verify(self, conn: AsyncConnection, ctx: ImportContext) -> None:
        """بازسازی دادهٔ مشتق و سنجش ناورداهای ماژول؛ پیش از `core.import_verify`. شکست با هر استثنا همه را
        برمی‌گرداند."""
        ...
