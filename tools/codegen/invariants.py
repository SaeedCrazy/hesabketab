"""شناسه‌های INV در طراحی، در برنامهٔ فاز ۱ و در آزمون‌ها (`hk lint invariants`).

تعریف = نخستین خانهٔ ردیف جدول در `docs/design/*.md`. آزمون = `@pytest.mark.inv("INV-…")`، نام `test_inv_<area>_<nn>_…` یا شناسه در
عنوان آزمون TypeScript. ردیف‌های برنامهٔ فاز ۱ که برش مشخص (Sxx) دارند «موعددار» هستند.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

ID_RE = re.compile(r"INV-[A-Z]+-\d+")
_DEFINITION_RE = re.compile(r"^\|\s*\*{0,2}`?(INV-[A-Z]+-\d+)", re.MULTILINE)
_PLAN_ROW_RE = re.compile(r"^\|\s*(INV-[^|]*)\|(.*)\|\s*$", re.MULTILINE)
_SERIES_RE = re.compile(r"INV-([A-Z]+)-(\d+)((?:(?:\.\.|, ?)\d+)*)")
_MARK_RE = re.compile(r"mark\.inv\(([^)]*)\)")
_NAME_RE = re.compile(r"def test_inv_([a-z]+)_(\d+)(?:_|\()")
_SLICE_RE = re.compile(r"\bS\d\d\b")


@dataclass(frozen=True, slots=True)
class Report:
    defined: frozenset[str]
    due: frozenset[str]
    tested: frozenset[str]

    @property
    def missing(self) -> frozenset[str]:
        return self.defined - self.tested


def expand(text: str) -> Iterator[str]:
    """`INV-ARCH-01..09, 13` ← تک‌تک شناسه‌ها."""
    for area, first, rest in _SERIES_RE.findall(text):
        last = int(first)
        yield f"INV-{area}-{first}"
        for separator, number in re.findall(r"(\.\.|, ?)(\d+)", rest):
            for value in range(last + 1, int(number) + 1) if separator == ".." else [int(number)]:
                yield f"INV-{area}-{value:02d}"
            last = int(number)


def _python_ids(text: str) -> Iterator[str]:
    for arguments in _MARK_RE.findall(text):
        yield from ID_RE.findall(arguments)
    for area, number in _NAME_RE.findall(text):
        yield f"INV-{area.upper()}-{number}"


def scan(root: Path) -> Report:
    defined: set[str] = set()
    for path in sorted((root / "docs" / "design").glob("[0-9][0-9]-*.md")):
        defined.update(_DEFINITION_RE.findall(path.read_text(encoding="utf-8")))
    due: set[str] = set()
    plan = (root / "docs" / "implementation" / "phase-1-plan.md").read_text(encoding="utf-8")
    for ids, rest in _PLAN_ROW_RE.findall(plan):
        if _SLICE_RE.search(rest):
            due.update(expand(ids))
    tested: set[str] = set()
    for folder in (root / "backend" / "tests", root / "deploy" / "ci" / "tests"):
        for path in folder.rglob("test_*.py"):
            tested.update(_python_ids(path.read_text(encoding="utf-8")))
    frontend = root / "frontend"
    for folder in (*frontend.glob("packages/*/test"), *frontend.glob("apps/*/src"), frontend / "e2e" / "specs"):
        for path in folder.rglob("*.spec.ts"):
            tested.update(ID_RE.findall(path.read_text(encoding="utf-8")))
    return Report(defined=frozenset(defined), due=frozenset(due) & frozenset(defined), tested=frozenset(tested))
