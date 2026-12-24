"""پیکربندی deploy/ci/squawk.toml: migration خطرناک برای سرویس زنده رد و الگوهای مجاز ۰۱ §۵-۱۴-۱ پذیرفته می‌شود.

به باینری squawk نسخهٔ قفل‌شده نیاز دارد (PATH یا HK_CI_TOOLS_DIR/bin)؛ بی آن skip می‌شود، مگر HK_CI_REQUIRE_TOOLS=1
(job «ci-self» در CI) که نبودنش شکست است.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

CONFIG = Path(__file__).resolve().parents[1] / "squawk.toml"


def squawk() -> str:
    tools_dir = os.environ.get("HK_CI_TOOLS_DIR", str(Path.home() / ".cache/hk-ci-tools"))
    found = shutil.which("squawk") or shutil.which("squawk", path=f"{tools_dir}/bin")
    if found:
        return found
    if os.environ.get("HK_CI_REQUIRE_TOOLS") == "1":
        pytest.fail("squawk is required (tools/ci/install-tools.sh squawk-cli)")
    pytest.skip("squawk not installed")


def rules(tmp_path: Path, sql: str) -> set[str]:
    file = tmp_path / "revision.sql"
    file.write_text(f"BEGIN;\n{sql}\nCOMMIT;\n", encoding="utf-8")
    # squawk با GITHUB_ACTIONS حتی با --reporter json پیام annotation می‌نویسد
    proc = subprocess.run(
        [squawk(), "--config", str(CONFIG), "--reporter", "json", str(file)],
        capture_output=True, text=True, check=False,
        env={k: v for k, v in os.environ.items() if k != "GITHUB_ACTIONS"},
    )  # fmt: skip
    found = {item["rule_name"] for item in json.loads(proc.stdout)}
    assert proc.returncode == (1 if found else 0), proc.stderr
    return found


ALLOWED = {
    "new table": """
        CREATE TABLE core.widget (
          tenant_id uuid NOT NULL REFERENCES core.tenant, id uuid NOT NULL DEFAULT uuidv7(),
          status text NOT NULL CHECK (status IN ('open','closed')), position smallint NOT NULL DEFAULT 0,
          row_version integer NOT NULL DEFAULT 1, PRIMARY KEY (tenant_id, id));
        CREATE INDEX widget_status_ix ON core.widget (tenant_id, status);""",
    "column with a constant default": "ALTER TABLE core.job ADD COLUMN color text NOT NULL DEFAULT 'blue';",
    "wider list": """
        ALTER TABLE core.job ADD CONSTRAINT job_color_v2 CHECK (color IN ('blue','red')) NOT VALID;
        ALTER TABLE core.job DROP CONSTRAINT job_color_v1;""",
    "validation": "ALTER TABLE core.job VALIDATE CONSTRAINT job_color_v2;",
    "not null after a validated check": "ALTER TABLE core.job ALTER COLUMN color SET NOT NULL;",
    "concurrent index": """COMMIT;
        CREATE INDEX CONCURRENTLY IF NOT EXISTS job_color_ix ON core.job (tenant_id, color);
        BEGIN;""",
    "contract": "ALTER TABLE core.job DROP COLUMN color;",
}


@pytest.mark.parametrize("sql", ALLOWED.values(), ids=ALLOWED)
def test_allowed_patterns_pass(tmp_path: Path, sql: str) -> None:
    assert rules(tmp_path, sql) == set()


@pytest.mark.parametrize(
    ("sql", "rule"),
    [
        ("CREATE INDEX job_color_ix ON core.job (color);", "require-concurrent-index-creation"),
        ("ALTER TABLE core.job ADD CONSTRAINT job_color_ck CHECK (color <> '');", "constraint-missing-not-valid"),
        ("ALTER TABLE core.job ADD COLUMN token uuid DEFAULT gen_random_uuid();", "adding-field-with-default"),
        ("ALTER TABLE core.job ADD COLUMN size integer NOT NULL;", "adding-required-field"),
        ("ALTER TABLE core.job ALTER COLUMN color TYPE varchar(10);", "changing-column-type"),
        ("ALTER TABLE core.job ADD CONSTRAINT job_color_uq UNIQUE (color);", "disallowed-unique-constraint"),
    ],
)
def test_statements_that_block_a_live_table_are_refused(tmp_path: Path, sql: str, rule: str) -> None:
    assert rule in rules(tmp_path, sql)
