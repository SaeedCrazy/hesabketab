"""ساخت مستأجر از فرمان امضاشده (۰۲ §۵.۲۱): دقیقاً یک مستأجر کامل، با هر ترتیب شکست، تکرار و هم‌زمانی (INV-TEN-07)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from psycopg.rows import dict_row
from sqlalchemy import text
from tests.support.concurrency import failures, race
from tests.support.database import Database
from tests.support.tenancy import ControlDesk, wired

from hesabketab.app import modules_for
from hesabketab.contracts.control import TenantProvisionCommand
from hesabketab.contracts.fiscal import FirstFiscalYear
from hesabketab.core.api.tenancy import CompanyInput, ProvisionInput
from hesabketab.core.api.tenancy_state import ControlNotReadyError, DesiredStateApplier, TenantProvisioningService
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.installed import InstalledModules
from hesabketab.kernel.modules import ModuleSpec, Plane, Role
from hesabketab.kernel.security.signing import Refusal, UntrustedDocumentError
from hesabketab.registry import resolve_ref

pytestmark = [pytest.mark.db, pytest.mark.inv("INV-TEN-07")]
DESK = ControlDesk()


@pytest.fixture(autouse=True)
def _process() -> Iterator[None]:
    with wired():
        yield


CHAIN = ("core", "alpha", "beta", "gamma", "delta")  # هسته و چهار ماژول ساختگی پشت سر هم


class Hooks:
    """قلاب‌های ساختگی چهار ماژول: هر اجرا یک ردیف واقعی در همان تراکنش می‌گذارد تا کار نیمه‌تمام دیده شود."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.inputs: list[ProvisionInput | CompanyInput] = []
        self.before: dict[str, Callable[[], None]] = {}

    def modules(self) -> InstalledModules:
        core = next(s for s in modules_for(Plane.DATA, Role.WORKER) if s.name == "core")
        specs = [core]
        for layer, name in enumerate(CHAIN[1:], start=1):
            ref = f"hesabketab.{name}.jobs.x:{name}"
            fields: dict[str, Any] = {"on_company_created": f"{ref}_company"} if name != "beta" else {}
            fields |= {"on_tenant_provisioned": f"{ref}_tenant"} if name != "gamma" else {}
            specs.append(
                ModuleSpec(name=name, schema=None, layer=layer, depends_on=frozenset({CHAIN[layer - 1]}), **fields)
            )
        return InstalledModules.of(specs, self.resolve)

    def resolve(self, ref: str) -> Any:
        if ref.startswith("hesabketab.core."):
            return resolve_ref(ref)
        name, _, kind = ref.partition(":")[2].partition("_")

        async def hook(uow: UnitOfWork, given: ProvisionInput | CompanyInput) -> None:
            self.calls.append(f"{name}.{kind}")
            self.inputs.append(given)
            await uow.session.execute(
                text(
                    "INSERT INTO core.job_schedule (tenant_id, code, kind, cron, timezone, is_system, next_fire_at)"
                    " VALUES (:tenant, :code, 'core.audit.verify', '0 0 1 1 *', 'UTC', true, now() + interval '1 year')"
                ),
                {"tenant": uow.tenant_id, "code": f"test.{name}.{kind}"},
            )
            if name in self.before:
                self.before[name]()

        return hook


def service(hooks: Hooks, **options: Any) -> TenantProvisioningService:
    return TenantProvisioningService(hooks.modules(), **options)


def one(db: Database, sql: str, *args: object) -> dict[str, Any]:
    with db.admin() as conn, conn.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute(sql, args).fetchone()
    assert row is not None
    return dict(row)


def progress(db: Database, cmd: TenantProvisionCommand) -> dict[str, Any]:
    return one(db, "SELECT status, steps, error FROM core.tenant_provisioning WHERE command_id = %s", cmd.command_id)


def marks(db: Database, cmd: TenantProvisionCommand) -> Counter[str]:
    with db.admin() as conn:
        found = conn.execute(
            "SELECT code FROM core.job_schedule WHERE tenant_id = %s AND code LIKE 'test.%%'", (cmd.tenant_id,)
        ).fetchall()
    return Counter(str(row[0]).removeprefix("test.") for row in found)


ALL_HOOKS = [
    "alpha.tenant", "alpha.company", "beta.tenant", "gamma.company", "delta.tenant", "delta.company",
]  # fmt: skip


def assert_complete(db: Database, cmd: TenantProvisionCommand, hooks: Hooks) -> None:
    row = progress(db, cmd)
    assert (row["status"], row["error"]) == ("completed", None)
    assert row["steps"] == dict.fromkeys(CHAIN, "done")
    assert marks(db, cmd) == Counter(ALL_HOOKS)
    counts = one(
        db,
        "SELECT (SELECT count(*) FROM core.tenant WHERE id = %(t)s) AS tenants,"
        " (SELECT count(*) FROM core.company WHERE tenant_id = %(t)s) AS companies,"
        " (SELECT count(*) FROM core.branch WHERE tenant_id = %(t)s) AS branches,"
        " (SELECT count(*) FROM core.tenant_membership WHERE tenant_id = %(t)s AND is_owner) AS owners,"
        " (SELECT count(*) FROM core.outbox_event WHERE tenant_id = %(t)s"
        "   AND event_type = 'core.tenant.provisioned') AS events".replace("%(t)s", f"'{cmd.tenant_id}'"),
    )
    assert counts == {"tenants": 1, "companies": 1, "branches": 1, "owners": 1, "events": 1}


