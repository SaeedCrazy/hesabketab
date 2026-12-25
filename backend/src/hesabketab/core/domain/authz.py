"""مدل خالص مجوز (۰۲ §۵.۳): کاتالوگ، انتساب، مجوز مؤثر، پوشاندن فیلد و تضاد ایستا. نه پایگاه داده می‌شناسد و نه درخواست.

قاعدهٔ همهٔ این فایل: پیش‌فرض منع است. مجوز ناشناخته، بُعدی که شیء ندارد و انتسابی که محدود است هرگز «همه» معنا نمی‌شود.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Final, Literal
from uuid import UUID

from hesabketab.kernel.http.authorizer import ScopeFilter, ScopeRef

__all__ = [
    "DIMENSIONS",
    "NO_LONGER",
    "Caller",
    "Catalog",
    "EffectivePermissions",
    "FieldGuard",
    "Grant",
    "PermissionDef",
    "Risk",
    "Scopes",
    "StaticConflict",
    "mask_value",
]

type Scopes = Mapping[str, frozenset[UUID]]  # بُعد ← مقدارهای مجاز؛ بُعد غایب یعنی این انتساب آن را محدود نکرده است
Risk = Literal["normal", "sensitive", "critical"]
MaskStyle = Literal["omit", "null", "partial_last4", "redact"]

DIMENSIONS: Final = ("company", "branch", "warehouse", "cash_box", "pos_terminal", "cost_center", "project")
# «تا این زمان» برای کاری که چیزی از دسترسی کنشگر به جا نمی‌گذارد: پس گرفتن نقش، یا کلیدی که با رفتن خودش می‌افتد
NO_LONGER: Final = datetime.min.replace(tzinfo=UTC)
_READS = (".read", ".view", ".list")
_EXPORTS = (".export", ".download")
_SHOWN = 4


@dataclass(frozen=True, slots=True)
class PermissionDef:
    """یک ردیف `core.permission`."""

    code: str
    module: str
    title_key: str
    risk: Risk = "normal"
    scope_dimensions: frozenset[str] = frozenset()
    allow_service_account: bool = True
    allow_impersonation_write: bool = False

    @property
    def exports_data(self) -> bool:
        return self.code.endswith(_EXPORTS) or self.code.startswith("core.export.")

    @property
    def reads_only(self) -> bool:
        return self.code.endswith(_READS)


@dataclass(frozen=True, slots=True)
class FieldGuard:
    """یک ردیف `core.field_guard`."""

    resource: str
    field: str
    read_permission: str
    write_permission: str | None = None
    mask_style: MaskStyle = "omit"
    is_secret: bool = False


@dataclass(frozen=True, slots=True)
class Catalog:
    """مجوزها و محافظ‌های فیلد همهٔ ماژول‌ها؛ فقط با ارتقا عوض می‌شود."""

    permissions: Mapping[str, PermissionDef]
    guards: Mapping[str, tuple[FieldGuard, ...]] = field(default_factory=dict)
    retired: frozenset[str] = frozenset()  # مجوزهایی که برنامه کنار گذاشته است: به کسی چیزی نمی‌دهند

    def needed_to_write(self, resource: str, fields: Collection[str]) -> dict[str, str]:
        """فیلد محافظت‌شده ← مجوزی که نوشتنش می‌خواهد.

        فیلدی که مجوز نوشتن جدا ندارد دست‌کم مجوز خواندنش را می‌خواهد؛ وگرنه کسی که `****1234` می‌بیند همان را به‌جای مقدار
        واقعی می‌نوشت.
        """
        guards = self.guards.get(resource, ())
        return {g.field: g.write_permission or g.read_permission for g in guards if g.field in fields}


@dataclass(frozen=True, slots=True)
class Caller:
    """آنچه گواهی و جلسه از مجوز کاربر کم می‌کند؛ هیچ‌کدام چیزی به آن نمی‌افزاید (INV-AUTHZ-04)."""

    api_key: frozenset[str] | None = None  # مجوزهای خود کلید؛ None یعنی کلید فهرست ندارد یا درخواست با کلید نیست
    service: bool = False
    support: Literal["read_only", "read_write"] | None = None  # جلسهٔ پشتیبانی به‌جای کاربر
    stepped_up: bool = False  # عامل دوم تازه دارد، یا کلید API است که عامل دوم ندارد

    def admits(self, permission: PermissionDef) -> bool:
        if self.api_key is not None and permission.code not in self.api_key:
            return False
        if self.service and not permission.allow_service_account:
            return False
        if self.support is None:
            return True
        if permission.exports_data:  # تصمیم مالک D4-2: پشتیبان کمک می‌کند و هیچ داده‌ای بیرون نمی‌برد
            return False
        # حالت نوشتن چیزی کمتر از حالت خواندن نیست: پشتیبانی که فقط باید بنویسد، صفحه را هم باید ببیند
        return permission.reads_only or (self.support == "read_write" and permission.allow_impersonation_write)


@dataclass(frozen=True, slots=True)
class Grant:
    """یک انتساب نقش، صاف‌شده."""

    permissions: frozenset[str] | None  # None = نقش «همهٔ مجوزها»
    scopes: Scopes = field(default_factory=dict)
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    assignment_id: UUID | None = None
    role_id: UUID | None = None

    def gives(self, permission: str) -> bool:
        return self.permissions is None or permission in self.permissions

    def limits(self, permission: PermissionDef) -> dict[str, frozenset[UUID]]:
        """بُعدهایی که این انتساب در این مجوز محدود می‌کند. بُعدی که مجوز نمی‌شناسد اثری ندارد: محدودیت مرکز هزینه فقط
        در گزارشی اثر دارد که مرکز هزینه دارد."""
        return {f"{d}_id": self.scopes[d] for d in permission.scope_dimensions if d in self.scopes}

    def outlives(self, valid_to: datetime | None) -> bool:
        return self.valid_to is None or (valid_to is not None and valid_to <= self.valid_to)

    def meets(self, other: Grant) -> bool:
        """آیا لحظه‌ای هست که هر دو انتساب با هم اعتبار دارند؟ بازه از `valid_from` تا پیش از `valid_to` است."""
        return self._starts_before_end_of(other) and other._starts_before_end_of(self)

    def _starts_before_end_of(self, other: Grant) -> bool:
        return self.valid_from is None or other.valid_to is None or self.valid_from < other.valid_to

    def contains(self, permission: PermissionDef, scopes: Scopes) -> bool:
        """آیا هر شیئی که `scopes` می‌پوشاند در دامنهٔ همین انتساب هم هست؟"""
        return all(
            d not in self.scopes or (d in scopes and scopes[d] <= self.scopes[d]) for d in permission.scope_dimensions
        )


@dataclass(frozen=True, slots=True)
class EffectivePermissions:
    """مجوز مؤثر یک کنشگر در یک لحظه."""

    tenant_id: UUID | None
    user_id: UUID | None
    grants: tuple[Grant, ...]
    catalog: Catalog
    caller: Caller = Caller()

    def allows(self, permission: str, scope: ScopeRef) -> bool:
        known = self.scope_filter(permission)
        return known is not None and known.allows(scope)

    def holds(self, permission: str) -> bool:
        """دست‌کم در یک دامنه."""
        return self.scope_filter(permission) is not None

    def scope_filter(self, permission: str) -> ScopeFilter | None:
        """None یعنی هیچ انتسابی این مجوز را نمی‌دهد."""
        definition = self.catalog.permissions.get(permission)
        if definition is None or not self.caller.admits(definition):
            return None
        limits = tuple(g.limits(definition) for g in self.grants if g.gives(permission))
        if not limits:
            return None
        return ScopeFilter.unrestricted() if any(not limit for limit in limits) else ScopeFilter(limits)

    def reach(self, *dimensions: str) -> ScopeFilter:
        """جاهایی که کنشگر دست‌کم یک کار شرکت‌دار در آن‌ها دارد. فقط برای انتخابگر شرکت و شعبه؛ مجوز هیچ کاری نیست."""
        usable = [
            p.code
            for p in self.catalog.permissions.values()
            if "company" in p.scope_dimensions and self.caller.admits(p)
        ]
        return ScopeFilter(
            tuple(
                {f"{d}_id": g.scopes[d] for d in dimensions if d in g.scopes}
                for g in self.grants
                if any(g.gives(code) for code in usable)
            )
        )

    def needs_step_up(self, permission: str, *, writing: bool) -> bool:
        """کار بحرانی عامل دوم تازه می‌خواهد (INV-AUTHZ-07): هر نوشتن، و خواندنی که خودش کار بحرانی است (دیدن حقوق، خروجی
        داده). دیدن فهرست چیزی که مجوزش «مدیریت» است نوشتن نیست."""
        definition = self.catalog.permissions[permission]
        dangerous = writing or definition.reads_only or definition.exports_data
        return definition.risk == "critical" and dangerous and not self.caller.stepped_up

    def missing(self, permissions: Iterable[str], scopes: Scopes, valid_to: datetime | None) -> list[str]:
        """مجوزهایی که این کنشگر نمی‌تواند با این دامنه و تا این زمان به دیگری بدهد: هیچ‌کس بیش از آنچه دارد نمی‌دهد.

        باید یک انتساب به‌تنهایی همه‌اش را بپوشاند. کسی که دسترسی مهلت‌دار دارد هم دسترسی بی‌مهلت نمی‌دهد؛ وگرنه پشتیبانی که
        دو روز مهمان است حساب ماندگار می‌ساخت.
        """
        lacking = []
        for code in sorted(set(permissions)):
            definition = self.catalog.permissions.get(code)
            if (
                definition is None
                or not self.caller.admits(definition)
                or not any(
                    g.gives(code) and g.contains(definition, scopes) and g.outlives(valid_to) for g in self.grants
                )
            ):
                lacking.append(code)
        return lacking

    def mask(self, resource: str, data: Mapping[str, Any], scope: ScopeRef | None = None) -> dict[str, Any]:
        """کپی `data` بی آنچه این کنشگر نباید ببیند (INV-AUTHZ-06).

        `scope` همان شیء است؛ بی آن، مجوز محدود به یک شرکت بس نیست.
        """
        shown = dict(data)
        for guard in self.catalog.guards.get(resource, ()):
            if guard.field not in shown:
                continue
            if guard.is_secret and self.caller.support is not None:
                del shown[guard.field]
            elif self._reads(guard.read_permission, scope or ScopeRef()):
                continue
            elif guard.mask_style == "omit":
                del shown[guard.field]
            else:
                shown[guard.field] = mask_value(guard.mask_style, shown[guard.field])
        return shown

    def _reads(self, permission: str, scope: ScopeRef) -> bool:
        return self.allows(permission, scope) and not self.needs_step_up(permission, writing=False)


def mask_value(style: MaskStyle, value: Any) -> Any:
    if value is None or style == "null":
        return None
    if style != "partial_last4":
        return "***"
    text = str(value)
    return "****" + text[-_SHOWN:] if len(text) > 2 * _SHOWN else "****"


@dataclass(frozen=True, slots=True)
class StaticConflict:
    """قاعدهٔ `static_conflict`: یک نفر این دو مجوز را با هم نداشته باشد."""

    rule_id: UUID
    code: str
    name: str
    permission_a: str
    permission_b: str
    company_id: UUID | None = None
    blocks: bool = True
    exempt_owner: bool = False

    def broken_by(self, grants: Collection[Grant], catalog: Catalog) -> bool:
        """دو انتسابی که هیچ لحظه‌ای با هم اعتبار ندارند (تحویل کار از امروز تا فردا) ترکیب نمی‌سازند."""
        one, other = (self._giving(p, grants, catalog) for p in (self.permission_a, self.permission_b))
        return any(a.meets(b) for a in one for b in other)

    def _giving(self, permission: str, grants: Collection[Grant], catalog: Catalog) -> list[Grant]:
        """قاعدهٔ یک شرکت فقط مجوزی را می‌بیند که به همان شرکت می‌رسد. قاعدهٔ بی شرکت، داشتن مجوز در هر جا را می‌شمارد."""
        definition = catalog.permissions.get(permission)
        if definition is None:
            return []
        anywhere = frozenset() if self.company_id is None else frozenset({self.company_id})
        return [
            g for g in grants if g.gives(permission) and anywhere <= g.limits(definition).get("company_id", anywhere)
        ]
