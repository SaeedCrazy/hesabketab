"""پیکربندی .gitleaks.toml: استثناهای مستند راز واقعی را پنهان نمی‌کنند (job «secrets»؛ ADR 0008 §۷).

به باینری gitleaks نسخهٔ قفل‌شده نیاز دارد (PATH یا HK_CI_TOOLS_DIR/bin)؛ بی آن skip می‌شود، مگر HK_CI_REQUIRE_TOOLS=1
(job «ci-self» در CI) که نبودنش شکست است.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
CONFIG = REPO / ".gitleaks.toml"


def gitleaks() -> str:
    tools_dir = os.environ.get("HK_CI_TOOLS_DIR", str(Path.home() / ".cache/hk-ci-tools"))
    found = shutil.which("gitleaks") or shutil.which("gitleaks", path=f"{tools_dir}/bin")
    if found:
        return found
    if os.environ.get("HK_CI_REQUIRE_TOOLS") == "1":
        pytest.fail("gitleaks is required (tools/ci/install-tools.sh gitleaks)")
    pytest.skip("gitleaks not installed")


def scan(root: Path) -> set[tuple[str, str]]:
    report = root.parent / "report.json"
    # مثل job «secrets»: اسکن از ریشه با «.» تا مسیرها نسبی باشند (استثناهای مسیری روی مسیر نسبی‌اند)
    proc = subprocess.run(
        [gitleaks(), "dir", "--config", str(CONFIG), "--no-banner", "--report-format", "json",
         "--report-path", str(report), "--exit-code", "0", "--ignore-gitleaks-allow", "."],
        cwd=root, capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert proc.returncode == 0, proc.stderr
    findings = json.loads(report.read_text(encoding="utf-8"))
    return {(f["RuleID"], Path(f["File"]).as_posix().removeprefix("./")) for f in findings}


def plant(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


# مقدارهای ساختگی در زمان اجرا ساخته می‌شوند تا خود این فایل در اسکن مخزن یافته نباشد
USER, PASS = "hk_app", "S3cr" + "etProd" + "Pw_91"
PG = "postgres" + "ql://"


def test_real_secrets_are_found(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    plant(root, "backend/src/conf.py", f'DSN = "{PG}{USER}:{PASS}@prod-db.internal/hk"\n')
    plant(root, "backend/tests/unit/x.py", f'DSN = "{PG}{USER}:{PASS}@10.0.0.5/hk"\n')
    # کلید بی دنبالهٔ الفبا (stopword پیش‌فرض gitleaks «abcdefghijklmnopqrstuvwxyz» آن را نادیده می‌گرفت)
    plant(root, "deploy/env.sh", "export HK_KEY=hk_" + "live_" + "Q7ZRLM2VX6KP4WT5YS3NBCDFGHJK\n")
    found = scan(root)
    assert ("postgres-dsn-with-password", "backend/src/conf.py") in found
    # استثنای آزمون فقط برای میزبان ساختگی «db» است، نه هر DSN در پوشهٔ آزمون
    assert ("postgres-dsn-with-password", "backend/tests/unit/x.py") in found
    assert ("hesabketab-api-key", "deploy/env.sh") in found


def test_docs_and_sql_test_folders_are_scanned(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    key = "hk_" + "live_" + "Q7ZRLM2VX6KP4WT5YS3NBCDFGHJK"
    plant(root, "docs/research/99-notes.md", f"{PG}{USER}:{PASS}@prod-db.internal/hk\n")
    plant(root, "docs/design/sql/tests/vectors.json", f'{{"token": "{key}"}}\n')
    found = scan(root)
    assert ("postgres-dsn-with-password", "docs/research/99-notes.md") in found
    assert ("hesabketab-api-key", "docs/design/sql/tests/vectors.json") in found


@pytest.mark.parametrize("host", ["prod-db.internal:5432", "10.0.0.5", "localhost.evil.example", "postgres.prod:5432"])
def test_superuser_dev_password_is_only_for_local_hosts(tmp_path: Path, host: str) -> None:
    root = tmp_path / "repo"
    plant(root, "docs/runbooks/x.md", f"{PG}postgres:postgres@{host}/hk\n")
    assert scan(root) == {("postgres-dsn-with-password", "docs/runbooks/x.md")}


def test_allowed_dsn_does_not_hide_another_on_the_same_line(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    line = f"{PG}postgres:postgres@localhost:5433/hk {PG}{USER}:{PASS}@db/hk\n"
    plant(root, "deploy/x.sh", line)
    assert scan(root) == {("postgres-dsn-with-password", "deploy/x.sh")}


def test_inline_allow_comment_has_no_effect(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    comment = "# " + "gitleaks" + ":allow"
    plant(root, "deploy/x.sh", f"DSN={PG}{USER}:{PASS}@prod-db.internal/hk {comment}\n")
    assert scan(root) == {("postgres-dsn-with-password", "deploy/x.sh")}


def test_ci_job_ignores_inline_allow_comments() -> None:
    script = (REPO / "tools/ci/run-local.sh").read_text(encoding="utf-8").replace("\\\n", " ")
    calls = [line for line in script.splitlines() if "run gitleaks git" in line or "run gitleaks dir" in line]
    assert len(calls) == 2
    assert all("--ignore-gitleaks-allow" in line for line in calls), calls


def test_documented_exceptions_stay_quiet(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    plant(root, "backend/tests/unit/kernel/t.py", f'DSN = "{PG}{USER}:do-not-print@db/hk"\n')
    plant(root, "docs/runbooks/x.md", PG + "hk_app:hk_app@localhost:5433/hk_dev\n")
    plant(root, "docs/runbooks/y.md", "| `" + PG + "postgres:postgres@localhost:5433/postgres` |\n")
    plant(root, "deploy/compose/dev.yml", "  DSN: " + PG + "postgres:postgres@postgres:5432/hk_dev\n")
    plant(root, "tools/ci/run.sh", 'DSN="' + PG + '${PGUSER}:${PGPASSWORD}@${PGHOST}/postgres"\n')
    plant(
        root,
        "docs/design/sql/tests/50_compliance_test.sql",
        "VALUES ('DEF5GK', 'x', 'tsp_" + "taxpayer" + "_key', 'direct_" + "v1_self_tsp', 'server_kms');\n",
    )
    assert scan(root) == set()


def test_generic_rule_still_applies_outside_the_enum_line(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    secret = "tsp_" + 'taxpayer_key = "' + "q7Zr" + "Lm2Vx9Kp4Wt8Ys3N" + '"\n'
    plant(root, "backend/src/settings.py", secret)
    # همان فایل‌های آزمون SQL هم کامل اسکن می‌شوند (فهرست مجاز سطح قاعده است، نه پرش از کل فایل)
    plant(root, "docs/design/sql/tests/60_migration_test.sql", secret)
    found = scan(root)
    assert ("generic-api-key", "backend/src/settings.py") in found
    assert ("generic-api-key", "docs/design/sql/tests/60_migration_test.sql") in found
