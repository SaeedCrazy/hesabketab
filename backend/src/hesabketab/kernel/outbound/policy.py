"""مقصد مجاز تماس‌های خروجی (۰۱ §۵-۹ و §۵-۱۲، INV-ARCH-10 و INV-SEC-04)."""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from enum import StrEnum
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network
from typing import Self
from uuid import UUID

from hesabketab.kernel.settings import Settings

__all__ = ["EgressDeniedError", "EgressPolicy", "EgressRefusal", "IpAddress"]

IpAddress = IPv4Address | IPv6Address
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


class EgressRefusal(StrEnum):
    SCHEME = "scheme"
    URL = "url"
    HOST_NOT_LISTED = "host_not_listed"
    ADDRESS = "address"


class EgressDeniedError(ValueError):
    """مقصد طبق سیاست رد شد. تکرار سودی ندارد؛ پیام نشانی کامل و پارامترهای آن را نمی‌گوید."""

    def __init__(self, reason: EgressRefusal, message: str) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class EgressPolicy:
    """`hosts=None` یعنی هر میزبان عمومی؛ فقط برای webhook که نشانی‌اش را مشتری ثبت می‌کند. نشانی IP در هر دو حال
    سنجیده می‌شود. `http` هرگز به اینترنت نمی‌رود: فقط به شبکهٔ داخلی یا loopback، وقتی خود آن مجاز است (INV-OBX-03).
    """

    hosts: frozenset[str] | None
    tenant_id: UUID | None = None  # صاحب نشانی؛ سهم او از رشته‌های DNS جداست
    allow_private: bool = False  # شبکهٔ داخلی مشتری (RFC 1918 و ULA)
    allow_loopback: bool = False  # فقط توسعه و آزمون

    @classmethod
    def listed(cls, settings: Settings, *, allow_private_network: bool = False) -> Self:
        """تماس‌های خود سامانه (مؤدیان، پیامک، درگاه، صفحهٔ کنترل): فقط `egress_allowlist`."""
        return cls._build(settings.egress_allowlist, None, settings, allow_private_network)

    @classmethod
    def tenant_supplied(cls, settings: Settings, tenant_id: UUID, *, allow_private_network: bool = False) -> Self:
        """نشانی ثبت‌شدهٔ مستأجر. `allow_private_network` در SaaS اثری ندارد (۰۱ §۴-۴)."""
        return cls._build(None, tenant_id, settings, allow_private_network)

    @classmethod
    def _build(
        cls, hosts: frozenset[str] | None, tenant_id: UUID | None, settings: Settings, allow_private_network: bool
    ) -> Self:
        return cls(
            hosts=hosts,
            tenant_id=tenant_id,
            allow_private=allow_private_network and settings.deployment != "saas",
            allow_loopback=settings.deployment in {"dev", "test"},
        )

    def check_host(self, scheme: str, host: str) -> None:
        """`host` شکل ASCII نام است، همان که در DNS پرسیده می‌شود."""
        if scheme != "https" and not (scheme == "http" and (self.allow_private or self.allow_loopback)):
            raise EgressDeniedError(EgressRefusal.SCHEME, f"outbound calls need https, not {scheme}")
        if self.hosts is not None and host not in self.hosts:
            raise EgressDeniedError(EgressRefusal.HOST_NOT_LISTED, f"host {host!r} is not in the egress allowlist")

    def check_address(self, scheme: str, address: IpAddress) -> None:
        """نشانی حل‌شده. نشانی IPv4 درون IPv6 (نگاشته، 6to4، Teredo، NAT64، ISATAP) همان IPv4 حساب می‌شود."""
        targets = _unwrapped(address)
        if not all(self._permits(a) for a in targets):
            raise EgressDeniedError(EgressRefusal.ADDRESS, "the host resolves to an address that is not public")
        if scheme != "https" and any(_is_public(a) for a in targets):
            raise EgressDeniedError(EgressRefusal.SCHEME, "plain http is only for the local network")

    def _permits(self, address: IpAddress) -> bool:
        if address.is_loopback:
            return self.allow_loopback
        return _is_public(address) or (self.allow_private and _is_site_network(address))


# IPv6 عمومی فقط همین بازه است. `is_global` بیرون آن را هم عمومی می‌داند: ‎::10.0.0.1، ‎::ffff:0:10.0.0.1 و fec0::/10
_GLOBAL_UNICAST_V6 = IPv6Network("2000::/3")
_RELAY_6TO4 = IPv4Network("192.88.99.0/24")
_ISATAP = (b"\x00\x00\x5e\xfe", b"\x02\x00\x5e\xfe")  # بایت‌های ۸ تا ۱۱؛ چهار بایت آخر IPv4 است
_SITE_NETWORKS = tuple(
    ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
)
_METADATA_V6 = ipaddress.ip_address("fd00:ec2::254")


def _is_public(address: IpAddress) -> bool:
    """نشانی اینترنتی یک میزبان. link-local (و با آن metadata ابر)، CGNAT و بازه‌های مستندسازی `is_global` نیستند."""
    if not address.is_global or address.is_multicast:
        return False
    return address not in _RELAY_6TO4 if isinstance(address, IPv4Address) else address in _GLOBAL_UNICAST_V6


def _is_site_network(address: IpAddress) -> bool:
    return address != _METADATA_V6 and any(address.version == net.version and address in net for net in _SITE_NETWORKS)


def _unwrapped(address: IpAddress) -> list[IpAddress]:
    if isinstance(address, IPv4Address):
        return [address]
    if address.ipv4_mapped is not None:
        return [address.ipv4_mapped]
    embedded: list[IpAddress] = [a for a in (address.sixtofour, *(address.teredo or ())) if a is not None]
    if address in _NAT64:
        embedded.append(IPv4Address(address.packed[-4:]))
        return embedded  # خود پیشوند نشانی میزبان نیست؛ مقصد واقعی همان IPv4 است
    if address.packed[8:12] in _ISATAP:
        embedded.append(IPv4Address(address.packed[-4:]))
    return [address, *embedded]
