"""رفتار شکست و SKIP در tools/ci/run-local.sh: وابستگی گم‌شده در --ci شکست است و build ناموفق پنهان نمی‌ماند.

ابزارها با stub جایگزین می‌شوند (نه PostgreSQL، نه شبکه)؛ ابزار «پنهان» در PATH هیچ اجرایی نیست.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tomllib
from collections.abc import Mapping
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[3]
OK = "exit 0"
TEST_PY = {"psql": OK, "uv": OK, "pgbouncer": OK, "valkey-server": OK}


def sandbox_path(folder: Path, stubs: Mapping[str, str], hidden: frozenset[str]) -> str:
    """stubها جلوتر از PATH خود ماشین؛ فقط پوشه‌ای که ابزار پنهان را دارد با پیوند به بقیهٔ ابزارهایش جایگزین می‌شود."""
    stub_dir = folder / "stubs"
    stub_dir.mkdir(parents=True)
    for name, body in stubs.items():
        stub = stub_dir / name
        stub.write_text(f'#!/bin/bash\necho "{name} $*" >> "$STUB_LOG"\n{body}\n', encoding="utf-8")
        stub.chmod(0o755)
    path = [str(stub_dir)]
    for index, entry in enumerate(os.environ["PATH"].split(os.pathsep)):
        directory = Path(entry)
        if not any((directory / name).exists() for name in hidden):
            path.append(entry)
            continue
        replacement = folder / f"path{index}"
        replacement.mkdir()
        for tool in directory.iterdir():
            if tool.name not in hidden:
                (replacement / tool.name).symlink_to(tool)
        path.append(str(replacement))
    return os.pathsep.join(path)


def run_local(
    tmp_path: Path,
    *args: str,
    stubs: Mapping[str, str],
    hidden: frozenset[str] = frozenset(),
    repo: Path = REPO,
    settings: Mapping[str, str] | None = None,
) -> tuple[int, str, list[str]]:
    tmp_path.mkdir(exist_ok=True)
    calls = tmp_path / "calls.log"
    calls.touch()
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith(("HK_", "PG", "GITHUB_"))},
        "PATH": sandbox_path(tmp_path / "bin", {"id": "echo 1000", **stubs}, hidden),
        "STUB_LOG": str(calls),
        "HK_CI_OUT": str(tmp_path / "out"),
        "HK_CI_TOOLS_DIR": str(tmp_path / "no-tools"),
        "PGPORT": "5999",
        **(settings or {}),
    }
    proc = subprocess.run(
        [str(repo / "tools/ci/run-local.sh"), "--sql-in-place", "--db-prefix", "selftest_", *args],
        env=env, capture_output=True, text=True, check=False, timeout=60,
    )  # fmt: skip
    return proc.returncode, proc.stdout + proc.stderr, calls.read_text(encoding="utf-8").splitlines()


# ---------------------------------------------------------------- وابستگی گم‌شده
def test_ci_fails_when_pgbouncer_is_missing(tmp_path: Path) -> None:
    code, out, calls = run_local(
        tmp_path, "--ci", "test-py", stubs={"psql": OK, "uv": OK}, hidden=frozenset({"pgbouncer"})
    )
    assert code == 1, out
    assert "MISSING: pgbouncer" in out
    assert "PASS=0 FAIL=1 SKIP=0" in out
    assert not [c for c in calls if c.startswith("uv ")]


def test_local_run_without_pgbouncer_is_skip_after_the_other_tests(tmp_path: Path) -> None:
    stubs = {"psql": OK, "uv": OK, "valkey-server": OK}
    code, out, calls = run_local(tmp_path, "test-py", stubs=stubs, hidden=frozenset({"pgbouncer"}))
    assert code == 0, out
    assert "PASS=0 FAIL=0 SKIP=1" in out
    assert "MISSING: pgbouncer" in out
    assert len([c for c in calls if "pytest" in c]) == 3


def test_ci_passes_test_py_when_everything_is_there(tmp_path: Path) -> None:
    code, out, calls = run_local(tmp_path, "--ci", "test-py", stubs=TEST_PY)
    assert code == 0, out
    assert "PASS=1 FAIL=0 SKIP=0" in out
    assert len([c for c in calls if "pytest" in c]) == 3


def test_every_database_test_runs_in_exactly_one_part(tmp_path: Path) -> None:
    def selections(folder: str, **settings: str) -> list[str]:
        code, out, calls = run_local(tmp_path / folder, "--ci", "test-py", stubs=TEST_PY, settings=settings)
        assert code == 0, out
        return [" ".join(c.split(" -m ")[1:]) for c in calls if "pytest" in c and "not db" not in c]

    assert selections("default") == ["db and not serial -n 3 --dist worksteal", "db and serial"]
    assert selections("one", HK_CI_PYTEST_DB_WORKERS="0") == ["db"]


@pytest.mark.parametrize("part", ["db and not serial", "db and serial"])
def test_a_failure_in_either_part_fails_the_job_after_both_ran(tmp_path: Path, part: str) -> None:
    stubs = {**TEST_PY, "uv": f'case "$*" in *"-m {part}"*) exit 1 ;; esac'}
    code, out, calls = run_local(tmp_path, "--ci", "test-py", stubs=stubs)
    assert code == 1, out
    assert len([c for c in calls if "pytest" in c]) == 3


def test_the_real_valkey_tests_are_never_skipped_silently(tmp_path: Path) -> None:
    stubs = {"psql": OK, "uv": OK, "pgbouncer": OK}
    hidden = frozenset({"valkey-server", "redis-server"})
    code, out, calls = run_local(tmp_path / "ci", "--ci", "test-py", stubs=stubs, hidden=hidden)
    assert code == 1, out
    assert "MISSING: valkey-server" in out
    assert not [c for c in calls if c.startswith("uv ")]
    code, out, calls = run_local(tmp_path / "local", "test-py", stubs=stubs, hidden=hidden)
    assert code == 0, out
    assert "PASS=0 FAIL=0 SKIP=1" in out
    assert "MISSING: valkey-server" in out
    assert len([c for c in calls if "pytest" in c]) == 3


def test_failing_pytest_is_a_failure_even_without_pgbouncer(tmp_path: Path) -> None:
    stubs = {"psql": OK, "uv": 'case "$*" in *"not db"*) exit 1 ;; esac'}
    code, out, _ = run_local(tmp_path, "test-py", stubs=stubs, hidden=frozenset({"pgbouncer"}))
    assert code == 1, out


def test_pgbouncer_probe_logs_in_as_hk_app_with_its_own_password(tmp_path: Path) -> None:
    psql = 'case "$*" in *"-h 127.0.0.1"*"-U hk_app"*) [[ "$PGPASSWORD" == hk_app ]] || exit 2 ;; esac'
    code, out, _ = run_local(tmp_path, "--ci", "test-py", stubs={**TEST_PY, "psql": psql, "sleep": OK})
    assert code == 0, out


@pytest.mark.parametrize(("roles", "prepared"), [("0", True), ("1", False)])
def test_a_new_local_cluster_gets_its_roles_before_pgbouncer_logs_in(
    tmp_path: Path, roles: str, prepared: bool
) -> None:
    """service container در GitHub روی localhost و بی نقش است؛ خوشهٔ توسعهٔ آماده دست نمی‌خورد."""
    psql = f'case "$*" in *pg_roles*) echo {roles} ;; esac'
    code, out, calls = run_local(tmp_path, "--ci", "test-py", stubs={**TEST_PY, "psql": psql})
    assert code == 0, out
    logins = [i for i, c in enumerate(calls) if c.startswith("psql") and "dev_roles.sql" in c]
    assert bool(logins) is prepared
    probe = next(i for i, c in enumerate(calls) if c.startswith("psql") and "-h 127.0.0.1" in c)
    assert all(i < probe for i in logins)


def test_kernel_coverage_below_the_floor_fails_test_py(tmp_path: Path) -> None:
    stubs = {**TEST_PY, "uv": 'case "$*" in *"coverage report"*) exit 2 ;; esac'}
    code, out, calls = run_local(tmp_path, "--ci", "test-py", stubs=stubs)
    assert code == 1, out
    steps = [c.split("coverage ")[1].split()[0] for c in calls if "coverage " in c]
    assert steps == ["erase", "run", "combine", "report"]


def test_kernel_coverage_floor_is_the_one_in_the_design() -> None:
    """۰۱ §۵-۱۶: پوشش kernel ≥ ۸۵٪؛ دامنه نباید کوچک و بخش‌ها نباید کنار گذاشته شوند."""
    config = tomllib.loads((REPO / "backend/pyproject.toml").read_text(encoding="utf-8"))["tool"]["coverage"]
    assert config["report"]["fail_under"] >= 85
    assert config["run"]["source_pkgs"] == ["hesabketab.kernel"]
    assert config["run"]["branch"] is True
    assert not {"omit", "include"} & (config["run"].keys() | config["report"].keys())
    assert "exclude_lines" not in config["report"]


def test_pgbouncer_that_never_answers_is_a_failure(tmp_path: Path) -> None:
    stubs = {
        "psql": 'case "$*" in *"-h 127.0.0.1"*) exit 2 ;; esac',
        "uv": OK,
        "pgbouncer": OK,
        "sleep": OK,
    }
    code, out, _ = run_local(tmp_path, "test-py", stubs=stubs)
    assert code == 1, out
    assert "pgbouncer does not answer" in out


# نخستین اجرا درگاهی را می‌خواهد که در دست دیگری است؛ مثل PgBouncer واقعی با -d کد صفر می‌دهد و فقط لاگ می‌نویسد
PORT_IN_USE_ONCE = """
[[ "$1" == --version ]] && exit 0
if [[ $(grep -c "^pgbouncer -d" "$STUB_LOG") -eq 1 ]]; then
  echo "WARNING cannot listen on 127.0.0.1: bind(): Address already in use" >> "$(dirname "${@: -1}")/pgbouncer.log"
