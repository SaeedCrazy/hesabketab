"""`hk lint routes` و `hk lint events` (job `arch-py`): قرارداد مسیرها و رویدادها پیش از اجرا (INV-ARCH-13، INV-API-01).

پایگاه داده لازم ندارد: کاتالوگ مجوز و اشتراک از ردیف‌های SQL طراحی و revisionهای بعدی خوانده می‌شود و آزمون
`contract/test_routes.py` برابری آن را با پایگاه دادهٔ واقعی می‌سنجد.
"""

from __future__ import annotations

import re
import tomllib
from collections import Counter
from collections.abc import Collection, Iterable, Iterator, Mapping
from typing import TYPE_CHECKING, Any

import typer

from hesabketab.cli._base import err, fail, group
from hesabketab.cli._source import repo_root
from hesabketab.kernel.modules import PLANE_ROLES, ModuleSpec, Plane

if TYPE_CHECKING:
    from fastapi import FastAPI
    from fastapi.routing import APIRoute

    from hesabketab.contracts.events import DomainEvent
    from hesabketab.kernel.http.route import RoutePolicy

__all__ = ["catalog_rows", "event_problems", "register", "renderer_problems", "route_problems"]

_PATH_RE = re.compile(r"/(?:api|internal)/v1(?:/(?:[a-z0-9]+(?:-[a-z0-9]+)*|\{[a-z][a-z0-9_]*\}))+(?:\.json)?")
_OPERATION_RE = re.compile(r"[a-z]+(?:_[a-z0-9]+){2,}")
_KERNEL_AREAS = frozenset({"meta", "system"})
_SAFE = frozenset({"GET", "HEAD"})
# ۰۱ §۵-۸ «کجا اجباری است»؛ افزون بر money_moving و returns_secret
_KEY_REQUIRED_RE = re.compile(
    r"/api/v1/(?:.+/bulk|pos/sync/push|uploads/\{[^}]+\}/complete|.+/redeliver|system/(?:updates|backups)(?:/.+)?)"
)
_FORBIDDEN_FIELD_RE = re.compile(
    r"(?:.*_)?(?:secret|token|password|pin|otp|cvv2?|private_key|api_key|national_(?:id|code)|card_number|pan|iban|sheba"
    r"|mobile|phone|email|address|note|notes|memo|comment|free_text)"
)


def catalog_rows(relation: str) -> list[tuple[str, str]]:
    """دو ستون نخست هر ردیفی که SQL طراحی و revisionهای بعدی در `relation` درج می‌کنند."""
    from hesabketab.kernel.db.migration_lint import load_revisions
    from hesabketab.kernel.db.sqlfiles import read_files

    scripts = [f.path.read_text(encoding="utf-8") for f in read_files(Plane.DATA)]
    scripts += [r.sql for r in load_revisions(Plane.DATA)[0] if r.down_revision is not None]
    insert = re.compile(rf"INSERT INTO {re.escape(relation)}\s*\([^)]*\)\s*VALUES(?P<rows>.*?)ON CONFLICT", re.DOTALL)
    row = re.compile(r"\(\s*'([^']+)',\s*('?[^',]+'?)")
    return [
        (m[1], m[2].strip("'"))
        for script in scripts
        for block in insert.finditer(script)
        for m in row.finditer(block[1])
    ]


# ---------------------------------------------------------------- مسیرها


def route_problems(
    app: FastAPI,
    permissions: Collection[str],
    modules: Collection[str],
    plane: Plane = Plane.DATA,
    *,
    internal: bool = False,
) -> list[str]:
    """نقض‌های قرارداد مسیر در یک برنامهٔ ساخته‌شده؛ مسیر پنهان از OpenAPI هم سنجیده می‌شود."""
    from fastapi.routing import APIRoute

    from hesabketab.kernel.http.route import policy_of
    from hesabketab.kernel.http.surface import OPEN_PATHS, surface_problems

    problems = list(surface_problems(app, plane, internal=internal))
    routes = [r for r in app.routes if isinstance(r, APIRoute) and (r.include_in_schema or r.path not in OPEN_PATHS)]
    versioned = {_shape(r) for r in routes if _has_version(r)}
    seen: Counter[str] = Counter()
    for route in routes:
        policy = policy_of(route.endpoint)
        name = route.operation_id or f"{sorted(route.methods)} {route.path}"
        seen.update([f"operationId {name}", *(f"{method} {_shape(route)}" for method in route.methods)])
        problems += [f"{name}: {p}" for p in _shape_problems(route, modules)]
        if policy is not None:
            problems += [f"{name}: {p}" for p in _policy_problems(route, policy, permissions)]
        if route.methods & {"PUT", "PATCH", "DELETE"} and _shape(route) in versioned and not _takes_version(route):
            problems.append(f"{name}: a versioned resource is changed without If-Match")
    problems += [f"{what} is defined {count} times" for what, count in seen.items() if count > 1]
    return problems


