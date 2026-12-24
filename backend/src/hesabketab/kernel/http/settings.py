"""پیکربندی لبهٔ HTTP: بخش `http` از `Settings` (`HK_HTTP__*` یا جدول `[http]` فایل TOML؛ ADR 0012)."""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Mapping
from typing import Annotated, Self
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from hesabketab.kernel.ratelimit.model import DEFAULT_POLICIES, RateClass, RatePolicy
from hesabketab.kernel.secret_ref import SecretRef

__all__ = ["HttpSettings", "parse_version"]

Network = ipaddress.IPv4Network | ipaddress.IPv6Network
_VERSION_RE = re.compile(r"\d{1,6}(?:\.\d{1,6}){0,3}")
_CLIENT_RE = re.compile(r"[a-z][a-z0-9-]{0,31}(?:/[a-z0-9][a-z0-9-]{0,31})?")


def parse_version(text: str) -> tuple[int, ...] | None:
    """`2027.3.1` یا `2027.3.1-beta.2` ← (2027, 3, 1, 0)؛ پسوند در سنجش سازگاری نقشی ندارد."""
    match = _VERSION_RE.match(text)
    if match is None or (match.end() < len(text) and text[match.end()] not in "-+"):
        return None
    parts = [int(p) for p in match[0].split(".")]
    return tuple(parts + [0] * (4 - len(parts)))


def _origin(value: str) -> str:
    parts = urlsplit(value)
    if not parts.scheme or not parts.netloc or f"{parts.scheme}://{parts.netloc}" != value:
        raise ValueError(f"{value!r} is not an origin (scheme://host[:port])")
    return value


def _not_everything(network: Network) -> Network:
    if network.prefixlen == 0:
        raise ValueError(f"{network} trusts every client to name its own address")
    return network


class HttpSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True, validate_default=True)

    # فقط نشانی خود پراکسی‌ها. هر شبکه‌ای که کلاینت هم در آن است اجازه می‌دهد کلاینت نشانی دلخواه بنویسد. پیش‌فرض برای ماشین
    # توسعه است؛ نصب واقعی باید آن را آشکارا بدهد (`Settings` بی آن شروع نمی‌کند)
    trusted_proxies: tuple[Annotated[Network, AfterValidator(_not_everything)], ...] = (
        ipaddress.ip_network("127.0.0.0/8"),
        ipaddress.ip_network("::1/128"),
    )
    # خالی یعنی هیچ مبدأ دیگری: وب و صندوق هم‌مبدأ API هستند (D-03). فقط برای پوستهٔ بومی با مبدأ ثابت خودش
    cors_origins: tuple[Annotated[str, AfterValidator(_origin)], ...] = ()
    # راز cursor و درهم‌ساز idempotency. None: از راز اتصال پایگاه داده مشتق می‌شود، پس میان workerها یکی است
    cursor_key: SecretRef | None = None
    # «app» یا «app/flavor» ← کمینهٔ نسخه؛ ردیف دقیق‌تر برنده است
    min_client_versions: Mapping[str, str] = Field(default_factory=dict)
    rate_limits: Mapping[RateClass, tuple[tuple[int, int], ...]] = Field(default_factory=dict)  # کلاس ← (سقف، ثانیه)
    build_sha: str | None = Field(default=None, pattern=r"^[0-9a-f]{7,64}$")
    client_glitchtip_dsn: str | None = None  # DSN عمومی گزارش خطای مرورگر؛ راز نیست

    @model_validator(mode="after")
    def _check(self) -> Self:
        for client, version in self.min_client_versions.items():
            if not _CLIENT_RE.fullmatch(client) or parse_version(version) is None:
                raise ValueError(f"min_client_versions: {client!r} = {version!r} is not <app>[/<flavor>] = <version>")
        for rate_class, limits in self.rate_limits.items():
            if not limits:
                raise ValueError(f"rate_limits: {rate_class} needs at least one [quota, seconds] pair")
            for limit in limits:
                RatePolicy(*limit)
        return self

    def policies(self) -> dict[RateClass, tuple[RatePolicy, ...]]:
        custom = {name: tuple(RatePolicy(*limit) for limit in limits) for name, limits in self.rate_limits.items()}
        return {**DEFAULT_POLICIES, **custom}