async def test_every_module_runs_once_in_dependency_order(db: Database, db_router: DbRouter) -> None:
    year = FirstFiscalYear(start_date=date(2026, 9, 23), end_date=date(2027, 9, 22))
    hooks, cmd = Hooks(), DESK.command(industry_packs=("cafe",), first_fiscal_year=year)
    ack = await service(hooks).handle(cmd)
    assert ack.created
    assert hooks.calls == ALL_HOOKS
    assert_complete(db, cmd, hooks)
    given = hooks.inputs[0]
    assert isinstance(given, ProvisionInput)
    assert (given.tenant_id, given.owner_user_id, given.company_id) == (
        cmd.tenant_id,
        ack.owner_user_id,
        ack.company_id,
    )
    company = hooks.inputs[1]
    assert company == CompanyInput(
        company_id=ack.company_id,
        code="main",
        name="شرکت نمونه",
        industry_packs=("cafe",),
        first_fiscal_year=year,
    )


async def test_a_repeated_command_changes_nothing(db: Database, db_router: DbRouter) -> None:
    hooks, cmd = Hooks(), DESK.command()
    first = await service(hooks).handle(cmd)
    again = await service(hooks).handle(cmd)
    assert (first.created, again.created) == (True, False)
    assert again.model_dump(exclude={"created"}) == first.model_dump(exclude={"created"})
    assert hooks.calls == ALL_HOOKS
    assert_complete(db, cmd, hooks)


async def test_two_deliveries_at_once_make_one_tenant(db: Database, db_router: DbRouter) -> None:
    hooks, cmd = Hooks(), DESK.command()
    results = await race(4, lambda _: service(hooks).handle(cmd))
    assert failures(results) == []
    assert sum(ack.created for ack in results if not isinstance(ack, Exception)) == 1
    assert_complete(db, cmd, hooks)


class Killed(BaseException):
    """مرگ فرایند: نه `Exception` است و نه `except Exception` محصول آن را می‌بیند."""


@pytest.mark.parametrize("victim", ["alpha", "beta", "delta"])
async def test_a_process_that_dies_between_steps_continues_from_there(
    db: Database, db_router: DbRouter, victim: str
) -> None:
    hooks, cmd = Hooks(), DESK.command()

    def die() -> None:
        del hooks.before[victim]
        raise Killed

    hooks.before[victim] = die
    with pytest.raises(Killed):
        await service(hooks).handle(cmd)
    row = progress(db, cmd)
    assert row["status"] == "modules_running"
    assert set(row["steps"]) == set(CHAIN[: CHAIN.index(victim)])  # گام نیمه‌کاره هیچ ردی ندارد
    assert not any(name.startswith(victim) for name in marks(db, cmd))
    ack = await service(hooks).handle(cmd)
    assert ack.created
    assert_complete(db, cmd, hooks)


async def test_a_failed_module_is_recorded_without_its_message_and_can_resume(
    db: Database, db_router: DbRouter
) -> None:
    hooks, cmd = Hooks(), DESK.command()

    def fail() -> None:
        raise ValueError("شمارهٔ مشتری در متن خطا")

    hooks.before["beta"] = fail
    with pytest.raises(ValueError, match="شمارهٔ"):
        await service(hooks).handle(cmd)
    row = progress(db, cmd)
    assert row["status"] == "failed"
    assert row["steps"] == {"core": "done", "alpha": "done", "beta": "failed"}
    assert row["error"] == {"module": "beta", "code": "ValueError"}
    hooks.before.clear()
    assert (await service(hooks).handle(cmd)).created
    assert_complete(db, cmd, hooks)


async def test_a_passing_trouble_is_not_a_failure(db: Database, db_router: DbRouter) -> None:
    hooks, cmd = Hooks(), DESK.command()

    def busy() -> None:
        raise ProblemError(ErrorCode.CONCURRENCY_LOCKED)

    hooks.before["alpha"] = busy
    with pytest.raises(ProblemError):
        await service(hooks).handle(cmd)
    assert (progress(db, cmd)["status"], progress(db, cmd)["error"]) == ("modules_running", None)
    hooks.before.clear()
    await service(hooks).handle(cmd)
    assert_complete(db, cmd, hooks)


async def test_a_second_order_for_the_same_tenant_is_refused(db: Database, db_router: DbRouter) -> None:
    hooks, cmd = Hooks(), DESK.command()
    await service(hooks).handle(cmd)
    with pytest.raises(ProblemError) as refused:
        await service(hooks).handle(DESK.command(tenant_id=cmd.tenant_id, slug=cmd.slug))
    assert refused.value.code is ErrorCode.TENANT_ALREADY_PROVISIONED
    assert_complete(db, cmd, hooks)