def renderer_problems(rendered: Iterable[str], operations: Iterable[str]) -> list[str]:
    """نمای بازپخشی که نام منبعش با هیچ مسیری نمی‌خواند هرگز صدا زده نمی‌شود."""
    from hesabketab.kernel.http.route import resource_type_of

    known = {resource_type_of(operation) for operation in operations}
    return [f"the replay renderer of {name} belongs to no route" for name in sorted(set(rendered) - known)]


def _shape(route: APIRoute) -> str:
    return re.sub(r"\{[^}]*\}", "{}", route.path)


def _shape_problems(route: APIRoute, modules: Collection[str]) -> Iterator[str]:
    if not _PATH_RE.fullmatch(route.path):
        yield f"path {route.path} is not /api/v1/<kebab-case> or /internal/v1/<kebab-case>"
    if not _OPERATION_RE.fullmatch(route.operation_id or ""):
        yield "operation_id must be <module>_<resource>_<action>"
    elif (area := (route.operation_id or "").split("_", 1)[0]) not in {*modules, *_KERNEL_AREAS} and not any(
        (route.operation_id or "").startswith(f"{m}_") for m in modules
    ):
        yield f"operation_id starts with {area!r}, which is not a module"


def _policy_problems(route: APIRoute, policy: RoutePolicy, permissions: Collection[str]) -> Iterator[str]:
    from hesabketab.kernel.context import TxMode
    from hesabketab.kernel.http.route import Idem, RateClass, route_name

    required = policy.idempotency is Idem.REQUIRED
    if policy.permission is not None and policy.permission not in permissions:
        yield f"permission {policy.permission} is not in core.permission"
    if policy.tx is TxMode.WRITE and route.methods <= _SAFE:
        yield "a GET route may not open a WRITE transaction"
    if route.methods - _SAFE and route.methods & _SAFE:
        yield "one route serves safe and unsafe methods"
    if (_KEY_REQUIRED_RE.fullmatch(route.path) or (policy.returns_secret and not policy.public)) and not required:
        yield "Idempotency-Key must be required here (01 §5-8)"
    if route.path.endswith("/bulk") and policy.rate_class is not RateClass.BULK:
        yield "a /bulk route needs rate_class=RateClass.BULK"
    if policy.allow_in_read_only_tenant and route_name(route.operation_id or "") not in _route_allowlist():
        yield f"route {route_name(route.operation_id or '')} is not in deploy/ci/read-only-allowlist.toml"
    if policy.raw_body is not None and route.body_field is not None:
        yield "a raw_body route reads request.stream(); it cannot also take a parsed body"
    if _is_page(route) and "cursor" not in _parameters(route):
        yield "a list route needs KeysetQuery (cursor, limit, sort)"


def _route_allowlist() -> frozenset[str]:
    path = repo_root() / "deploy" / "ci" / "read-only-allowlist.toml"
    rows = tomllib.loads(path.read_text(encoding="utf-8"))["executor"]
    return frozenset(r["name_pattern"] for r in rows if r["kind"] == "route")


def _parameters(route: APIRoute) -> frozenset[str]:
    from fastapi.dependencies.utils import get_flat_dependant

    flat = get_flat_dependant(route.dependant)
    return frozenset(p.alias for p in (*flat.query_params, *flat.header_params))


def _fields(model: Any) -> Mapping[str, Any]:
    return getattr(model, "model_fields", {})


def _has_version(route: APIRoute) -> bool:
    """آیا این مسیر نسخهٔ منبع را نشان می‌دهد؟ همان نشانی با هر روش دیگری نسخه می‌خواهد (حذف هم)."""
    return "row_version" in _fields(route.response_model)


def _takes_version(route: APIRoute) -> bool:
    """نسخه فقط در سرآیند است (برنامهٔ فاز ۱ §۱.۷)؛ نسخهٔ درون بدنه پاسخ ۴۲۸ و ۴۱۲ یکسان نمی‌دهد."""
    return "If-Match" in _parameters(route)


