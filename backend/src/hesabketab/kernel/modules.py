"""قرارداد ماژول: `ModuleSpec` نسخهٔ ۲، نقش فرایند و صفحه (۰۱ §۵-۳، ۰۲ §۵.۱۸، D-08).

هر ماژول در `__init__.py` خودش یک `SPEC: ModuleSpec` دارد که `compose_spec` از هویت ماژول و تکه‌های `_spec/<area>.py`
می‌سازد؛ هر تکه (`FRAGMENT: SpecFragment`) مال یک برش است و هیچ دو برشی یک فایل را ویرایش نمی‌کنند. SPEC فقط داده است:
هر رفتار (روتر، handler، قلاب) با مسیر نقطه‌ای `"package.module:attribute"` نام برده می‌شود تا بار کردن شناسنامه‌ها
زیرساخت و FastAPI را import نکند. `hk lint modules` درستی این مسیرها را می‌سنجد. kernel هیچ ماژولی را import نمی‌کند؛
کشف SPECها کار ریشهٔ ترکیب (`hesabketab.registry`) است.
"""

from __future__ import annotations

import importlib
import importlib.util
import pkgutil
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field, fields
from enum import StrEnum
from typing import Any, Literal

__all__ = [
    "DATA_PLANE_ROLES",
    "HTTP_ROLES",
    "PLANE_ROLES",
    "CustomFieldEntitySpec",
    "ExportTableSpec",
    "FieldGuardSpec",
    "GucSpec",
    "ModuleSpec",
    "ModuleSpecError",
    "NotificationCategorySpec",
    "NotificationTemplateSpec",
    "OnboardingStepSpec",
    "PermissionSpec",
    "Plane",
    "PrintModelSpec",
    "ReadinessCheckSpec",
    "Role",
    "SettingSpec",
    "SpecFragment",
    "SubscriptionSpec",
    "compose_spec",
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

HTTP_ROLES: frozenset[Role] = frozenset({Role.API, Role.EDGE, Role.ASSISTANT, Role.PLATFORM_API})  # `hk serve`

# قلاب در این نقش‌ها صدا زده می‌شود؛ ماژولی که در یکی از آن‌ها نباشد بی‌صدا جا می‌ماند: مستأجر بی کدینگ، خروجی بی جدول.
# `hk worker --with-scheduler` زمان‌بند را در نقش worker اجرا می‌کند، پس هر کار زمان‌بند به هر دو نقش نیاز دارد
_HOOK_ROLES: Mapping[str, frozenset[Role]] = {
    "on_tenant_provisioned": frozenset({Role.WORKER, Role.SCHEDULER, Role.MIGRATE}),
    "on_company_created": frozenset({Role.API, Role.WORKER, Role.SCHEDULER, Role.MIGRATE}),
    "export_hooks": frozenset({Role.WORKER, Role.MIGRATE}),
    "control_totals": frozenset({Role.WORKER, Role.MIGRATE}),
    "import_hook": frozenset({Role.MIGRATE}),
    "retention": frozenset({Role.WORKER}),
    "erasure": frozenset({Role.API}),
    "onboarding_steps": frozenset({Role.API}),
    "readiness_checks": frozenset({Role.API}),
    "system_tasks": frozenset({Role.WORKER, Role.SCHEDULER}),
}

_PERMISSION_RE = re.compile(r"^[a-z]+(\.[a-z_]+){2,3}$")
_NAME_RE = re.compile(r"^[a-z][a-z_]*$")
_REF_RE = re.compile(r"^hesabketab(\.[a-z_][a-z0-9_]*)+:[A-Za-z_][A-Za-z0-9_]*$")

Ref = str  # مسیر نقطه‌ای "hesabketab.<module>.<...>:<attribute>"
Risk = Literal["normal", "sensitive", "critical"]
SettingLevel = Literal["tenant", "company", "branch", "user"]
Paper = Literal["a4", "a4_landscape", "a5", "receipt_80", "receipt_58", "label", "card"]


@dataclass(frozen=True, slots=True)
class PermissionSpec:
    """ردیف `core.permission`."""

    code: str  # مثل ledger.journal.post یا core.member.contact.read (02:۱۳.۱۵)
    title_key: str  # کلید i18n (description_key)
    risk: Risk = "normal"
    scope_dimensions: frozenset[str] = frozenset()
    allow_service_account: bool = True
    allow_impersonation_write: bool = False

    @property
    def sensitive(self) -> bool:
        """در پشتیبانی و ورود به‌جای کاربر به‌طور پیش‌فرض داده نمی‌شود."""
        return self.risk != "normal"


@dataclass(frozen=True, slots=True)
class SubscriptionSpec:
    subscriber: str  # مثل tax.moadian
    event_types: frozenset[str]
    ordered: bool  # True: ترتیب برای هر aggregate حفظ شود
    handler: Ref


@dataclass(frozen=True, slots=True)
class SettingSpec:
    """ردیف `core.setting_def` به اندازه‌ای که کد لازم دارد."""

    key: str
    value_type: Literal["bool", "int", "decimal", "text", "enum", "date", "duration_s", "json", "secret_ref"]
    allowed_levels: frozenset[SettingLevel]
    write_permission: str


@dataclass(frozen=True, slots=True)
class ExportTableSpec:
    """ردیف `core.export_table_registry`."""

    table: str  # "schema.table"
    mode: Literal["rows", "hook", "skip"]
    order: int
    pii_columns: tuple[str, ...] = ()
    secret_columns: tuple[str, ...] = ()
    note: str | None = None


@dataclass(frozen=True, slots=True)
class CustomFieldEntitySpec:
    entity_type: str  # "parties.party"
    table: str
    max_fields: int = 50


@dataclass(frozen=True, slots=True)
class NotificationCategorySpec:
    code: str
    default_channels: frozenset[Literal["in_app", "sms", "email"]]
    description_key: str
    is_mandatory: bool = False
    is_security: bool = False


@dataclass(frozen=True, slots=True)
class NotificationTemplateSpec:
    code: str
    category: str
    channel: Literal["in_app", "sms", "email"]
    variables: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class FieldGuardSpec:
    """فیلدی که خواندن یا نوشتنش مجوز جدا دارد (`core.field_guard`)."""

    resource: str  # "parties.party"
    field: str
    read_permission: str
    write_permission: str | None = None
    mask_style: Literal["omit", "null", "partial_last4", "redact"] = "omit"
    is_secret: bool = False


@dataclass(frozen=True, slots=True)
class OnboardingStepSpec:
    code: str
    title_key: str
    status: Ref  # پرس‌وجوی فقط‌خواندنی وضعیت گام
    link: str


@dataclass(frozen=True, slots=True)
class ReadinessCheckSpec:
    """پیش‌نیاز تنظیم یک عملیات (D3-7): کمبودش ← `409 core.setup.required` پیش از شروع."""

    task_code: str  # "ledger.mapping.pos_cash_over_short"
    title_key: str
    check: Ref
    link: str


@dataclass(frozen=True, slots=True)
class PrintModelSpec:
    """ردیف `core.print_model`: مدل چاپ نوع‌داری که ماژول منتشر می‌کند (۰۲ §۵.۱۸؛ موتور چاپ در فاز ۳)."""

    code: str  # "sales.invoice"
    model: Ref  # کلاس pydantic داده‌های چاپ؛ JSON Schema آن همان json_schema ردیف است
    allowed_papers: frozenset[Paper]
    read_permission: str
    description_key: str
    schema_version: int = 1


@dataclass(frozen=True, slots=True)
class GucSpec:
    """پرچم تراکنشی ماژول (R-GUC). `pattern` شکل مقدارهای مجاز است."""

    name: str
    pattern: str


@dataclass(frozen=True, slots=True)
class SpecFragment:
    """بخشی از `ModuleSpec` که یک ناحیه (یک برش) پر می‌کند. نام فیلدها همان فیلدهای `ModuleSpec` است."""

    permissions: tuple[PermissionSpec, ...] = ()
    role_template_grants: Mapping[str, tuple[str, ...]] = field(default_factory=dict, hash=False)
    settings: tuple[SettingSpec, ...] = ()
    publishes: frozenset[str] = frozenset()  # نوع رویدادهای منتشرشده؛ اسکیما در contracts.events.<module>
    event_subscriptions: tuple[SubscriptionSpec, ...] = ()
    job_kinds: Mapping[str, Ref] = field(default_factory=dict, hash=False)  # kind ← مسیر JobSpec
    routers: tuple[Ref, ...] = ()
    export_tables: tuple[ExportTableSpec, ...] = ()
    export_hooks: tuple[Ref, ...] = ()
    control_totals: tuple[Ref, ...] = ()
    custom_field_entities: tuple[CustomFieldEntitySpec, ...] = ()
    retention: tuple[Ref, ...] = ()
    erasure: tuple[Ref, ...] = ()
    notification_categories: tuple[NotificationCategorySpec, ...] = ()
    notification_templates: tuple[NotificationTemplateSpec, ...] = ()
    field_guards: tuple[FieldGuardSpec, ...] = ()
    approval_subject_types: tuple[str, ...] = ()
    on_tenant_provisioned: Ref | None = None  # گام ماژول در فرمان tenant.provision (به ترتیب DAG)
    on_company_created: Ref | None = None
    onboarding_steps: tuple[OnboardingStepSpec, ...] = ()
    print_models: tuple[PrintModelSpec, ...] = ()
    import_hook: Ref | None = None  # بازراستی‌آزمایی ناورداهای تریگری پس از COPY (R-IMPORT)
    posting_tables: tuple[str, ...] = ()  # جدول‌های ثبت قطعی با core.attach_actor_via_guard
    gucs: tuple[GucSpec, ...] = ()
    readiness_checks: tuple[ReadinessCheckSpec, ...] = ()
    # نام درگاه (kernel.ports) ← کلاس یا کارخانه. درگاه کلیددار چند پیاده‌سازی از یک ماژول می‌پذیرد: هر ناحیه چندتایی خودش
    # را می‌نویسد و تکه‌ها به هم می‌پیوندند (approval_handler برای هر نوع سند یکی)
    provides: Mapping[str, Ref | tuple[Ref, ...]] = field(default_factory=dict, hash=False)
    internal_routers: tuple[Ref, ...] = ()  # زیر `/internal/v1` و فقط روی شنوندهٔ داخلی با mTLS (ADR 0018)
    system_tasks: tuple[Ref, ...] = ()  # کارخانهٔ `(Settings) -> SystemTask` برای زمان‌بند سلول

    def refs(self) -> Iterator[Ref]:
        """همهٔ مسیرهای نقطه‌ای این تکه؛ `hk lint modules` هرکدام را import می‌کند."""
        yield from (*self.routers, *self.export_hooks, *self.control_totals, *self.retention, *self.erasure)
        yield from (*self.job_kinds.values(), *self.internal_routers, *self.system_tasks)
        yield from (ref for _, ref in self.provided())
        yield from (s.handler for s in self.event_subscriptions)
        yield from (s.status for s in self.onboarding_steps)
        yield from (c.check for c in self.readiness_checks)
        yield from (m.model for m in self.print_models)
        yield from (h for h in (self.on_tenant_provisioned, self.on_company_created, self.import_hook) if h)

    def provided(self) -> Iterator[tuple[str, Ref]]:
        """(نام درگاه، مسیر) هر پیاده‌سازی."""
        for name, given in self.provides.items():
            for ref in (given,) if isinstance(given, str) else given:
                yield name, ref


@dataclass(frozen=True, slots=True, kw_only=True)
class ModuleSpec(SpecFragment):
    """شناسنامهٔ ماژول.

    افزودهٔ فاز ۰ (ADR 0002): `plane` تا ماژول صفحهٔ کنترل (`platform`) بی‌نیاز از شمارهٔ لایهٔ ساختگی از صفحهٔ داده
    جدا شود. `layer` برای ماژول‌های صفحهٔ داده همان L0..L8 جدول ۰۱ §۵-۱ است؛ `edge` (سیم‌کشی نقش) لایهٔ ۹ دارد.
    """

    name: str
    schema: str | None
    layer: int
    depends_on: frozenset[str]
    enabled_in_roles: frozenset[Role] = frozenset()
    plane: Plane = Plane.DATA
    summary: str = field(default="", compare=False)


class ModuleSpecError(ValueError):
    """نقض قاعدهٔ ساختاری شناسنامه یا DAG ماژول‌ها (۰۱ §۵-۲، §۵-۳)."""


def _merge(name: str, field_name: str, values: list[Any]) -> Any:
    """چند تکه یک فیلد را پر می‌کنند: مجموعه، نگاشت و چندتایی به هم می‌پیوندند؛ قلاب تکی فقط از یک تکه می‌آید."""
    present = [v for v in values if v]
    if not present:
        return values[0]
    if isinstance(present[0], tuple):
        return tuple(item for value in present for item in value)
    if isinstance(present[0], frozenset):
        return frozenset().union(*present)
    if isinstance(present[0], Mapping):
        merged: dict[str, Any] = {}
        for value in present:
            for key, item in value.items():
                if key not in merged:
                    merged[key] = item
                elif isinstance(item, tuple) and isinstance(merged[key], tuple):  # مجوزهای یک قالب، یا provides کلیددار
                    merged[key] = (*merged[key], *item)
                else:
                    raise ModuleSpecError(f"{name}: {field_name}[{key!r}] is defined by two fragments")
        return merged
    if len(present) > 1:
        raise ModuleSpecError(f"{name}: {field_name} is defined by two fragments")
    return present[0]


def compose_spec(
    package: str,
    *,
    schema: str | None,
    layer: int,
    depends_on: frozenset[str],
    enabled_in_roles: frozenset[Role],
    plane: Plane = Plane.DATA,
    summary: str = "",
) -> ModuleSpec:
    """`SPEC` ماژول از هویتش و `FRAGMENT` هر فایل `_spec/<area>.py`. فایل تازه بی تغییر `__init__.py` دیده می‌شود."""
    name = package.rsplit(".", 1)[-1]
    fragments: list[SpecFragment] = [SpecFragment()]
    spec_package = f"{package}._spec"
    if importlib.util.find_spec(spec_package) is not None:
        for info in sorted(pkgutil.iter_modules(importlib.import_module(spec_package).__path__), key=lambda i: i.name):
            fragment = getattr(importlib.import_module(f"{spec_package}.{info.name}"), "FRAGMENT", None)
            if type(fragment) is not SpecFragment:
                raise ModuleSpecError(f"{spec_package}.{info.name} has no FRAGMENT: SpecFragment")
            fragments.append(fragment)
    merged = {f.name: _merge(name, f.name, [getattr(x, f.name) for x in fragments]) for f in fields(SpecFragment)}
    return ModuleSpec(
        name=name,
        schema=schema,
        layer=layer,
        depends_on=depends_on,
        enabled_in_roles=enabled_in_roles,
        plane=plane,
        summary=summary,
        **merged,
    )


def validate_specs(specs: Iterable[ModuleSpec]) -> None:
    """بررسی‌های ساختاری `hk lint modules` (۰۱ §۵-۳) روی مجموعهٔ SPECها؛ هنگام بار شدن فرایند هم اجرا می‌شود.

    - نام یکتا و معتبر؛ اسکیما برابر نام ماژول (یک اسکیما برای هر ماژول) یا None؛
    - هر وابستگی ماژولی موجود، در همان صفحه، با لایهٔ کمتر یا برابر؛
    - یال‌های هم‌لایه چرخه نمی‌سازند و کل گراف DAG است؛
    - ماژول صفحهٔ کنترل به هیچ ماژولی وابسته نیست (فقط kernel و contracts؛ INV-ARCH-07)؛
    - نقش‌های فعال هر ماژول از نقش‌های صفحهٔ خودش‌اند؛ رشتهٔ مجوز الگوی ۰۱ §۵-۳ را دارد؛
    - هر نام (مجوز، رویداد، کار، تنظیم، مدل چاپ) در فضای نام ماژول خودش و یک بار است؛ هر GUC یک مالک دارد.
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
    gucs: dict[str, str] = {}
    for spec in by_name.values():
        _check_own_fields(spec)
        _check_dependencies(spec, by_name)
        for guc in spec.gucs:
            if gucs.setdefault(guc.name, spec.name) != spec.name:
                raise ModuleSpecError(f"GUC {guc.name} is owned by both {gucs[guc.name]} and {spec.name}")
    _assert_acyclic(by_name)


def _check_own_fields(spec: ModuleSpec) -> None:
    if spec.name in spec.depends_on:
        raise ModuleSpecError(f"{spec.name}: depends on itself")
    if spec.plane is Plane.CONTROL and spec.depends_on:
        raise ModuleSpecError(f"{spec.name}: control-plane module may depend only on kernel and contracts")
    bad_roles = spec.enabled_in_roles - PLANE_ROLES[spec.plane]
    if bad_roles:
        raise ModuleSpecError(f"{spec.name}: roles {sorted(bad_roles)} are not {spec.plane} roles")
    granted = {code for codes in spec.role_template_grants.values() for code in codes}
    for code in sorted({p.code for p in spec.permissions} | granted):
        if not _PERMISSION_RE.fullmatch(code):
            raise ModuleSpecError(f"{spec.name}: invalid permission code {code!r}")
    for ref in spec.refs():
        if not _REF_RE.fullmatch(ref) or not ref.startswith(f"hesabketab.{spec.name}."):
            raise ModuleSpecError(f"{spec.name}: {ref!r} is not a dotted path inside the module")
    for name, needed in _HOOK_ROLES.items():
        if getattr(spec, name) and (absent := needed - spec.enabled_in_roles):
            raise ModuleSpecError(f"{spec.name}: {name} also runs in {sorted(absent)}, where the module is not enabled")
    _check_own_names(spec)


def _check_own_names(spec: ModuleSpec) -> None:
    for kind, names in _own_names(spec).items():
        for value in names:
            if kind not in {"guc", "subscriber"} and value.split(".", 1)[0] != spec.name:
                raise ModuleSpecError(f"{spec.name}: {kind} {value!r} is outside its namespace")
        duplicates = {n for n in names if names.count(n) > 1}
        if duplicates:
            raise ModuleSpecError(f"{spec.name}: {kind} {sorted(duplicates)} declared twice")


def _own_names(spec: ModuleSpec) -> dict[str, list[str]]:
    return {
        "permission": [p.code for p in spec.permissions],
        "event": sorted(spec.publishes),
        "job kind": sorted(spec.job_kinds),
        "subscriber": [s.subscriber for s in spec.event_subscriptions],
        "setting": [s.key for s in spec.settings],
        "notification category": [c.code for c in spec.notification_categories],
        "print model": [m.code for m in spec.print_models],
        "guc": [g.name for g in spec.gucs],
    }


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