fi"""


def probe_ports(calls: list[str]) -> list[str]:
    return [c.split("-p ")[1].split()[0] for c in calls if c.startswith("psql") and "-h 127.0.0.1" in c]


def test_two_runs_on_one_machine_do_not_share_the_pgbouncer_port(tmp_path: Path) -> None:
    """درگاه گرفته‌شده پاسخ می‌دهد (PgBouncer اجرای دیگر)، ولی از آن ما نیست؛ پس اجرا درگاه دیگری برمی‌دارد."""
    code, out, calls = run_local(tmp_path, "--ci", "test-py", stubs={**TEST_PY, "pgbouncer": PORT_IN_USE_ONCE})
    assert code == 0, out
    assert len([c for c in calls if c.startswith("pgbouncer -d")]) == 2
    (port,) = probe_ports(calls)  # درگاه اول هرگز پرسیده نشد
    assert 20000 <= int(port) < 30000


def test_a_fixed_pgbouncer_port_in_use_is_a_failure(tmp_path: Path) -> None:
    stubs, fixed = {**TEST_PY, "pgbouncer": PORT_IN_USE_ONCE}, {"HK_CI_PGBOUNCER_PORT": "6439"}
    code, out, calls = run_local(tmp_path, "--ci", "test-py", stubs=stubs, settings=fixed)
    assert code == 1, out
    assert "pgbouncer does not answer on 127.0.0.1:6439" in out
    assert not [c for c in calls if "pytest" in c]


def test_ci_fails_when_postgresql_is_missing_for_unit_fe(tmp_path: Path) -> None:
    code, out, calls = run_local(tmp_path, "--ci", "unit-fe", stubs={"psql": "exit 2", "pnpm": OK})
    assert code == 1, out
    assert "MISSING: PostgreSQL at localhost:5999" in out
    assert not [c for c in calls if c.startswith("pnpm ")]


def test_local_unit_fe_without_postgresql_is_skip(tmp_path: Path) -> None:
    code, out, calls = run_local(tmp_path, "unit-fe", stubs={"psql": "exit 2", "pnpm": OK})
    assert code == 0, out
    assert "PASS=0 FAIL=0 SKIP=1" in out
    assert [c for c in calls if c.startswith("pnpm ")]


# ---------------------------------------------------------------- lintهای backend
def test_arch_py_runs_every_lint_and_fails_on_a_stale_generated_file(tmp_path: Path) -> None:
    code, out, calls = run_local(tmp_path / "ok", "--ci", "arch-py", stubs={"uv": OK})
    assert code == 0, out
    steps = [c.split("--frozen ")[1] for c in calls]
    assert steps == [
        "lint-imports",
        "hk lint arch",
        "hk lint modules",
        "hk lint errors",
        "hk lint gucs",
        "hk lint routes",
        "hk lint events",
        "hk codegen all --check",
        "hk lint invariants",
    ]
    for step in steps[:-1]:
        stale = {"uv": f'case "$*" in *"{step}"*) exit 1 ;; esac'}
        code, out, _ = run_local(tmp_path / step.replace(" ", "_"), "--ci", "arch-py", stubs=stale)
        assert code == 1, out


# ---------------------------------------------------------------- قرارداد API
def test_openapi_checks_the_committed_file_the_gate_and_the_last_release(tmp_path: Path) -> None:
    code, out, calls = run_local(tmp_path / "ok", "--ci", "openapi", stubs={"uv": OK, "oasdiff": OK})
    assert code == 0, out
    steps = [c.split("--frozen ")[1] for c in calls]
    assert [s.split()[-1] for s in steps] == ["--check", "tests/contract/test_openapi_breaking.py", "breaking"]
    for index, step in enumerate(("openapi export", "test_openapi_breaking.py", "openapi breaking")):
        stubs = {"uv": f'case "$*" in *"{step}"*) exit 1 ;; esac', "oasdiff": OK}
        code, out, _ = run_local(tmp_path / str(index), "--ci", "openapi", stubs=stubs)
        assert code == 1, out


def test_ci_fails_when_oasdiff_is_missing(tmp_path: Path) -> None:
    hidden = frozenset({"oasdiff"})
    code, out, _ = run_local(tmp_path / "ci", "--ci", "openapi", stubs={"uv": OK}, hidden=hidden)
    assert code == 1, out
    assert "MISSING: oasdiff" in out
    code, out, _ = run_local(tmp_path / "local", "openapi", stubs={"uv": OK}, hidden=hidden)
    assert code == 0, out
    assert "PASS=0 FAIL=0 SKIP=1" in out


def test_schemathesis_runs_once_and_in_its_own_job(tmp_path: Path) -> None:
    code, out, calls = run_local(tmp_path, "--ci", "test-py", "api-contract", stubs=TEST_PY)
    assert code == 0, out
    assert "PASS=2 FAIL=0 SKIP=0" in out
    runs = [c for c in calls if "-m db" in c or c.endswith("test_schemathesis.py")]
    assert ["--ignore=tests/contract/test_schemathesis.py" in c for c in runs] == [True, True, False]
    assert runs[2].endswith("no:cacheprovider -n 3 --dist worksteal tests/contract/test_schemathesis.py")
    one = {"HK_CI_PYTEST_DB_WORKERS": "0"}
    code, out, calls = run_local(tmp_path / "one", "--ci", "api-contract", stubs=TEST_PY, settings=one)
    assert code == 0, out
    assert [c for c in calls if c.endswith("no:cacheprovider tests/contract/test_schemathesis.py")]


def test_api_contract_fails_without_postgresql_or_when_a_check_fails(tmp_path: Path) -> None:
    code, out, _ = run_local(tmp_path / "pg", "api-contract", stubs={"psql": "exit 2", "uv": OK})
    assert code == 1, out
    code, out, _ = run_local(tmp_path / "red", "api-contract", stubs={"psql": OK, "uv": "exit 1"})
    assert code == 1, out


# hk ساختگی مثل فرمان واقعی SQL را در پوشهٔ --sql-dir می‌نویسد
WRITES_SQL = 'case "$*" in *"migrations lint"*) echo "SELECT 1;" > "${@: -1}/data_x.sql" ;; esac'


def test_migrations_lint_fails_when_squawk_finds_a_problem(tmp_path: Path) -> None:
    code, out, calls = run_local(tmp_path, "--ci", "migrations-lint", stubs={"uv": WRITES_SQL, "squawk": "exit 1"})
    assert code == 1, out
    assert [c for c in calls if c.startswith("squawk ") and c.endswith("data_x.sql")]


def test_migrations_lint_without_a_new_revision_needs_no_squawk_run(tmp_path: Path) -> None:
    code, out, calls = run_local(tmp_path, "--ci", "migrations-lint", stubs={"uv": OK, "squawk": "exit 1"})
    assert code == 0, out
    assert not [c for c in calls if c.startswith("squawk ")]


def test_migrations_lint_fails_on_a_phase_violation_before_squawk(tmp_path: Path) -> None:
    code, out, calls = run_local(tmp_path, "--ci", "migrations-lint", stubs={"uv": "exit 1", "squawk": OK})
    assert code == 1, out
    assert not [c for c in calls if c.startswith("squawk ")]


def test_ci_fails_when_squawk_is_missing(tmp_path: Path) -> None:
    code, out, _ = run_local(tmp_path, "--ci", "migrations-lint", stubs={"uv": OK}, hidden=frozenset({"squawk"}))
    assert code == 1, out
    assert "MISSING: squawk" in out


# ---------------------------------------------------------------- گزارش شکست
def test_a_failed_test_is_named_even_when_more_output_follows(tmp_path: Path) -> None:
    """دور serial پس از دور موازی می‌آید و دم لاگ را پر می‌کند؛ نام آزمون شکست‌خورده باز هم در خروجی CI هست."""
    uv = """
