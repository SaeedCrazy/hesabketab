"""پیکربندی لایه‌ای (۰۱ D-18، §۵-۲۰).

ترتیب اولویت: پیش‌فرض کد ← فایل TOML (`/etc/hesabketab/hesabketab.toml` یا مسیر `HK_CONFIG_FILE`) ← متغیرهای `HK_*`
(جداکنندهٔ تودرتو `__`) ← آرگومان صریح (فقط CLI و آزمون). پیکربندی نامعتبر یعنی برنامه شروع نمی‌شود.

فیلدهای راز از نوع `SecretRef` هستند و خود راز را نگه نمی‌دارند (`kernel/secret_ref.py`).
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator, Mapping
from ipaddress import ip_address
from pathlib import Path
from typing import Literal, Self, override
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from psycopg import Error as PsycopgError
from psycopg.conninfo import conninfo_to_dict
from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, JsonValue, model_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

from hesabketab.kernel.http.settings import HttpSettings
from hesabketab.kernel.modules import HTTP_ROLES, PLANE_ROLES, Plane, Role
from hesabketab.kernel.secret_ref import SecretRef, SecretResolutionError
from hesabketab.kernel.security.local_keys import DEFAULT_MASTER_KEY_FILE

__all__ = [
    "DEFAULT_CONFIG_FILE",
    "DEFAULT_ROUTING_FILE",
    "ControlSettings",
    "DbSettings",
    "Deployment",
    "EmailSettings",
    "InsecureDatabaseConnectionError",
    "InternalListenerSettings",
    "KmsSettings",
    "ObjectStoreSettings",
    "PublicSettings",
    "SecretRef",
    "SecretResolutionError",
    "Settings",
    "SigningSettings",
    "SmsProviderSettings",
    "SmsSettings",
    "check_dsn_transport",
]

Deployment = Literal["saas", "onprem", "edge", "dev", "test"]
DEFAULT_CONFIG_FILE = Path("/etc/hesabketab/hesabketab.toml")
DEFAULT_ROUTING_FILE = Path("/var/lib/hesabketab/routing.json")
_DEV_DEPLOYMENTS: frozenset[str] = frozenset({"dev", "test"})
_HOST_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$")


class InsecureDatabaseConnectionError(ValueError):
    """اتصال پایگاه داده قاعدهٔ انتقال امن پروفایل را ندارد (INV-SEC-01)."""


# hide_input_in_errors: مقدار نادرست یک فیلد راز معمولاً خود راز است (DSN با رمز به‌جای SecretRef) و نباید در متن
# ValidationError، خروجی CLI یا traceback کارخانهٔ uvicorn بیاید.
_MODEL_CONFIG = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)


class DbSettings(BaseModel):
    """اتصال‌های یک پایگاه داده (۰۱ §۵-۲۰)."""

    model_config = _MODEL_CONFIG

    url_primary: SecretRef
    url_replica: SecretRef | None = None
    url_direct: SecretRef | None = None  # LISTEN و migrate (بدون PgBouncer؛ ۰۱ §۵-۵-ب)
    url_dispatcher: SecretRef | None = None  # نقش hk_dispatcher برای worker و scheduler (۰۱ §۵-۵-ب)
    pool_size: int = Field(default=10, ge=1, le=200)
    via_pgbouncer: bool = False
    prepare_threshold: int | None = Field(default=5, ge=0)  # None = غیرفعال (ADR 0001)


class KmsSettings(BaseModel):
    model_config = _MODEL_CONFIG

    kind: Literal["openbao", "local"] = "local"
    master_key_file: Path = DEFAULT_MASTER_KEY_FILE  # فقط local؛ پرونده را `hk keys init-master` می‌سازد


class ObjectStoreSettings(BaseModel):
    model_config = _MODEL_CONFIG

    kind: Literal["s3", "fs"] = "fs"
    fs_root: Path = Path("/var/lib/hesabketab/files")


class SigningSettings(BaseModel):
    """اعتماد به فایل‌های امضاشدهٔ آفلاین (`.hkrules` و مانند آن). ریشه‌ها درون برنامه‌اند، نه در پیکربندی."""

    model_config = _MODEL_CONFIG

    keyring_file: Path = Path("/var/lib/hesabketab/keyring.json")  # آخرین keyring پذیرفته؛ نصب‌کننده می‌نویسد
    development_roots_file: Path | None = None  # فقط dev و test؛ در deploymentهای دیگر خواندنش خطاست
    # کلید خصوصی همین نصب با کاربرد `export`: مانیفست `.hkx` را امضا می‌کند. None: این نصب خروجی کامل نمی‌سازد (ADR 0018)
    export_key_file: Path | None = None


class SmsProviderSettings(BaseModel):
    """یک سرویس‌دهندهٔ پیامک. آداپتر آن (`integrations.infra.sms`) عمومی است و شکل درخواست و پاسخ را از این‌جا می‌خواند.

    در نشانی، سرآیند و بدنه این نام‌ها پر می‌شوند: `{to}`، `{key}` (کلید یکتای پیام)، `{sender}`، `{credential}`؛ در پیام
    الگودار `{pattern}` و `{param.<نام>}`، و در پیام متنی `{text}`. برگی از بدنه که تمامش `{params}` است شیء متغیرها و
    `{params:name:value}` فهرست `[{"name": …, "value": …}]` می‌شود.
    """

    model_config = _MODEL_CONFIG

    credential: SecretRef
    sender: str = Field(default="", max_length=32)  # شمارهٔ خط
    headers: dict[str, str] = Field(default_factory=dict)
    encoding: Literal["json", "form"] = "json"
    pattern_url: str
    pattern_body: dict[str, JsonValue]
    patterns: dict[str, str]  # نام الگو در برنامه ← کد همان الگو نزد سرویس‌دهنده
    text_url: str
    text_body: dict[str, JsonValue]
    accepted_path: str | None = None  # جای نتیجه در پاسخ 2xx، مثل `return.status`؛ None: خود 2xx یعنی پذیرفته
    accepted_values: tuple[str, ...] = ()
    message_id_path: str | None = None
    lookup_url: str | None = None  # GET؛ «پیام با این کلید را گرفته‌ای؟». بی آن، پیام بی‌پاسخ دوباره فرستاده نمی‌شود
    lookup_path: str | None = None  # جایی از پاسخ که فقط برای پیام موجود پر است
    timeout_s: int = Field(default=4, ge=1, le=8)
    single_part_chars: int = Field(default=70, ge=1, le=160)
    multi_part_chars: int = Field(default=67, ge=1, le=153)


class SmsSettings(BaseModel):
    """سرویس‌دهنده‌ها و ترتیب جایگزینی. نصب واقعی بی سرویس‌دهنده بالا نمی‌آید (آداپتر آن را می‌سنجد)."""

    model_config = _MODEL_CONFIG

    providers: dict[str, SmsProviderSettings] = Field(default_factory=dict)
    order: tuple[str, ...] = ()  # نفر دوم فقط وقتی می‌فرستد که معلوم باشد اولی نفرستاده است

    @model_validator(mode="after")
    def _order_names_providers(self) -> Self:
        if sorted(self.order) != sorted(self.providers):
            raise ValueError("sms.order must name every provider of sms.providers exactly once")
        return self


class EmailSettings(BaseModel):
    model_config = _MODEL_CONFIG

    kind: Literal["none", "fake"] = "none"  # آداپتر SMTP با حساب واقعی می‌آید؛ `fake` فقط در dev و test


class ControlSettings(BaseModel):
    """کانال کنترل سلول (۰۱ §۵-۱۱؛ ADR 0018). سندها امضا دارند، پس این پوشه و پرونده نه رازند و نه مورد اعتماد."""

    model_config = _MODEL_CONFIG

    # پوشهٔ سندهایی که `hk control` ساخته است؛ None: هیچ سندی خودکار خوانده نمی‌شود
    inbox: Path | None = None
    # آخرین نمای مسیریابی پذیرفته. None: `DEFAULT_ROUTING_FILE`، و در dev و test مستأجر از خود پایگاه داده خوانده می‌شود
    routing_file: Path | None = None


class InternalListenerSettings(BaseModel):
    """TLS دوطرفهٔ شنوندهٔ `/internal/v1` (`hk serve --internal`): گواهی کلاینت فقط از CA خود صفحهٔ کنترل پذیرفته است."""

    model_config = _MODEL_CONFIG

    certificate_file: Path | None = None
    certificate_key_file: Path | None = None
    client_ca_file: Path | None = None

    def missing(self) -> tuple[str, ...]:
        return tuple(name for name in type(self).model_fields if getattr(self, name) is None)


class PublicSettings(BaseModel):
    model_config = _MODEL_CONFIG

    app_domain: str | None = None
    ops_domain: str | None = None


def _config_file() -> Path:
    override = os.environ.get("HK_CONFIG_FILE")
    return Path(override) if override else DEFAULT_CONFIG_FILE


class Settings(BaseSettings):
    """پیکربندی فرایند. صفحهٔ داده فقط `db` و صفحهٔ کنترل فقط `platform_db` دارد (INV-ARCH-11)."""

    model_config = SettingsConfigDict(
        env_prefix="HK_",
        env_nested_delimiter="__",
        extra="forbid",
        frozen=True,
        hide_input_in_errors=True,
        validate_default=True,
        env_parse_none_str="none",  # HK_DB__PREPARE_THRESHOLD=none ⇒ بی prepared statement (ADR 0001)
    )

    deployment: Deployment
    role: Role
    plane: Plane = Plane.DATA
    cell_id: str | None = Field(default=None, pattern=r"^cell-[a-z0-9-]{1,40}$")
    db: DbSettings | None = None
    platform_db: DbSettings | None = None
    valkey_url: SecretRef | None = None  # None = حالت بدون Valkey
    object_store: ObjectStoreSettings = ObjectStoreSettings()
    signing: SigningSettings = SigningSettings()
    kms: KmsSettings = KmsSettings()
    public: PublicSettings = PublicSettings()
    sms: SmsSettings = SmsSettings()
    email: EmailSettings = EmailSettings()
    http: HttpSettings = HttpSettings()
    control: ControlSettings = ControlSettings()
    internal: InternalListenerSettings = InternalListenerSettings()
    # ورود پشتیبانی تا پایان بازبینی دونفره خاموش است (برنامهٔ فاز ۱ §۴.۲)؛ خاموش یعنی مسیر داخلی ساخته نمی‌شود
    support_access_enabled: bool = False
    egress_allowlist: frozenset[str] = frozenset()
    control_plane_url: AnyHttpUrl | None = None
    otel_endpoint: AnyHttpUrl | None = None
    glitchtip_dsn: SecretRef | None = None
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["json", "console"] = "json"
    timezone: str = "Asia/Tehran"

    @classmethod
    @override
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # .env عمداً پشتیبانی نمی‌شود (D-18: «.env با راز در production» رد شد)
        return init_settings, env_settings, TomlConfigSettingsSource(settings_cls, toml_file=_config_file())

    @model_validator(mode="after")
    def _consistency(self) -> Self:
        problems = [*self._plane_problems(), *self._profile_problems(), *self._value_problems()]
        if problems:
            raise ValueError("; ".join(problems))
        return self

    def _plane_problems(self) -> Iterator[str]:
        if self.role not in PLANE_ROLES[self.plane]:
            yield f"role {self.role} does not run on the {self.plane} plane"
        if self.plane is Plane.DATA:
            if self.db is None:
                yield "data plane requires db (HK_DB__URL_PRIMARY)"
            if self.platform_db is not None:
                yield "data plane must not hold control-plane database credentials (D-09)"
            return
        if self.platform_db is None:
            yield "control plane requires platform_db (HK_PLATFORM_DB__URL_PRIMARY)"
        if self.db is not None:
            yield "control plane must not hold data-plane database credentials (INV-ARCH-11)"
        if self.deployment in {"onprem", "edge"}:
            yield "the control plane never runs on-prem or on an edge server (D-02)"

    def _profile_problems(self) -> Iterator[str]:
        """۰۱ §۵-۲۰: saas ⇒ cell_id، valkey، kms=openbao، object_store=s3؛ onprem/edge ⇒ بی PgBouncer."""
        if self.deployment == "saas" and self.plane is Plane.DATA:
            required = {
                "cell_id": self.cell_id is not None,
                "valkey_url": self.valkey_url is not None,
                "kms.kind = openbao": self.kms.kind == "openbao",
                "object_store.kind = s3": self.object_store.kind == "s3",
            }
            yield from (f"saas requires {what}" for what, ok in required.items() if not ok)
        if self.deployment in {"onprem", "edge"} and self.db is not None and self.db.via_pgbouncer:
            yield f"{self.deployment} connects directly, never via PgBouncer (01 §5-12-2)"
        if self.deployment in {"onprem", "edge"} and self.support_access_enabled:
            yield "support access exists only in the cloud; on-prem support works with an invited member (02 §5.5)"
        if self.deployment not in _DEV_DEPLOYMENTS:
            yield from (
                f"{where} uses env:// which is allowed only in dev and test"
                for where, ref in self.secret_refs()
                if ref.scheme == "env"
            )

        # پراکسی اعلام‌نشده یعنی همهٔ کاربران یک IP دارند: سقف ورود همه را با هم می‌بندد و نشانی ممیزی نادرست است
        unnamed = "trusted_proxies" not in self.http.model_fields_set
        if self.role in HTTP_ROLES and self.deployment not in _DEV_DEPLOYMENTS and unnamed:
            yield (
                "http.trusted_proxies (HK_HTTP__TRUSTED_PROXIES) is required outside dev and test: "
                "the addresses of the reverse proxies as a list, or [] without a proxy"
            )

    def _value_problems(self) -> Iterator[str]:
        try:
            ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError):
            yield f"unknown timezone {self.timezone!r}"
        yield from (
            f"egress_allowlist entry {host!r} is not a hostname"
            for host in sorted(self.egress_allowlist)
            if not _HOST_RE.fullmatch(host)
        )

    def secret_refs(self) -> Iterator[tuple[str, SecretRef]]:
        """همهٔ SecretRefهای پیکربندی با مسیر فیلد."""
        yield from _walk_refs(self, "")

    @property
    def database(self) -> DbSettings:
        """پایگاه دادهٔ همین صفحه (db یا platform_db)."""
        db = self.db if self.plane is Plane.DATA else self.platform_db
        if db is None:  # پس از اعتبارسنجی ممکن نیست
            raise RuntimeError("database settings missing")
        return db

    @property
    def routing_file(self) -> Path | None:
        """جای نمای امضاشدهٔ مسیریابی؛ None فقط در dev و test که `DevTenantRouter` به جای آن می‌نشیند."""
        local = self.deployment in _DEV_DEPLOYMENTS
        return self.control.routing_file or (None if local else DEFAULT_ROUTING_FILE)

    def resolve_dsn(self, ref: SecretRef) -> str:
        """راز DSN را resolve و قاعدهٔ انتقال امن پروفایل را بررسی می‌کند (INV-SEC-01)."""
        dsn = ref.resolve()
        check_dsn_transport(dsn, self.deployment)
        return dsn

    def runtime_dsn(self) -> str:
        return self.resolve_dsn(self.database.url_primary)

    def migrate_dsn(self) -> str:
        """DSN مستقیم برای migrate: هرگز از PgBouncer (CONCURRENTLY و قفل‌ها به نشست نیاز دارند)."""
        db = self.database
        if db.url_direct is not None:
            return self.resolve_dsn(db.url_direct)
        if db.via_pgbouncer:
            raise ValueError("migrate needs a direct connection: set url_direct when url_primary goes via PgBouncer")
        return self.resolve_dsn(db.url_primary)


def _walk_refs(model: BaseModel | Mapping[str, object], prefix: str) -> Iterator[tuple[str, SecretRef]]:
    names = model if isinstance(model, Mapping) else type(model).model_fields
    for name in names:
        value = model[name] if isinstance(model, Mapping) else getattr(model, name)
        where = f"{prefix}{name}"
        if isinstance(value, SecretRef):
            yield where, value
        elif isinstance(value, BaseModel | dict):
            yield from _walk_refs(value, where + ".")


_LOCAL_HOSTS = frozenset({"", "localhost", "127.0.0.1", "::1"})
# نام سرویس داخلی Docker: یک برچسب که با حرف آغاز می‌شود. عدد تنها (مثل 167772165) نشانی IPv4 است، نه نام سرویس.
_SERVICE_NAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,62}")
# libpq این متغیرها را برای هر پارامتر گفته‌نشده می‌خواند و می‌تواند مقصد را بی‌صدا عوض کند
_REDIRECTING_ENV = ("PGHOSTADDR", "PGSERVICE")


def _is_internal_host(host: str) -> bool:
    return host in _LOCAL_HOSTS or host.startswith("/") or _SERVICE_NAME_RE.fullmatch(host) is not None


def _is_loopback(address: str) -> bool:
    try:
        return ip_address(address).is_loopback
    except ValueError:
        return False


def check_dsn_transport(dsn: str, deployment: str) -> None:
    """INV-SEC-01: در SaaS فقط `sslmode=verify-full`؛ در On-prem و لبه فقط سوکت محلی یا شبکهٔ داخلی Docker.

    برای On-prem و لبه مقصد باید در خود DSN روشن باشد: `host` صریح؛ `hostaddr` فقط loopback (libpq به آن وصل می‌شود، نه
    به `host`)؛ و هیچ منبع پنهانی برای مقصد: نه `service` و نه `PGHOSTADDR` یا `PGSERVICE` در محیط. پیام خطا میزبان را
    بازگو نمی‌کند، چون در URI نادرست («@» در رمز) بخشی از رمز جزو میزبان خوانده می‌شود.
    """
    try:
        params = conninfo_to_dict(dsn)
    except PsycopgError:  # متن خطا ممکن است DSN را داشته باشد؛ نه بازگو می‌شود و نه زنجیر
        raise InsecureDatabaseConnectionError("database DSN is not a valid libpq connection string") from None
    if deployment == "saas":
        if params.get("sslmode") != "verify-full":
            raise InsecureDatabaseConnectionError("saas database connections require sslmode=verify-full (INV-SEC-01)")
    elif deployment in {"onprem", "edge"}:
        hidden = [name for name in _REDIRECTING_ENV if os.environ.get(name)]
        if params.get("service"):
            hidden.append("service")
        if hidden:
            raise InsecureDatabaseConnectionError(
                f"{deployment} database target must be explicit in the DSN; remove {', '.join(hidden)}"
            )
        if params.get("host") is None:
            raise InsecureDatabaseConnectionError(f"{deployment} database DSN must name its host or socket directory")
        if not all(_is_internal_host(host) for host in str(params["host"]).split(",")):
            raise InsecureDatabaseConnectionError(
                f"{deployment} database must be a local socket or an internal Docker service (host)"
            )
        if not all(not a or _is_loopback(a) for a in str(params.get("hostaddr") or "").split(",")):
            raise InsecureDatabaseConnectionError(f"{deployment} database hostaddr must be a loopback address")
