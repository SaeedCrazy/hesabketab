"""R-07 spike: psycopg 3 + PgBouncer (transaction mode) + prepared statements + SQLAlchemy async.

Evidence for docs/adr/0001-psycopg-pgbouncer.md. Reproduce (dev cluster only; see docs/runbooks/dev-setup.md):

    cd backend && uv run python ../tools/spikes/r07_pgbouncer.py <database> \
        --admin-dsn postgresql://postgres:postgres@localhost:5433/postgres \
        --app-dsn postgresql://hk_app:hk_app@localhost:5433/postgres \
        --pgbouncer-dsn postgresql://hk_app:hk_app@127.0.0.1:6432/postgres \
        --pgbouncer-admin-dsn postgresql://postgres:postgres@127.0.0.1:6432/pgbouncer

<database> must already be migrated (`hk migrate`); the script creates and fills schema r07 in it. PgBouncer must run in
transaction mode with a `*` database entry and the given user in `admin_users`; a small default_pool_size (2) makes
backend sharing between clients certain. Output: JSON on stdout.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import statistics
import time
import uuid

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from sqlalchemy import text

from hesabketab.kernel.db.engine import async_engine

_parser = argparse.ArgumentParser(description="R-07 PgBouncer spike")
_parser.add_argument("database")
_parser.add_argument("--admin-dsn", required=True, help="superuser DSN, direct")
_parser.add_argument("--app-dsn", required=True, help="hk_app DSN, direct")
_parser.add_argument("--pgbouncer-dsn", required=True, help="hk_app DSN through PgBouncer")
_parser.add_argument("--pgbouncer-admin-dsn", required=True, help="PgBouncer admin console DSN (database pgbouncer)")
_args = _parser.parse_args()
DB = _args.database
ADMIN = make_conninfo(_args.admin_dsn, dbname=DB)
DIRECT_APP = make_conninfo(_args.app_dsn, dbname=DB)
PGB_APP = make_conninfo(_args.pgbouncer_dsn, dbname=DB)
PGB_ADMIN = _args.pgbouncer_admin_dsn
out: dict[str, object] = {}


def pgb_show(what: str) -> list[dict[str, object]]:
    with psycopg.connect(PGB_ADMIN, autocommit=True) as c:
        cur = c.execute(f"SHOW {what}")
        cols = [d.name for d in cur.description or []]
        return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]


def setup() -> None:
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("DROP SCHEMA IF EXISTS r07 CASCADE")
        c.execute("CREATE SCHEMA r07")
        c.execute(
            "CREATE TABLE r07.line (company_id uuid NOT NULL, id bigint GENERATED ALWAYS AS IDENTITY, amount numeric NOT NULL)"
        )
        big = uuid.UUID(int=1)
        c.execute(
            "INSERT INTO r07.line (company_id, amount) SELECT %s, (g %% 1000) FROM generate_series(1, 400000) g", (big,)
        )
        c.execute(
            "INSERT INTO r07.line (company_id, amount) SELECT ('00000000-0000-0000-0000-' || lpad(to_hex(1000 + (g % 4000)), 12, '0'))::uuid, 1 FROM generate_series(1, 40000) g"
        )
        c.execute("CREATE INDEX ON r07.line (company_id)")
        c.execute("ANALYZE r07.line")
        c.execute("GRANT USAGE ON SCHEMA r07 TO hk_app")
        c.execute("GRANT SELECT ON r07.line TO hk_app")


def small_company(i: int) -> uuid.UUID:
    return uuid.UUID(f"00000000-0000-0000-0000-{1000 + (i % 4000):012x}")


# ---------- 1. prepared statements through PgBouncer ----------
def run_prepared(dsn: str, threshold: int | None, clients: int = 8, per_client: int = 300) -> dict[str, object]:
    conns = [psycopg.connect(dsn, prepare_threshold=threshold) for _ in range(clients)]
    lat: list[float] = []
    errors: list[str] = []
    try:
        for k in range(per_client):
            for i, c in enumerate(conns):
                t0 = time.perf_counter()
                try:
                    with c.transaction():
                        c.execute("SELECT set_config('app.tenant_id', %s, true)", (str(uuid.uuid4()),))
                        c.execute(
                            "SELECT count(*), sum(amount) FROM r07.line WHERE company_id = %s",
                            (small_company(k * clients + i),),
                        ).fetchone()
                except psycopg.Error as e:  # noqa: PERF203
                    errors.append(type(e).__name__ + ": " + str(e).splitlines()[0])
                lat.append(time.perf_counter() - t0)
    finally:
        for c in conns:
            c.close()
    lat.sort()
    return {
        "threshold": threshold,
        "tx": len(lat),
        "errors": len(errors),
        "first_errors": sorted(set(errors))[:3],
        "p50_ms": round(statistics.median(lat) * 1000, 3),
        "p95_ms": round(lat[int(len(lat) * 0.95)] * 1000, 3),
        "total_s": round(sum(lat), 3),
    }


# ---------- 2. GUC / session state leak ----------
def leak_probe() -> dict[str, object]:
    conns = [psycopg.connect(PGB_APP, autocommit=False) for _ in range(6)]
    leaks: list[str] = []
    pids: set[int] = set()
    rng = random.Random(7)
    for step in range(600):
        c = conns[rng.randrange(len(conns))]
        tenant = str(uuid.uuid4()) if rng.random() < 0.6 else None
        with c.transaction():
            if tenant:
                c.execute(
                    "SELECT set_config('app.tenant_id', %s, true), set_config('hk.tenant_write_scope', 'route:probe', true),"
                    " set_config('statement_timeout', '1234ms', true), set_config('app.actor_via', 'assistant', true)",
                    (tenant,),
                )
            row = c.execute(
                "SELECT pg_backend_pid(), core.current_tenant_id()::text, current_setting('hk.tenant_write_scope', true),"
                " current_setting('statement_timeout'), current_setting('app.actor_via', true)"
            ).fetchone()
            assert row is not None
            pid, cur_tenant, scope, timeout, actor = row
            pids.add(pid)
            if tenant is None and (cur_tenant is not None or scope or timeout == "1234ms" or actor):
                leaks.append(f"step {step}: {row}")
            if tenant is not None and cur_tenant != tenant:
                leaks.append(f"step {step}: wrong tenant {row}")
    # negative control: session-level SET (forbidden by D-05) does leak across clients in transaction mode
    with conns[0].transaction():
        conns[0].execute("SET hk.session_probe = 'leaked'")
    seen = set()
    for c in conns[1:]:
        with c.transaction():
            v = c.execute("SELECT current_setting('hk.session_probe', true)").fetchone()
            seen.add(v[0] if v else None)
    for c in conns:
        with c.transaction():
            c.execute("RESET hk.session_probe")
        c.close()
    return {
        "steps": 600,
        "server_backends_seen": len(pids),
        "leaks": leaks[:5],
        "leak_count": len(leaks),
        "negative_control_session_SET_seen_by_other_clients": "leaked" in seen,
    }


# ---------- 3. plan cache quality ----------
def plan_quality() -> dict[str, object]:
    res: dict[str, object] = {}
    big = uuid.UUID(int=1)
    for mode in ("auto", "force_custom_plan", "force_generic_plan"):
        with psycopg.connect(DIRECT_APP, autocommit=True) as c:
            c.execute(f"SET plan_cache_mode = {mode}")
            c.execute("PREPARE q(uuid) AS SELECT count(*), sum(amount) FROM r07.line WHERE company_id = $1")
            for i in range(6):
                c.execute(sql.SQL("EXECUTE q({}::uuid)").format(sql.Literal(str(small_company(i)))))
            plan = "\n".join(
                r[0]
                for r in c.execute(
                    sql.SQL("EXPLAIN (ANALYZE, TIMING OFF, SUMMARY ON) EXECUTE q({}::uuid)").format(
                        sql.Literal(str(big))
                    )
                ).fetchall()
            )
            stats = c.execute(
                "SELECT generic_plans, custom_plans FROM pg_prepared_statements WHERE name = 'q'"
            ).fetchone()
            res[mode] = {
                "generic_plans": stats[0] if stats else None,
                "custom_plans": stats[1] if stats else None,
                "big_tenant_plan_first_line": plan.splitlines()[0].strip()[:140],
                "scan_line": next((ln.strip()[:160] for ln in plan.splitlines() if "Scan" in ln), ""),
                "execution": next(
                    (ln.strip() for ln in plan.splitlines() if ln.strip().startswith("Execution Time")), ""
                ),
            }
    # role default for hk_app (00_foundation ALTER ROLE … SET) as seen through PgBouncer
    with psycopg.connect(PGB_APP) as c:
        res["hk_app_plan_cache_mode_via_pgbouncer"] = c.execute("SHOW plan_cache_mode").fetchone()[0]  # type: ignore[index]
    # protocol-level prepared statements through PgBouncer keep custom plans (force_custom_plan)
    with psycopg.connect(PGB_APP, prepare_threshold=0) as c:
        for i in range(10):
            with c.transaction():
                c.execute(
                    "SELECT count(*), sum(amount) FROM r07.line WHERE company_id = %s", (small_company(i),)
                ).fetchone()
        rows = c.execute(
            "SELECT name, generic_plans, custom_plans FROM pg_prepared_statements WHERE statement LIKE '%%r07.line%%'"
        ).fetchall()
        res["server_side_prepared_via_pgbouncer"] = [list(r) for r in rows]
    return res


# ---------- 4. SQLAlchemy async engine through PgBouncer under concurrency ----------
async def sqla_concurrency(threshold: int | None) -> dict[str, object]:
    engine = async_engine(PGB_APP, prepare_threshold=threshold, pool_size=10, application_name="hk-r07")
    leaks: list[str] = []
    errors: list[str] = []
    lat: list[float] = []

    async def uow(i: int) -> None:
        tenant = str(uuid.uuid4())
        t0 = time.perf_counter()
        try:
            async with engine.connect() as conn:
                async with conn.begin():
                    await conn.execute(
                        text(
                            "SELECT set_config('app.tenant_id', :t, true), set_config('statement_timeout', '4321ms', true)"
                        ),
                        {"t": tenant},
                    )
                    for k in range(5):
                        await conn.execute(
                            text("SELECT count(*) FROM r07.line WHERE company_id = :c"), {"c": small_company(i + k)}
                        )
                        await asyncio.sleep(random.random() / 500)
                        got = (await conn.execute(text("SELECT core.current_tenant_id()::text"))).scalar_one()
                        if got != tenant:
                            leaks.append(f"uow {i}: saw {got}")
                async with conn.begin():
                    row = (
                        await conn.execute(
                            text("SELECT core.current_tenant_id()::text, current_setting('statement_timeout')")
                        )
                    ).one()
                    if row[0] is not None or row[1] == "4321ms":
                        leaks.append(f"uow {i} after commit: {tuple(row)}")
        except Exception as e:  # noqa: BLE001
            errors.append(type(e).__name__ + ": " + str(e).splitlines()[0])
        lat.append(time.perf_counter() - t0)

    await asyncio.gather(*(uow(i) for i in range(300)))
    await engine.dispose()
    lat.sort()
    return {
        "threshold": threshold,
        "uows": 300,
        "leaks": len(leaks),
        "first_leaks": leaks[:3],
        "errors": len(errors),
        "first_errors": sorted(set(errors))[:3],
        "p50_ms": round(statistics.median(lat) * 1000, 2),
        "p95_ms": round(lat[int(len(lat) * 0.95)] * 1000, 2),
    }


def main() -> None:
    setup()
    before = {r["database"]: r for r in pgb_show("STATS") if r["database"] == DB}
    out["prepared_direct"] = [run_prepared(DIRECT_APP, t) for t in (None, 5, 0)]
    out["prepared_pgbouncer"] = [run_prepared(PGB_APP, t) for t in (None, 5, 0)]
    after = {r["database"]: r for r in pgb_show("STATS") if r["database"] == DB}
    keys = (
        "total_client_parse_count",
        "total_server_parse_count",
        "total_bind_count",
        "total_server_assignment_count",
        "total_xact_count",
    )
    out["pgbouncer_stats_delta"] = {
        k: int(after[DB][k]) - int(before.get(DB, {k: 0})[k]) for k in keys if DB in after and k in after[DB]
    }
    out["pgbouncer_servers"] = [
        {k: s.get(k) for k in ("database", "user", "state", "prepared_statements")}
        for s in pgb_show("SERVERS")
        if s.get("database") == DB
    ]
    out["leak_probe"] = leak_probe()
    out["plan_quality"] = plan_quality()
    out["sqlalchemy_async"] = [asyncio.run(sqla_concurrency(t)) for t in (5, None)]
    print(json.dumps(out, indent=2, default=str))


if __name__ == "__main__":
    main()
