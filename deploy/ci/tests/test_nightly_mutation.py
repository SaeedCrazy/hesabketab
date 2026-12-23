"""بخش‌های جهش nightly با هارنس هم‌خوان‌اند: همهٔ بخش‌ها اجرا می‌شوند و دروازه‌ها همان MUT_SECTIONS هارنس‌اند.

بخشی که در `run_all.sh` به MUT_SECTIONS برود ولی در nightly گزارشی بماند، بازماندهٔ تازه را بی‌صدا سبز نشان می‌دهد.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[3]
HARNESS = (REPO / "docs/design/sql/run_all.sh").read_text(encoding="utf-8")


def bash_array(name: str) -> set[str]:
    match = re.search(rf"^{name}=\(([^)]*)\)", HARNESS, re.MULTILINE)
    assert match is not None, f"{name} not found in run_all.sh"
    return set(match.group(1).split())


def nightly_gates() -> dict[str, bool]:
    workflow = yaml.safe_load((REPO / ".forgejo/workflows/nightly.yml").read_text(encoding="utf-8"))
    return {row["section"]: row["gate"] for row in workflow["jobs"]["mutation"]["strategy"]["matrix"]["include"]}


def test_nightly_gates_are_the_harness_mutation_sections() -> None:
    assert {section for section, gate in nightly_gates().items() if gate} == bash_array("MUT_SECTIONS")


def test_nightly_runs_every_section_the_harness_can_mutate() -> None:
    # هارنس `mutation:platform` را رد می‌کند (پایگاه کنترل core.raise_hk ندارد)
    assert set(nightly_gates()) == bash_array("SECTIONS") - {"platform"}
