"""پیکربندی لایه‌ای (۰۱ D-18، §۵-۲۰).

ترتیب اولویت: پیش‌فرض کد ← فایل TOML (`/etc/hesabketab/hesabketab.toml` یا مسیر `HK_CONFIG_FILE`) ← متغیرهای `HK_*`
(جداکنندهٔ تودرتو `__`) ← آرگومان صریح (فقط CLI و آزمون). پیکربندی نامعتبر یعنی برنامه شروع نمی‌شود.

فیلدهای راز از نوع `SecretRef` هستند و خود راز را نگه نمی‌دارند: `openbao://<mount>/<path>#<field>`،
`file:///run/secrets/<name>`، `dpapi://machine/<name>` (فقط ویندوز) و `env://<VAR>` (فقط dev و test). این ماژول فقط
`file://` و `env://` را resolve می‌کند؛ `openbao://` و `dpapi://` را `KeyManager` می‌خواند.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from ipaddress import ip_address
from pathlib import Path
from typing import Any, Literal, Self, override
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from psycopg import Error as PsycopgError
from psycopg.conninfo import conninfo_to_dict
from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, GetCoreSchemaHandler, model_validator
from pydantic_core import CoreSchema, core_schema
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

from hesabketab.kernel.modules import PLANE_ROLES, Plane, Role

__all__ = [
    "DEFAULT_CONFIG_FILE",
    "DbSettings",
    "Deployment",
    "InsecureDatabaseConnectionError",
    "KmsSettings",
    "ObjectStoreSettings",
    "PublicSettings",
    "SecretRef",
    "SecretResolutionError",
    "Settings",
    "check_dsn_transport",
]

Deployment = Literal["saas", "onprem", "edge", "dev", "test"]
SecretScheme = Literal["openbao", "file", "dpapi", "env"]
DEFAULT_CONFIG_FILE = Path("/etc/hesabketab/hesabketab.toml")
_DEV_DEPLOYMENTS: frozenset[str] = frozenset({"dev", "test"})
_ENV_VAR_RE = re.compile(r"^[A-Z_][A-Z0-9_]*$")
# openbao://<mount>/<path>#<field>: mount، هر بخش مسیر و field ناخالی‌اند (بی بخش تهی مثل «a//b»، «/a» یا «a/»)
# و فاصله، «#»، «?» یا نویسهٔ کنترلی ندارند. مسیر دست‌کم یک بخش دارد.
_OPENBAO_SEGMENT = r"[^/\s#?\x00-\x1f\x7f]+"
_OPENBAO_RE = re.compile(rf"{_OPENBAO_SEGMENT}(?:/{_OPENBAO_SEGMENT})+#{_OPENBAO_SEGMENT}")
_HOST_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$")


class SecretResolutionError(RuntimeError):
    """راز ارجاع‌شده در دسترس نیست. پیام هرگز مقدار راز را ندارد."""


class InsecureDatabaseConnectionError(ValueError):
    """اتصال پایگاه داده قاعدهٔ انتقال امن پروفایل را ندارد (INV-SEC-01)."""


class SecretRef:
    """ارجاع به راز؛ خود راز نیست و در لاگ و repr بی‌خطر است (D-18).

    عمداً dataclass نیست: pydantic-settings مقدار env فیلد dataclass را JSON می‌پندارد.
    """

    __slots__ = ("scheme", "target")

    scheme: SecretScheme
    target: str

    def __init__(self, scheme: SecretScheme, target: str) -> None:
        object.__setattr__(self, "scheme", scheme)
        object.__setattr__(self, "target", target)

    @override
    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("SecretRef is immutable")

    @override
    def __eq__(self, other: object) -> bool:
        return isinstance(other, SecretRef) and (self.scheme, self.target) == (other.scheme, other.target)

    @override
    def __hash__(self) -> int:
        return hash((self.scheme, self.target))

    @override
    def __repr__(self) -> str:
        return f"SecretRef({str(self)!r})"

    @classmethod
    def parse(cls, raw: str) -> SecretRef:
        value = raw.strip()
        scheme, sep, rest = value.partition("://")
        if not sep:
            raise ValueError(
                "secret reference must be openbao://, file://, dpapi:// or env:// (never a literal secret)"
            )
        if scheme == "openbao":
            if not _OPENBAO_RE.fullmatch(rest):
                raise ValueError("openbao reference must look like openbao://<mount>/<path>#<field>")
            return cls("openbao", rest)
        if scheme == "file":
            if not rest.startswith("/") or "\x00" in rest:
                raise ValueError("file reference must be an absolute path: file:///run/secrets/<name>")
            return cls("file", rest)
        if scheme == "dpapi":
            if not rest.startswith("machine/") or len(rest) <= len("machine/"):
                raise ValueError("dpapi reference must look like dpapi://machine/<name>")
            return cls("dpapi", rest)
        if scheme == "env":
            if not _ENV_VAR_RE.fullmatch(rest):
                raise ValueError("env reference must name an upper-case environment variable: env://<VAR>")
            return cls("env", rest)
        # خود scheme بازگو نمی‌شود: ممکن است بخشی از راز نوشته‌شده به‌جای ارجاع باشد
        raise ValueError("unsupported secret reference scheme (expected openbao, file, dpapi or env)")

    def resolve(self) -> str:
        """مقدار راز را برمی‌گرداند (فقط env و file؛ بقیه با KeyManager)."""
        if self.scheme == "env":
            value = os.environ.get(self.target)
            if value is None:
                raise SecretResolutionError(f"environment variable {self.target} referenced by {self} is not set")
            return value
        if self.scheme == "file":
            try:
                return Path(self.target).read_text(encoding="utf-8").rstrip("\r\n")
            except OSError as exc:
                raise SecretResolutionError(f"cannot read secret file referenced by {self}: {exc.strerror}") from None
        raise SecretResolutionError(f"{self.scheme}:// secrets are resolved by KeyManager")

    @override
    def __str__(self) -> str:
        return f"{self.scheme}://{self.target}"

    @classmethod
    def __get_pydantic_core_schema__(cls, source: Any, handler: GetCoreSchemaHandler) -> CoreSchema:
        from_str = core_schema.no_info_after_validator_function(cls.parse, core_schema.str_schema())
        return core_schema.json_or_python_schema(
            json_schema=from_str,
            python_schema=core_schema.union_schema([core_schema.is_instance_schema(cls), from_str]),
            serialization=core_schema.plain_serializer_function_ser_schema(str),
        )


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


class ObjectStoreSettings(BaseModel):
    model_config = _MODEL_CONFIG

    kind: Literal["s3", "fs"] = "fs"
    fs_root: Path = Path("/var/lib/hesabketab/files")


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
    kms: KmsSettings = KmsSettings()
    public: PublicSettings = PublicSettings()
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
        if self.deployment not in _DEV_DEPLOYMENTS:
            yield from (
                f"{where} uses env:// which is allowed only in dev and test"
                for where, ref in self.secret_refs()
                if ref.scheme == "env"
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


def _walk_refs(model: BaseModel, prefix: str) -> Iterator[tuple[str, SecretRef]]:
    for name in type(model).model_fields:
        value = getattr(model, name)
        where = f"{prefix}{name}"
        if isinstance(value, SecretRef):
            yield where, value
        elif isinstance(value, BaseModel):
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
