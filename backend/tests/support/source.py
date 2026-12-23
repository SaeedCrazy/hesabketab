"""خواندن کد محصول برای آزمون‌های معماری: فایل‌ها، ماژول هر فایل و رشته‌های SQL آن (بی docstring)."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

import hesabketab

PACKAGE = Path(hesabketab.__file__).parent
SCHEMAS = (
    "core|ref|rules|ledger|parties|catalog|inventory|sales|purchase|treasury|pos|tax|payroll|assets|packs|reports"
    "|migration|assistant|platform_link|platform"
)
_SQL_RE = re.compile(r"\b(?:SELECT|INSERT INTO|UPDATE|DELETE FROM|MERGE INTO|COPY|TRUNCATE|CALL|SET|NOTIFY)\b")
_WRITE_RE = re.compile(
    rf"\b(?:INSERT\s+INTO|UPDATE(?:\s+ONLY)?|DELETE\s+FROM(?:\s+ONLY)?|MERGE\s+INTO|COPY|TRUNCATE(?:\s+TABLE)?)\s+"
    rf'"?(?P<schema>{SCHEMAS})"?\."?(?P<table>[a-z_][a-z0-9_]*)',
    re.IGNORECASE,
)
_COPY_OUT_RE = re.compile(r"^\s*COPY\s+[^(]*\bTO\b", re.IGNORECASE)


@dataclass(frozen=True)
class Source:
    path: Path
    text: str

    @property
    def name(self) -> str:
        return self.path.relative_to(PACKAGE).as_posix()

    @property
    def owner(self) -> str:
        """بستهٔ سطح نخست: `kernel`، `core`، `cli`، … و نام فایل برای `app.py`."""
        return self.path.relative_to(PACKAGE).parts[0].removesuffix(".py")

    @cached_property
    def tree(self) -> ast.Module:
        return ast.parse(self.text, filename=str(self.path))

    @cached_property
    def strings(self) -> tuple[tuple[int, str], ...]:
        docstrings = {
            id(node.body[0].value)
            for node in ast.walk(self.tree)
            if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
            and node.body
            and isinstance(node.body[0], ast.Expr)
        }
        found = (n for n in ast.walk(self.tree) if isinstance(n, ast.Constant) and id(n) not in docstrings)
        return tuple((n.lineno, n.value) for n in found if isinstance(n.value, str))

    @property
    def sql(self) -> Iterator[tuple[int, str]]:
        return ((line, text) for line, text in self.strings if _SQL_RE.search(text))

    def calls(self, name: str) -> Iterator[ast.Call]:
        """فراخوانی `name(…)` یا `چیزی.name(…)`."""
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Call):
                target = node.func
                if name == (target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", None)):
                    yield node


def sources(package: Path = PACKAGE) -> list[Source]:
    return [Source(p, p.read_text(encoding="utf-8")) for p in sorted(package.rglob("*.py"))]


def written_tables(sql: str) -> list[tuple[str, str]]:
    """(اسکیما، جدول) هر نوشتن در متن SQL؛ `COPY … TO` خواندن است."""
    if _COPY_OUT_RE.match(sql):
        return []
    return [(m["schema"].lower(), m["table"].lower()) for m in _WRITE_RE.finditer(sql)]