def _is_page(route: APIRoute) -> bool:
    return {"data", "page"} <= set(_fields(route.response_model))


def lint_routes() -> None:
    """Every route: hk_route policy, catalogued permission, one definition per resource, mandatory idempotency keys."""
    from hesabketab.app import create_app
    from hesabketab.kernel.http.idempotency import rendered_resources
    from hesabketab.kernel.http.openapi import api_routes
    from hesabketab.registry import load_specs

    permissions = {code for code, _ in catalog_rows("core.permission")}
    modules = {s.name for s in load_specs()}
    problems: set[str] = set()
    operations: set[str] = set()
    count = 0
    for plane, roles in PLANE_ROLES.items():
        for role in roles:
            for internal in (False, True):
                app = create_app(plane, role, internal=internal)
                problems.update(route_problems(app, permissions, modules, plane, internal=internal))
                operations.update(route.operation_id or "" for route, _ in api_routes(app))
                count = max(count, len(app.routes))
    problems.update(renderer_problems(rendered_resources(), operations))
    if problems:
        fail("\n".join(sorted(problems)))
    typer.echo(f"{count} routes, {len(permissions)} permissions in the catalogue")


# ---------------------------------------------------------------- رویدادها


def event_problems(
    specs: Iterable[ModuleSpec],
    models: Mapping[str, type[DomainEvent]],
    subscribers: Mapping[str, bool],
    subscriptions: Collection[tuple[str, str]],
) -> list[str]:
    """`subscribers`: نام ← ordered؛ `subscriptions`: (نوع رویداد، مشترک) در کاتالوگ پایگاه داده."""
    specs = list(specs)
    problems: list[str] = []
    published = {event for spec in specs for event in spec.publishes}
    for name, model in models.items():
        if name not in published:
            problems.append(f"event {name} has a schema but no ModuleSpec publishes it")
        problems += [f"event {name}: {p}" for p in _payload_problems(model.model_json_schema())]
    for spec in specs:
        for declared in spec.event_subscriptions:
            catalog = {event for event, subscriber in subscriptions if subscriber == declared.subscriber}
            if declared.subscriber not in subscribers:
                problems.append(f"{spec.name}: subscriber {declared.subscriber} is not in core.event_subscriber")
                continue
            if subscribers[declared.subscriber] is not declared.ordered:
                problems.append(f"{spec.name}: {declared.subscriber} differs from the catalogue in `ordered`")
            if catalog != declared.event_types:
                difference = sorted(catalog ^ declared.event_types)
                problems.append(
                    f"{spec.name}: {declared.subscriber} differs from core.event_subscription: {difference}"
                )
    return problems


def _payload_problems(schema: Any) -> Iterator[str]:
    """رویداد شناسه‌محور است: نه راز و دادهٔ شخصی، نه متن آزاد و نه عدد اعشاری (۰۱ §۴-۲)."""
    if isinstance(schema, list):
        for item in schema:
            yield from _payload_problems(item)
    if not isinstance(schema, dict):
        return
    if schema.get("type") == "number":
        yield "a payload has no floating point numbers; send amounts as strings"
    for name in schema.get("properties", {}):
        if _FORBIDDEN_FIELD_RE.fullmatch(name):
            yield f"field {name!r} may not be in an event payload"
    for value in schema.values():
        yield from _payload_problems(value)


def lint_events() -> None:
    """Event payload schemas, and ModuleSpec subscriptions against core.event_subscriber/core.event_subscription."""
    from hesabketab.kernel.http.meta import event_models
    from hesabketab.registry import load_specs

    specs = [s for s in load_specs() if s.plane is Plane.DATA]
    subscribers = {name: ordered == "true" for name, ordered in catalog_rows("core.event_subscriber")}
    subscriptions = set(catalog_rows("core.event_subscription"))
    if problems := event_problems(specs, event_models(), subscribers, subscriptions):
        fail("\n".join(problems))
    declared = {d.subscriber for s in specs for d in s.event_subscriptions}
    typer.echo(
        f"{len(event_models())} event schemas, {len(declared)} of {len(subscribers)} catalogued subscribers built"
    )
    if waiting := sorted(set(subscribers) - declared):
        err(f"no handler yet: {', '.join(waiting)}")


def register(app: typer.Typer) -> None:
    lint = group(app, "lint")
    lint.command("routes")(lint_routes)
    lint.command("events")(lint_events)
