"""سندهای امضاشدهٔ کانال کنترل، نسخهٔ ۱ (۰۱ D-09، §۵-۱۱؛ ۰۹ §۵-۶؛ ADR 0018).

صفحهٔ کنترل سند را می‌سازد و امضا می‌کند و سلول فقط می‌خواند. `SignedDoc.body` همان متن JCS (RFC 8785) است که امضا روی
بایت‌هایش نشسته، نه یک شیء JSON؛ پس سلول پیش از سنجش امضا هیچ چیز از درون سند نمی‌خواند و `core.tenant_desired_state` همان
متن امضاشده را نگه می‌دارد.

سند تازه‌تر ممکن است فیلدی داشته باشد که سلول قدیمی‌تر نمی‌شناسد. آن فیلد نادیده گرفته می‌شود (نه رد)، چون درستی سند از امضا
می‌آید. فیلد تازه همیشه اختیاری است و معنای فیلدهای موجود عوض نمی‌شود؛ وگرنه `format` تازه لازم است.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, ClassVar, Final, Literal, override
from uuid import UUID

from pydantic import AfterValidator, ConfigDict, Field, StrictBool, StrictInt, StringConstraints, model_validator

from hesabketab.contracts.dto import Dto, IsoTimestamp
from hesabketab.contracts.fiscal import FirstFiscalYear

__all__ = [
    "DRAINED",
    "MAX_LIMIT",
    "RESERVED_PREFIXES",
    "RESERVED_SLUGS",
    "SMS_CREDIT",
    "AnnouncementRef",
    "ControlBody",
    "EntitlementView",
    "ExportPurpose",
    "PlacementView",
    "ProvisionAck",
    "RouteEntry",
    "RoutingSnapshot",
    "SignedDoc",
    "SubscriptionBanner",
    "SupportAssertion",
    "SupportPolicy",
    "TenantDesiredState",
    "TenantExportCommand",
    "TenantProvisionCommand",
    "TenantRunState",
]

MAX_LIMIT = 2**53 - 1  # بزرگ‌ترین عددی که JCS دقیق می‌نویسد
SMS_CREDIT = "credit.sms_parts"  # کلید `credit`: مجموع بخش‌های پیامکی که تا امروز خریده شده، نه ماندهٔ آن
# میزبان‌های خود سامانه؛ آینهٔ CHECK `tenant_slug_not_reserved` در 00_foundation.sql (آزمون برابری را می‌سنجد)
RESERVED_SLUGS = frozenset(
    {
        "activate", "admin", "api", "app", "assets", "auth", "billing", "cdn", "docs", "help", "internal", "login",
        "mail", "ops", "partner", "smtp", "sso", "static", "status", "support", "www",
    }
)  # fmt: skip
RESERVED_PREFIXES = ("hk-", "xn-")


def _unreserved(value: str) -> str:
    if value in RESERVED_SLUGS or value.startswith(RESERVED_PREFIXES):
        raise ValueError(f"the name {value!r} is reserved for the platform")
    return value


Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")]
NewSlug = Annotated[Slug, AfterValidator(_unreserved)]
CellId = Annotated[str, StringConstraints(pattern=r"^(?:local|cell-[a-z0-9-]{1,40})$")]
Key = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*$", max_length=120)]
FeatureKey = Annotated[
    str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+$", max_length=120)
]  # مثل `modules.pos` یا `core.members.active`؛ همان CHECK `core.tenant_entitlement`
Text = Annotated[str, StringConstraints(min_length=1, max_length=200)]
Count = Annotated[StrictInt, Field(ge=0, le=MAX_LIMIT)]
Version = Annotated[StrictInt, Field(ge=1, le=MAX_LIMIT)]
Deployment = Literal["saas_shared", "saas_dedicated", "onprem"]
TenantRunState = Literal["active", "read_only", "suspended", "exporting", "archived"]
ExportPurpose = Literal[
    "backup", "move_to_onprem", "move_to_saas", "move_placement", "offboarding", "archive", "restore_point"
]
# هدف‌هایی که پس از آن این سلول دیگر سرویس نمی‌دهد: مستأجر باید `exporting` و نویسنده‌هایش تخلیه شده باشند (INV-EXP-04)
DRAINED: Final[frozenset[str]] = frozenset({"move_to_onprem", "move_to_saas", "move_placement", "offboarding"})


class SignedDoc(Dto):
    """پاکت هر سند. `format` و `version` بیرونی فقط برای مسیریابی است؛ گیرنده پس از امضا با درون سند می‌سنجد."""

    format: str = Field(max_length=40, pattern=r"^[a-z]+/[0-9]+$")
    version: Version
    body: str = Field(max_length=64 * 1024 * 1024)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    signature: str = Field(max_length=100)  # base64 امضای Ed25519
    kid: str = Field(max_length=80)


class ControlDto(Dto):
    model_config = ConfigDict(extra="ignore")


class ControlBody(ControlDto):
    """پایهٔ متن هر سند. `FORMAT` نوع سند است و در خود متن امضاشده هم هست تا سندی به جای سند دیگر ننشیند."""

    FORMAT: ClassVar[str]

    version: Version

    @property
    def made_at(self) -> datetime:
        """زمان ساخت سند؛ کلید امضا باید در همین لحظه معتبر بوده باشد."""
        raise NotImplementedError


class PlacementView(ControlDto):
    cell_id: CellId
    mode: Literal["shared", "dedicated", "onprem"]
    state: Literal["stable", "moving"] = "stable"


class EntitlementView(ControlDto):
    """قرارداد `core.apply_desired_state`: دقیقاً همین چهار فیلد. پرچم روشن/خاموش است و سقف `limit` دارد."""

    key: FeatureKey
    enabled: StrictBool = True
    limit: Count | None = None  # None: نامحدود، یا پرچم
    enforcement: Literal["hard", "soft"] = "hard"


class SubscriptionBanner(ControlDto):
    plan_code: str = Field(max_length=60)
    covered_through: IsoTimestamp | None = None
    grace_until: IsoTimestamp | None = None
    open_invoices: Count = 0
    portal_url: str | None = Field(default=None, max_length=500)


class SupportPolicy(ControlDto):
    """آنچه طرح مشتری دربارهٔ ورود پشتیبانی می‌گوید؛ سقف‌های پایگاه داده همیشه برقرارند."""

    max_grant_hours: Annotated[StrictInt, Field(ge=1, le=168)] = 168
    grantee_kinds: frozenset[Literal["platform_support", "reseller"]] = Field(
        default=frozenset({"platform_support"}), max_length=2
    )


class SupportAssertion(ControlDto):
    """ادعای یک‌بارمصرف صفحهٔ کنترل برای آغاز جلسهٔ پشتیبانی (۰۲ §۵.۵).

    محتوای یک JWS فشرده است با سرآیند `{"alg": "EdDSA", "kid": …, "typ": "hk-support+jwt"}` و کلید کاربرد `control`.
    زمان‌ها مثل هر JWT ثانیه از مبدأ یونیکس است."""

    iss: Literal["hk-platform"]
    aud: CellId  # سلولی که جلسه در آن باز می‌شود
    jti: UUID
    iat: Count
    exp: Count
    tenant_id: UUID
    grant_id: UUID
    grantee_kind: Literal["platform_support", "reseller"] = "platform_support"
    staff_id: UUID
    staff_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    staff_mfa_at: Count
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=10, max_length=500)]
    ticket_ref: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    mode: Literal["read_only", "read_write"] = "read_only"
    target_user_id: UUID | None = None
    write_approver_staff_id: UUID | None = None
    max_minutes: Annotated[StrictInt, Field(ge=5, le=480)]


class AnnouncementRef(ControlDto):
    id: UUID
    kind: str = Field(max_length=40)
    starts_at: IsoTimestamp | None = None
    ends_at: IsoTimestamp | None = None


class TenantDesiredState(ControlBody):
    """`hkstate/1`: همهٔ آنچه سلول باید دربارهٔ یک مستأجر بداند، کامل (نه تفاوت). نسخه فقط بالا می‌رود."""

    FORMAT: ClassVar[str] = "hkstate/1"

    format: Literal["hkstate/1"] = "hkstate/1"
    tenant_id: UUID
    slug: Slug
    status: TenantRunState
    status_reason: str | None = Field(default=None, max_length=60)
    placement: PlacementView
    entitlements: tuple[EntitlementView, ...] = Field(default=(), max_length=500)
    modules: frozenset[Key] = Field(default=frozenset(), max_length=100)
    packs: frozenset[Key] = Field(default=frozenset(), max_length=100)
    flags: dict[Key, StrictBool] = Field(default_factory=dict, max_length=500)
    subscription: SubscriptionBanner | None = None
    credit: dict[Key, Count] = Field(default_factory=dict, max_length=50)
    support: SupportPolicy = SupportPolicy()
    announcements: tuple[AnnouncementRef, ...] = Field(default=(), max_length=100)
    issued_at: IsoTimestamp
    effective_at: IsoTimestamp

    @property
    @override
    def made_at(self) -> datetime:
        return self.issued_at

    @model_validator(mode="after")
    def _one_row_per_key(self) -> TenantDesiredState:
        keys = [e.key for e in self.entitlements]
        if len(set(keys)) != len(keys):
            raise ValueError("an entitlement key is listed twice")
        return self


class RouteEntry(ControlDto):
    tenant_id: UUID
    cell_id: CellId
    status: Literal["provisioning", "active", "read_only", "suspended", "exporting", "archived"]


class RoutingSnapshot(ControlBody):
    """`hkroute/1`: از نام میزبان به مستأجر. یک سند کامل برای همهٔ سلول‌ها؛ هر فرایند ردیف‌های سلول خودش را برمی‌دارد."""

    FORMAT: ClassVar[str] = "hkroute/1"

    format: Literal["hkroute/1"] = "hkroute/1"
    generated_at: IsoTimestamp
    entries: dict[Slug, RouteEntry] = Field(default_factory=dict, max_length=1_000_000)

    @property
    @override
    def made_at(self) -> datetime:
        return self.generated_at


class _Command(ControlBody):
    """فرمان یک‌بارمصرف سلول. تحویل دوباره بی‌اثر و فرمان منقضی رد است."""

    version: Literal[1] = 1
    command_id: UUID
    cell_id: CellId
    tenant_id: UUID
    issued_at: IsoTimestamp
    expires_at: IsoTimestamp

    @property
    @override
    def made_at(self) -> datetime:
        return self.issued_at


class TenantProvisionCommand(_Command):
    """`tenant.provision`: همان آرگومان‌های `core.provision_tenant`، بستهٔ صنف و نخستین سال مالی شرکت.

    `command_id` کلید idempotency است.
    """

    FORMAT: ClassVar[str] = "hkprovision/1"

    format: Literal["hkprovision/1"] = "hkprovision/1"
    slug: NewSlug
    display_name: Text
    owner_mobile: str = Field(pattern=r"^09[0-9]{9}$")
    owner_name: Text
    company_code: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
    company_name: Text
    locale: Literal["fa-IR", "en-US"] = "fa-IR"
    timezone: str = Field(default="Asia/Tehran", max_length=60)
    deployment: Deployment = "saas_shared"
    industry_packs: tuple[Key, ...] = Field(default=(), max_length=20)
    first_fiscal_year: FirstFiscalYear | None = None  # None: سال شمسی جاری


class TenantExportCommand(_Command):
    """`tenant.export`: ساخت `.hkx`. برای جابه‌جایی و بستن حساب، مستأجر پیش‌تر `exporting` شده و `drain` روشن است."""

    FORMAT: ClassVar[str] = "hkexport/1"

    format: Literal["hkexport/1"] = "hkexport/1"
    purpose: ExportPurpose
    drain: StrictBool = False
    requested_by_staff_id: UUID
    recipient_public_key: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")  # X25519؛ None: رازها صادر نمی‌شود


class ProvisionAck(Dto):
    """پاسخ فرمان ساخت؛ همان محتوای رویداد `core.tenant.provisioned`."""

    command_id: UUID
    tenant_id: UUID
    owner_user_id: UUID
    company_id: UUID
    created: bool  # False: همین فرمان پیش‌تر کامل شده بود
