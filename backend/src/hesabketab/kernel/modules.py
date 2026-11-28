"""قرارداد ماژول: `ModuleSpec`، نقش فرایند و صفحه (۰۱ §۵-۳، D-08).

هر ماژول در `__init__.py` خودش یک `SPEC: ModuleSpec` دارد. kernel هیچ ماژولی را import نمی‌کند؛ کشف SPECها کار
ریشهٔ ترکیب (`hesabketab.registry`) است. اعتبارسنجی ساختاری DAG (`validate_specs`) همان بررسی‌های `hk lint modules`
در ۰۱ §۵-۳ است که در فاز ۰ ممکن‌اند؛ یکتایی مجوز و رویداد با آمدن آن‌ها در فاز ۱ افزوده می‌شود.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum

__all__ = [
    "DATA_PLANE_ROLES",
    "PLANE_ROLES",
    "ModuleSpec",
    "ModuleSpecError",
    "PermissionSpec",
    "Plane",
    "Role",
    "SubscriptionSpec",
    "sublayers",
    "validate_specs",
]


class Role(StrEnum):
    """نقش فرایند؛ یک ایمیج، چند نقش (D-08، ۰۱ §۵-۵-ب)."""

    API = "api"
    WORKER = "worker"
    SCHEDULER = "scheduler"
    EDGE = "edge"
    MIGRATE = "migrate"
    ASSISTANT = "assistant"  # اختیاری؛ فقط ماژول assistant (10:C-AS-05)
    PLATFORM_API = "platform-api"
    PLATFORM_WORKER = "platform-worker"


class Plane(StrEnum):
    """صفحهٔ داده (سلول‌ها) یا صفحهٔ کنترل (پایگاه جدای platform؛ D-02)."""

    DATA = "data"
    CONTROL = "control"


DATA_PLANE_ROLES: frozenset[Role] = frozenset(
    {Role.API, Role.WORKER, Role.SCHEDULER, Role.EDGE, Role.MIGRATE, Role.ASSISTANT}
)
PLANE_ROLES: Mapping[Plane, frozenset[Role]] = {
    Plane.DATA: DATA_PLANE_ROLES,
    Plane.CONTROL: frozenset({Role.PLATFORM_API, Role.PLATFORM_WORKER, Role.MIGRATE}),
}

_PERMISSION_RE = re.compile(r"^[a-z]+(\.[a-z_]+){2,3}$")
_NAME_RE = re.compile(r"^[a-z][a-z_]*$")


@dataclass(frozen=True, slots=True)
class PermissionSpec:
    code: str  # مثل ledger.journal.post یا core.member.contact.read (02:۱۳.۱۵)
    title_key: str  # کلید i18n
    sensitive: bool = False  # در پشتیبانی و ورود به‌جای کاربر به‌طور پیش‌فرض داده نمی‌شود


@dataclass(frozen=True, slots=True)
class SubscriptionSpec:
    subscriber: str  # مثل tax.moadian
    event_types: frozenset[str]
    ordered: bool  # True: ترتیب برای هر aggregate حفظ شود
    handler: str  # مسیر نقطه‌ای handler


@dataclass(frozen=True, slots=True)
class ModuleSpec:
    """شناسنامهٔ ماژول (۰۱ §۵-۳).

    افزودهٔ فاز ۰ (ADR 0002): `plane` تا ماژول صفحهٔ کنترل (`platform`) بی‌نیاز از شمارهٔ لایهٔ ساختگی از صفحهٔ داده
    جدا شود. `layer` برای ماژول‌های صفحهٔ داده همان L0..L8 جدول ۰۱ §۵-۱ است؛ `edge` (سیم‌کشی نقش) لایهٔ ۹ دارد.
    """

    name: str
    schema: str | None
    layer: int
    depends_on: frozenset[str]
    permissions: tuple[PermissionSpec, ...] = ()
    publishes: frozenset[str] = frozenset()
    subscriptions: tuple[SubscriptionSpec, ...] = ()
    job_kinds: frozenset[str] = frozenset()
    routers: tuple[str, ...] = ()
    enabled_in_roles: frozenset[Role] = frozenset()
    control_totals: str | None = None
    plane: Plane = Plane.DATA
    summary: str = field(default="", compare=False)


class ModuleSpecError(ValueError):
    """نقض قاعدهٔ ساختاری DAG ماژول‌ها (۰۱ §۵-۲، §۵-۳)."""


def validate_specs(specs: Iterable[ModuleSpec]) -> None:
    """بررسی‌های ساختاری `hk lint modules` (۰۱ §۵-۳) روی مجموعهٔ SPECها.

    - نام یکتا و معتبر؛ اسکیما برابر نام ماژول (یک اسکیما برای هر ماژول) یا None؛
    - هر وابستگی ماژولی موجود، در همان صفحه، با لایهٔ کمتر یا برابر؛
    - یال‌های هم‌لایه چرخه نمی‌سازند و کل گراف DAG است؛
    - ماژول صفحهٔ کنترل به هیچ ماژولی وابسته نیست (فقط kernel و contracts؛ INV-ARCH-07)؛
    - نقش‌های فعال هر ماژول از نقش‌های صفحهٔ خودش‌اند؛ رشتهٔ مجوز الگوی ۰۱ §۵-۳ را دارد.
    """
    by_name: dict[str, ModuleSpec] = {}
    for spec in specs:
        if not _NAME_RE.fullmatch(spec.name):
            raise ModuleSpecError(f"invalid module name {spec.name!r}")
        if spec.name in by_name:
            raise ModuleSpecError(f"duplicate module {spec.name!r}")
        if spec.schema is not None and spec.schema != spec.name:
            raise ModuleSpecError(f"{spec.name}: schema must equal the module name (one schema per module)")
        by_name[spec.name] = spec
    for spec in by_name.values():
        _check_own_fields(spec)
        _check_dependencies(spec, by_name)
    _assert_acyclic(by_name)


def _check_own_fields(spec: ModuleSpec) -> None:
    if spec.name in spec.depends_on:
        raise ModuleSpecError(f"{spec.name}: depends on itself")
    if spec.plane is Plane.CONTROL and spec.depends_on:
        raise ModuleSpecError(f"{spec.name}: control-plane module may depend only on kernel and contracts")
    bad_roles = spec.enabled_in_roles - PLANE_ROLES[spec.plane]
    if bad_roles:
        raise ModuleSpecError(f"{spec.name}: roles {sorted(bad_roles)} are not {spec.plane} roles")
    for perm in spec.permissions:
        if not _PERMISSION_RE.fullmatch(perm.code) or not perm.code.startswith(spec.name + "."):
            raise ModuleSpecError(f"{spec.name}: invalid permission code {perm.code!r}")


def _check_dependencies(spec: ModuleSpec, by_name: Mapping[str, ModuleSpec]) -> None:
    for dep in sorted(spec.depends_on):
        target = by_name.get(dep)
        if target is None:
            raise ModuleSpecError(f"{spec.name}: unknown dependency {dep!r}")
        if target.plane is not spec.plane:
            raise ModuleSpecError(f"{spec.name}: cross-plane dependency on {dep!r}")
        if target.layer > spec.layer:
            raise ModuleSpecError(f"{spec.name} (L{spec.layer}) depends upward on {dep} (L{target.layer})")


def _assert_acyclic(by_name: Mapping[str, ModuleSpec]) -> None:
    visiting, done = 1, 2
    state: dict[str, int] = {}

    def visit(name: str, path: tuple[str, ...]) -> None:
        mark = state.get(name)
        if mark == done:
            return
        if mark == visiting:
            cycle = " -> ".join((*path[path.index(name) :], name))
            raise ModuleSpecError(f"dependency cycle: {cycle}")
        state[name] = visiting
        for dep in sorted(by_name[name].depends_on):
            visit(dep, (*path, name))
        state[name] = done

    for name in sorted(by_name):
        visit(name, ())


def sublayers(specs: Iterable[ModuleSpec], layer: int, plane: Plane = Plane.DATA) -> list[list[str]]:
    """ماژول‌های یک لایه را به زیرلایه‌ها می‌شکند (بالا به پایین).

    لایه‌ای که یال هم‌لایهٔ اعلام‌شده دارد دو زیرلایه می‌شود (۰۱ §۵-۲ بند ۱): مثلاً L2 به `catalog` بالای `parties`
    و L4 به `treasury` بالای `inventory | tax | assets`. هر زیرلایه فهرست مرتب خواهرهای مستقل است.
    """
    members = {s.name: s for s in specs if s.layer == layer and s.plane is plane}
    remaining = set(members)
    levels: list[list[str]] = []
    placed: set[str] = set()
    while remaining:
        # پایین‌ترین زیرلایه: ماژول‌هایی که هیچ وابستگی هم‌لایهٔ جای‌نگرفته ندارند
        ready = sorted(n for n in remaining if not ((members[n].depends_on & set(members)) - placed))
        if not ready:
            raise ModuleSpecError(f"cycle among same-layer modules of L{layer}: {sorted(remaining)}")
        levels.append(ready)
        placed |= set(ready)
        remaining -= set(ready)
    levels.reverse()
    return levels
