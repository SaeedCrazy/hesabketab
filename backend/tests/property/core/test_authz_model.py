"""مجوز مؤثر با یک الگوی مرجع سادهٔ پایتون یکی است (INV-AUTHZ-04؛ ۰۲ §۵.۳).

الگو جدا از کد نوشته شده و از `core.domain.authz` چیزی نمی‌گیرد. پایگاه داده واقعی است: نقش و انتساب تصادفی با زمان،
دامنه، لغو، عضو معلق، کلید API، حساب سرویس، دستگاه و جلسهٔ پشتیبانی.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlalchemy import Integer, Uuid, func, literal, select, union_all
from tests.support.authz import DIMENSIONS, assign, new_role, role_id, scope_row
from tests.support.database import Database
from tests.support.identity import Person, person
from tests.support.runtime import rows
from tests.support.tenants import SeedTenant, ctx_for, open_support_session

from hesabketab.core.api.authz import AuthzService, ScopeColumns, ScopedQuery
from hesabketab.core.domain.authz import Caller as Attenuation
from hesabketab.core.domain.authz import Catalog, EffectivePermissions, Grant, PermissionDef
from hesabketab.core.infra.authz import AUTHZ_CACHE
from hesabketab.kernel.context import Impersonation, Principal, RequestContext, TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.http.authorizer import ScopeRef, configure_authorizer
from hesabketab.kernel.http.errors import ErrorCode, ProblemError

pytestmark = [pytest.mark.db, pytest.mark.inv("INV-AUTHZ-04")]

# از هر جنس مجوز چندتا: بی بُعد، یک بُعد، چند بُعد، خواندنی، خروجی، بی حساب سرویس، نوشتنی برای پشتیبان، بحرانی، ناشناخته
WATCHED = (
    "core.member.read", "core.member.manage", "core.role.assign", "core.audit.read", "core.audit.export",
    "core.approval.request.read", "core.approval.request.decide", "core.numbering.manage", "core.numbering.read",
    "core.setting.self", "core.export.create", "core.file.upload", "ledger.journal.read", "ledger.journal.post",
    "ledger.report.read", "ledger.report.export", "treasury.transfer.create", "payroll.salary.read", "pos.shift.open",
    "sales.delivery.post", "migration.job.commit", "core.no.such",
)  # fmt: skip
A, B, C = (UUID(int=n) for n in (0xA, 0xB, 0xC))


@dataclass(frozen=True)
class Known:
    """یک مجوز کاتالوگ."""

    dims: frozenset[str]
    service: bool
    support_write: bool


@dataclass
class ModelRole:
    permissions: set[str] | Literal["*"]
    active: bool = True


@dataclass
class ModelGrant:
    role: UUID
    scopes: Mapping[str, frozenset[UUID]]
    live: bool


@dataclass
class Model:
    """الگوی مرجع: همان چند سطر ۰۲ §۵.۳."""

    catalog: Mapping[str, Known]
    roles: dict[UUID, ModelRole] = field(default_factory=dict)
    grants: dict[UUID, ModelGrant] = field(default_factory=dict)
    active_member: bool = True
    support_template: frozenset[str] = frozenset()

    def allows(self, who: Caller, permission: str, scope: Mapping[str, UUID]) -> bool:
        if permission not in self.catalog or not self._caller_may(who, permission):
            return False
        if who.support is not None and not who.as_member:  # به‌جای هیچ عضوی نیست، پس نقش عضو را هم ندارد
            return permission in self.support_template
        return self.active_member and any(self._gives(grant, permission, scope) for grant in self.grants.values())

    def _caller_may(self, who: Caller, permission: str) -> bool:
        known = self.catalog[permission]
        if who.kind == "device" or (who.key is not None and permission not in who.key):
            return False
        if (who.kind == "service" or who.key is not None) and not known.service:
            return False
        if who.support is None:
            return True
        if permission.endswith((".export", ".download")) or permission.startswith("core.export."):
            return False
        reads = permission.endswith((".read", ".view", ".list"))
        return reads or (who.support == "read_write" and known.support_write)

    def _gives(self, grant: ModelGrant, permission: str, scope: Mapping[str, UUID]) -> bool:
        role = self.roles[grant.role]
        if not grant.live or not role.active or (role.permissions != "*" and permission not in role.permissions):
            return False
        return all(scope.get(dim) in grant.scopes[dim] for dim in self.catalog[permission].dims if dim in grant.scopes)


@dataclass(frozen=True)
class Caller:
    kind: Literal["user", "service", "device"] = "user"
    key: frozenset[str] | None = None
    support: Literal["read_only", "read_write"] | None = None
    as_member: bool = True

    def context(self, who: Person, support: Impersonation | None) -> RequestContext:
        if self.kind == "device":
            principal = Principal("device", None, device_id=UUID(int=4))
        elif not self.as_member:
            principal = Principal("system", None)
        else:
            principal = Principal(self.kind, who.user_id, api_key_id=UUID(int=3) if self.key is not None else None)
        return ctx_for(who.member, principal=principal, impersonation=support, api_key_permissions=self.key)


def catalog_of(db: Database) -> dict[str, Known]:
    found = rows(db, "SELECT * FROM core.permission WHERE deprecated_at IS NULL")
    return {
        row["code"]: Known(
            frozenset(row["scope_dimensions"]), row["allow_service_account"], row["allow_impersonation_write"]
        )
        for row in found
    }


def support_template(db: Database) -> frozenset[str]:
    sql = "SELECT permission_code FROM core.role_template_permission WHERE template_code = 'support_readonly'"
    return frozenset(row["permission_code"] for row in rows(db, sql))


ids = st.frozensets(st.sampled_from([A, B, C]), min_size=1, max_size=2)
scopes = st.dictionaries(st.sampled_from(DIMENSIONS), ids, max_size=3)
bundles = st.sets(st.sampled_from(WATCHED[:-1]), max_size=8)
keys = st.frozensets(st.sampled_from(WATCHED), max_size=8)
callers = st.one_of(
    st.just(Caller()),
    st.builds(Caller, kind=st.sampled_from(["user", "service", "device"]), key=st.none() | keys),
    st.sampled_from([Caller(support="read_only"), Caller(support="read_only", as_member=False)]),
    st.just(Caller(support="read_write")),  # جلسهٔ نوشتنی همیشه به‌جای یک عضو است (CHECK پایگاه داده)
)
objects = st.dictionaries(st.sampled_from(DIMENSIONS), st.sampled_from([A, B, C]), max_size=7)
periods = st.sampled_from(["now", "now", "now", "past", "future", "ending"])
actions = st.lists(
    st.one_of(
        st.tuples(st.just("role"), bundles),
        st.tuples(st.just("grant"), st.integers(0, 9), scopes, periods),
        st.tuples(st.just("grant_owner"), scopes),
        st.tuples(st.just("revoke"), st.integers(0, 9)),
        st.tuples(st.just("edit"), st.integers(0, 9), bundles),
        st.tuples(st.just("switch"), st.integers(0, 9)),
        st.tuples(st.just("member"), st.sampled_from(["active", "active", "suspended", "removed"])),
    ),
    min_size=1,
    max_size=10,
)
PERIODS = {  # نسبت به همین لحظه: آغاز، پایان، زنده؟
    "now": (timedelta(hours=-1), None, True),
    "ending": (timedelta(hours=-1), timedelta(hours=1), True),
    "past": (timedelta(hours=-2), timedelta(hours=-1), False),
    "future": (timedelta(hours=1), None, False),
}


class World:
    """یک عضو تازه؛ هر کار هم در پایگاه داده انجام می‌شود و هم در الگو."""

    def __init__(self, db: Database, tenant: SeedTenant, model: Model) -> None:
        self.db, self.tenant, self.model = db, tenant, model
        self.who = person(db, tenant)
        self.owner_role = role_id(db, tenant, "owner")
        model.roles[self.owner_role] = ModelRole("*")
        self.own_roles: list[UUID] = []

    def run(self, action: tuple[Any, ...]) -> None:
        match action:
            case ("role", permissions):
                role = new_role(self.db, self.tenant, *permissions)
                self.model.roles[role] = ModelRole(set(permissions))
                self.own_roles.append(role)
            case ("grant", index, limits, period) if self.own_roles:
                self._grant(self.own_roles[index % len(self.own_roles)], limits, period)
            case ("grant_owner", limits):
                self._grant(self.owner_role, limits, "now")
            case ("revoke", index) if self.model.grants:
                gone = sorted(self.model.grants)[index % len(self.model.grants)]
                self.model.grants[gone].live = False
                sql = "UPDATE core.role_assignment SET revoked_at = now(), revoked_by = %s WHERE id = %s"
                self._write(sql, self.tenant.owner.user_id, gone)
            case ("edit", index, permissions) if self.own_roles:
                role = self.own_roles[index % len(self.own_roles)]
                self.model.roles[role].permissions = set(permissions)
                with self.db.admin() as conn:  # همان کاری که فرایند دیگری از برنامه می‌کند: کش این فرایند خبر ندارد
                    conn.execute("DELETE FROM core.role_permission WHERE role_id = %s", (role,))
                    conn.execute(
                        "INSERT INTO core.role_permission (tenant_id, role_id, permission_code)"
                        " SELECT %s, %s, unnest(%s::text[])",
                        (self.tenant.id, role, list(permissions)),
                    )
                    conn.execute("UPDATE core.role SET updated_at = now() WHERE id = %s", (role,))
            case ("switch", index) if self.own_roles:
                role = self.own_roles[index % len(self.own_roles)]
                self.model.roles[role].active = not self.model.roles[role].active
                self._write("UPDATE core.role SET is_active = NOT is_active WHERE id = %s", role)
            case ("member", status):
                self.model.active_member = status == "active"
                self._write(
                    "UPDATE core.tenant_membership SET status = %s WHERE id = %s", status, self.who.membership_id
                )
            case _:
                pass  # هنوز نقشی یا انتسابی نیست که عوض شود

    def _grant(self, role: UUID, limits: Mapping[str, frozenset[UUID]], period: str) -> None:
        start, end, live = PERIODS[period]
        now = datetime.now(UTC)  # noqa: TID251 — با now() پایگاه داده سنجیده می‌شود
        assignment = assign(
            self.db,
            self.tenant,
            self.who.membership_id,
            role,
            valid_from=now + start,
            valid_to=now + end if end is not None else None,
        )
        with self.db.admin() as conn:  # شناسه‌ها ساختگی‌اند: انبار و صندوق مال ماژول‌های دیگر است
            conn.execute("SET session_replication_role = replica")
            for dimension, values in limits.items():
                for value in values:
                    scope_row(conn, self.tenant, assignment, dimension, value)
        self.model.grants[assignment] = ModelGrant(role, limits, live)

    def _write(self, sql: str, *params: object) -> None:
        with self.db.admin() as conn:
            conn.execute("SET session_replication_role = replica")  # هر گذار عضویت، بی نگهبان‌های خودش
            conn.execute(sql, params)
            if "core.role " in sql:
                conn.execute("UPDATE core.role SET row_version = row_version + 1 WHERE id = %s", (params[-1],))


def scope_ref(target: Mapping[str, UUID]) -> ScopeRef:
    return ScopeRef(**{f"{dimension}_id": value for dimension, value in target.items()})


@given(steps=actions, who=callers, targets=st.lists(objects, min_size=1, max_size=4))
@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
async def test_inv_authz_04_reference_model(
    db: Database,
    db_router: DbRouter,
    tenant_a: SeedTenant,
    steps: list[tuple[Any, ...]],
    who: Caller,
    targets: list[dict[str, UUID]],
) -> None:
    """پس از هر کار، پاسخ سرویس (با کش گرم) در هر مجوز و هر شیء همان پاسخ الگوست."""
    model = Model(catalog_of(db), support_template=support_template(db))
    world = World(db, tenant_a, model)
    target = world.who.user_id if who.as_member else None
    support = open_support_session(db, tenant_a, who.support, target=target) if who.support else None
    ctx = who.context(world.who, support)
    service = AuthzService()
    for step in [None, *steps]:
        if step is not None:
            world.run(step)
        async with unit_of_work(ctx, TxMode.READ) as uow:
            for permission in WATCHED:
                expected = [model.allows(who, permission, target) for target in (*targets, {})]
                got = [await service.holds(uow, permission, scope_ref(t)) for t in (*targets, {})]
                assert got == expected, (permission, targets)
                anywhere = await service.holds(uow, permission)
                assert anywhere or not any(expected), permission
                assert await _filter_allows(service, uow, permission, targets) == expected[:-1]


async def _filter_allows(
    service: AuthzService, uow: Any, permission: str, targets: list[dict[str, UUID]]
) -> list[bool]:
    effective = await service.effective(uow)
    found = effective.scope_filter(permission)
    return [found is not None and found.allows(scope_ref(t)) for t in targets]


@given(
    base=st.lists(st.tuples(bundles, scopes), min_size=1, max_size=4),
    dimension=st.sampled_from(DIMENSIONS),
    limit=ids,
    who=callers,
    key=st.frozensets(st.sampled_from(WATCHED), max_size=8),
    targets=st.lists(objects, min_size=1, max_size=6),
)
def test_inv_authz_04_a_restriction_never_adds_access(
    base: list[tuple[set[str], dict[str, frozenset[UUID]]]],
    dimension: str,
    limit: frozenset[UUID],
    who: Caller,
    key: frozenset[str],
    targets: list[dict[str, UUID]],
) -> None:
    """یک بُعد محدودتر، کلید با مجوز کمتر یا جلسهٔ پشتیبانی، هیچ‌گاه دری را باز نمی‌کند که بسته بود."""
    catalog = Catalog(
        {
            code: PermissionDef(
                code=code,
                module=code.partition(".")[0],
                title_key=code,
                risk="normal",
                scope_dimensions=frozenset(DIMENSIONS[index % 3 : index % 7]),
                allow_service_account=index % 4 != 0,
                allow_impersonation_write=index % 5 == 0,
            )
            for index, code in enumerate(WATCHED[:-1])
        },
        {},
    )

    def effective(
        grants: list[tuple[set[str], dict[str, frozenset[UUID]]]], caller: Attenuation
    ) -> EffectivePermissions:
        flat = tuple(Grant(frozenset(permissions), limits) for permissions, limits in grants)
        return EffectivePermissions(A, B, flat, catalog, caller)

    caller = Attenuation(api_key=who.key, service=who.kind == "service", support=who.support)
    before = effective(base, caller)
    permissions, limits = base[0]
    narrowed = {**limits, dimension: limits.get(dimension, limit) & limit}
    tighter = [
        effective([(permissions, narrowed), *base[1:]], caller),
        effective(base[1:], caller),
        effective(base, replace(caller, api_key=key if caller.api_key is None else caller.api_key & key)),
        effective(base, replace(caller, service=True)),
        effective(base, replace(caller, support="read_only")),
    ]
    for permission in WATCHED:
        for target in targets:
            scope = scope_ref(target)
            for after in tighter:
                assert not after.allows(permission, scope) or before.allows(permission, scope), permission
    for target in targets:
        for after in tighter:
            places = ("company", "branch")
            assert not after.reach(*places).allows(scope_ref(target)) or before.reach(*places).allows(scope_ref(target))


@given(limits=st.lists(scopes, max_size=4), rows=st.lists(objects, max_size=12))
@settings(suppress_health_check=[HealthCheck.function_scoped_fixture], deadline=None)
async def test_scope_filter_property(
    db: Database,
    db_router: DbRouter,
    tenant_a: SeedTenant,
    limits: list[dict[str, frozenset[UUID]]],
    rows: list[dict[str, UUID]],
) -> None:
    """ردیف‌های فهرست درست همان‌هایی‌اند که `holds` یکی‌یکی می‌پذیرد؛ بُعدی که ردیف یا جدول ندارد هم همین است."""
    permission = "treasury.transfer.create"  # شرکت، شعبه و صندوق
    world = World(db, tenant_a, Model(catalog_of(db)))
    role = new_role(db, tenant_a, permission)
    world.model.roles[role] = ModelRole({permission})
    for limit in limits:
        world._grant(role, limit, "now")
    dims = sorted(world.model.catalog[permission].dims)
    assert len(dims) > 1
    service = AuthzService()
    previous = configure_authorizer(service)
    try:
        async with unit_of_work(ctx_for(world.who.member), TxMode.READ) as uow:
            values = [[*(row.get(d) for d in DIMENSIONS), n] for n, row in enumerate(rows)]
            source = _values(values)
            for shown in (dims, dims[:-1]):  # دومی جدولی است که ستون یکی از بُعدها را ندارد
                columns = ScopeColumns(**{f"{d}_id": source.c[f"{d}_id"] for d in shown})
                visible = [{d: v for d, v in row.items() if d in shown} for row in rows]
                expected = [n for n, row in enumerate(visible) if await service.holds(uow, permission, scope_ref(row))]
                query = ScopedQuery(permission, columns)
                if not limits:  # هیچ انتسابی: ۴۰۳، نه فهرست خالی
                    with pytest.raises(ProblemError) as refused:
                        await query.apply(uow, select(source.c.n))
                    assert refused.value.code is ErrorCode.AUTH_FORBIDDEN
                    continue
                stmt = await query.apply(uow, select(source.c.n))
                assert sorted(await uow.session.scalars(stmt)) == expected
    finally:
        configure_authorizer(previous)


def _values(rows: list[list[Any]]) -> Any:
    """جدول ساختگی با همهٔ بُعدها، بی نیاز به DDL."""
    names = [*(f"{d}_id" for d in DIMENSIONS), "n"]
    empty = [None] * len(DIMENSIONS) + [-1]
    selects = [
        select(
            *(literal(v, Integer() if name == "n" else Uuid()).label(name) for name, v in zip(names, row, strict=True))
        )
        for row in [empty, *rows]
    ]
    everything = union_all(*selects).subquery()
    return select(everything).where(everything.c.n >= 0).subquery()


async def test_inv_authz_04_the_cache_does_not_grow_with_every_check(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    """بررسی دوبارهٔ همان نقش پرس‌وجوی مجوز ندارد و چیزی به کش نمی‌افزاید."""
    who = person(db, tenant_a)
    assign(db, tenant_a, who.membership_id, new_role(db, tenant_a, "core.member.read"))
    AUTHZ_CACHE.clear()
    for _ in range(3):
        async with unit_of_work(ctx_for(who.member), TxMode.READ) as uow:
            assert await AuthzService().holds(uow, "core.member.read")
            assert await uow.session.scalar(select(func.now())) is not None
    assert len(AUTHZ_CACHE) == 1