[[ "$*" == *pytest* ]] || exit 0
echo "FAILED tests/integration/test_x.py::test_slow - AssertionError"
for i in $(seq 40); do echo "tests/later/test_$i.py ."; done
exit 1"""
    code, out, _ = run_local(tmp_path, "--ci", "test-py", stubs={**TEST_PY, "uv": uv})
    assert code == 1, out
    assert "    ! FAILED tests/integration/test_x.py::test_slow - AssertionError" in out


# ---------------------------------------------------------------- build ناموفق (set -e درون شرط خاموش است)
@pytest.fixture
def bare_repo(tmp_path: Path) -> Path:
    """درختی بی dist: jobهای مرورگر باید اول build کنند."""
    repo = tmp_path / "repo"
    (repo / "tools/ci").mkdir(parents=True)
    shutil.copy2(REPO / "tools/ci/run-local.sh", repo / "tools/ci/run-local.sh")
    return repo


BROWSER = {"psql": OK, "uv": OK, "pnpm": OK}


@pytest.mark.parametrize("job", ["e2e", "lighthouse", "build-fe"])
def test_failing_build_is_not_hidden(tmp_path: Path, bare_repo: Path, job: str) -> None:
    pnpm = 'case "$*" in *build*) exit 1 ;; esac'
    code, out, calls = run_local(tmp_path, job, stubs={**BROWSER, "pnpm": pnpm}, repo=bare_repo)
    assert code == 1, out
    assert [c.split()[-1] for c in calls if c.startswith("pnpm ")] == ["build"]


@pytest.mark.parametrize("job", ["e2e", "lighthouse"])
def test_a_browser_job_builds_first_when_dist_is_missing(tmp_path: Path, bare_repo: Path, job: str) -> None:
    code, out, calls = run_local(tmp_path, job, stubs=BROWSER, repo=bare_repo)
    assert code == 0, out
    assert [c.split()[-1] for c in calls if c.startswith("pnpm ")] == ["build", "size", job]


@pytest.mark.parametrize("job", ["e2e", "lighthouse"])
@pytest.mark.parametrize("broken", ["psql", "uv"])
def test_a_browser_job_needs_a_database_and_the_backend(tmp_path: Path, bare_repo: Path, job: str, broken: str) -> None:
    """بی نصب زنده چیزی برای سنجیدن نیست: هم محلی و هم در CI شکست است، نه SKIP."""
    code, out, calls = run_local(tmp_path, job, stubs={**BROWSER, broken: "exit 1"}, repo=bare_repo)
    assert code == 1, out
    assert not [c for c in calls if c.startswith("pnpm ")]


@pytest.mark.parametrize(("job", "own"), [("e2e", "x_e2e_"), ("lighthouse", "x_lh_")])
def test_a_browser_job_keeps_to_its_own_databases(tmp_path: Path, bare_repo: Path, job: str, own: str) -> None:
    pnpm = 'echo "prefix=$HK_E2E_DB_PREFIX" >> "$STUB_LOG"'
    code, out, calls = run_local(tmp_path, "--db-prefix", "x_", job, stubs={**BROWSER, "pnpm": pnpm}, repo=bare_repo)
    assert code == 0, out
    assert f"prefix={own}" in calls
    dropped = [c for c in calls if "DROP DATABASE" in c]
    assert dropped
    assert all(own.replace("_", "\\_") + "%" in c for c in dropped)


# ---------------------------------------------------------------- هیچ job از CI جا نمی‌ماند
@pytest.mark.parametrize("workflow", [".github/workflows/ci.yml", ".forgejo/workflows/ci.yml"])
def test_every_job_runs_once_in_each_ci_workflow(workflow: str) -> None:
    """jobی که تازه می‌آید یا گروهی که عوض می‌شود، نباید بی‌صدا از یکی از دو CI بیفتد یا دو بار اجرا شود."""
    listed = subprocess.run(
        [str(REPO / "tools/ci/run-local.sh"), "--list"], capture_output=True, text=True, check=True
    ).stdout.splitlines()
    groups = {name.strip(): jobs.split() for name, jobs in (row.split(" = ") for row in listed if " = " in row)}
    jobs = {row.split()[0] for row in listed if " = " not in row}
    assert {j for members in groups.values() for j in members} <= jobs
    steps = [
        step["run"]
        for job in yaml.safe_load((REPO / workflow).read_text(encoding="utf-8"))["jobs"].values()
        for step in job["steps"]
        if "run-local.sh" in step.get("run", "")
    ]
    asked = [name for step in steps for name in step.split("--ci", 1)[1].split()]
    assert sorted(j for name in asked for j in groups.get(name, [name])) == sorted(jobs)