async def test_a_taken_host_name_leaves_nothing_behind(db: Database, db_router: DbRouter) -> None:
    hooks, cmd = Hooks(), DESK.command()
    await service(hooks).handle(cmd)
    other = DESK.command(slug=cmd.slug)
    with pytest.raises(ProblemError) as refused:
        await service(hooks).handle(other)
    assert refused.value.code is ErrorCode.TENANT_SLUG_TAKEN
    assert one(db, "SELECT count(*) AS n FROM core.tenant WHERE id = %s", other.tenant_id)["n"] == 0


async def test_an_owner_who_already_has_an_account_keeps_it(db: Database, db_router: DbRouter) -> None:
    hooks, first = Hooks(), DESK.command()
    owner = (await service(hooks).handle(first)).owner_user_id
    second = DESK.command(owner_mobile=first.owner_mobile, owner_name="نام دیگر")
    assert (await service(Hooks()).handle(second)).owner_user_id == owner
    name = one(db, "SELECT display_name FROM core.app_user WHERE id = %s", owner)["display_name"]
    assert name == first.owner_name


async def test_two_new_tenants_of_one_new_owner_at_once_share_one_user(db: Database, db_router: DbRouter) -> None:
    mobile = DESK.command().owner_mobile
    commands = [DESK.command(owner_mobile=mobile) for _ in range(3)]
    results = await race(3, lambda n: service(Hooks()).handle(commands[n]))
    assert failures(results) == []
    assert len({ack.owner_user_id for ack in results if not isinstance(ack, Exception)}) == 1


async def test_an_expired_order_does_not_start_but_may_finish(db: Database, db_router: DbRouter) -> None:
    past = datetime.now(UTC) - timedelta(days=2)  # noqa: TID251 — زمان صدور سند
    old = DESK.command(issued_at=past, expires_at=past + timedelta(days=1))
    with pytest.raises(UntrustedDocumentError) as refused:
        await service(Hooks()).handle(old)
    assert refused.value.reason is Refusal.EXPIRED
    hooks, cmd = Hooks(), DESK.command()

    def die() -> None:
        del hooks.before["alpha"]
        raise Killed

    hooks.before["alpha"] = die
    with pytest.raises(Killed):
        await service(hooks).handle(cmd)
    await service(hooks).handle(cmd.model_copy(update={"expires_at": past}))
    assert_complete(db, cmd, hooks)


async def test_an_order_for_another_cell_is_refused(db: Database, db_router: DbRouter) -> None:
    with pytest.raises(UntrustedDocumentError) as refused:
        await service(Hooks()).handle(DESK.command(cell_id="cell-2"))
    assert refused.value.reason is Refusal.WRONG_TARGET


async def test_the_first_state_waits_until_the_tenant_is_complete(db: Database, db_router: DbRouter) -> None:
    hooks, cmd = Hooks(), DESK.command()
    hooks.before["beta"] = lambda: (_ for _ in ()).throw(ValueError("x"))
    applier, state = DesiredStateApplier(DESK.documents()), DESK.sign(DESK.state(cmd.tenant_id, cmd.slug))
    with pytest.raises(ControlNotReadyError):
        await applier.apply(state)
    with pytest.raises(ValueError, match="x"):
        await service(hooks).handle(cmd)
    with pytest.raises(ControlNotReadyError):
        await applier.apply(state)
    hooks.before.clear()
    await service(hooks).handle(cmd)
    assert await applier.apply(state) == "applied"
    assert one(db, "SELECT status FROM core.tenant WHERE id = %s", cmd.tenant_id)["status"] == "active"


async def test_a_new_tenant_has_every_schedule_of_every_module(
    db: Database, db_router: DbRouter, request: pytest.FixtureRequest
) -> None:
    """فهرست کامل زمان‌بندی‌های مستأجر تازه با ماژول‌های واقعی؛ زمان‌بندی تازه بی این فهرست نمی‌آید و جا هم نمی‌ماند."""
    specs = modules_for(Plane.DATA, Role.WORKER)
    cmd = DESK.command()
    await TenantProvisioningService(InstalledModules.of(specs, resolve_ref)).handle(cmd)
    with db.admin() as conn:
        found = conn.execute(
            "SELECT code, is_system, timezone FROM core.job_schedule WHERE tenant_id = %s ORDER BY code",
            (cmd.tenant_id,),
        ).fetchall()
    core = [row for row in found if str(row[0]).startswith("core.")]
    assert core == [
        ("core.approval.expire", True, "Asia/Tehran"),
        ("core.attachment.cleanup", True, "Asia/Tehran"),
        ("core.audit.verify", True, "Asia/Tehran"),
        ("core.audit.verify_weekly", True, "Asia/Tehran"),
        ("core.notification.cleanup", True, "Asia/Tehran"),
        ("core.retention.purge", True, "Asia/Tehran"),
    ]
    assert {str(code).split(".")[0] for code, _, _ in found} <= {s.name for s in specs}
    assert progress(db, cmd)["status"] == "completed"
