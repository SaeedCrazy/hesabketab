"""`hk lint gucs`: هر جای تنظیم GUC در پایتون و SQL با رجیستری R-GUC می‌خواند (جدول ۰۲ §۵.۱۸؛ INV-ARCH-06).

نگهبان زمان اجرا (`guc`) فقط دستورهایی را می‌بیند که از engine برنامه می‌گذرند؛ `set_config` درون بدنهٔ یک تابع SQL یا یک
migration را نمی‌بیند. این lint همان‌ها را هم می‌خواند: نام باید ثبت شده باشد و تنظیم‌کننده همانی که جدول گفته است.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

from hesabketab.kernel.db.guc import UOW_ONLY_GUCS, comment_end, sql_tokens
from hesabketab.kernel.modules import ModuleSpec

__all__ = ["SQL_SETTERS", "declared_gucs", "python_problems", "sql_problems"]

# توابع SQL که خودشان یک GUC را می‌گذارند (ستون سوم جدول ۰۲ §۵.۱۸). بقیهٔ GUCها فقط از UnitOfWork می‌آیند.
SQL_SETTERS: Mapping[str, frozenset[str]] = {
    "hk.tenant_write_scope": frozenset({"core.apply_desired_state"}),
    "app.system_role_sync": frozenset({"core.provision_tenant", "core.sync_system_roles"}),
    # یک همگام‌سازی همهٔ مستأجران را می‌پیماید و زنجیرهٔ ممیزی هر کدام زمینهٔ خودش را می‌خواهد (ADR 0016)
    "app.tenant_id": frozenset({"core.role_sync_effects"}),
    "hk.assistant_system": frozenset(
        {"assistant.purge_threads", "assistant.erase_user_content", "assistant.expire_proposals"}
    ),
}
# نشست‌های مدیریتی خود hk migrate؛ زمینهٔ مستأجر نمی‌سازند و از PgBouncer نمی‌گذرند
_PYTHON_SETTERS: Mapping[str, frozenset[str]] = {
    "kernel/db/uow.py": UOW_ONLY_GUCS,
    "kernel/db/migrate.py": frozenset({"lock_timeout", "statement_timeout"}),
    "kernel/db/maintenance.py": frozenset(
        {"app.tenant_id", "app.request_id", "lock_timeout", "session_replication_role"}
    ),
}

_NAME = r"[A-Za-z_]\w*"
_CREATE_ROUTINE = re.compile(
    rf"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:FUNCTION|PROCEDURE)\s+({_NAME}\s*\.\s*{_NAME})", re.IGNORECASE
)
_SET_CONFIG = re.compile(r"\bset_config\s*\(\s*(?P<quote>')?", re.IGNORECASE)
# GUC سفارشی همیشه نقطه دارد؛ `SET search_path` و مانند آن موضوع این lint نیست
_SET_NAME = re.compile(rf"\b(?:SET|RESET)\s+(?:LOCAL\s+|SESSION\s+)?({_NAME}\s*\.\s*{_NAME})", re.IGNORECASE)
_EXECUTED_TEXT = re.compile(r"\bEXECUTE\s+(?:format\s*\(\s*)?(?:E\s*)?(?=')", re.IGNORECASE)
_PYTHON_SET = re.compile(r"\bset_config\s*\(|^\s*(?:SET|RESET)\s+(?!TRANSACTION|CONSTRAINTS)[\w.]+", re.MULTILINE)


@dataclass(frozen=True, slots=True)
class _Setting:
    offset: int
    name: str | None  # None: نام نوشته‌شده متن ثابت نیست
    routine: str | None  # تابع SQL دربرگیرنده


def declared_gucs(specs: Iterable[ModuleSpec]) -> dict[str, str]:
    """نام GUC ← مالک، از هسته و `ModuleSpec.gucs`."""
    owners = dict.fromkeys(UOW_ONLY_GUCS, "kernel")
    for spec in specs:
        for guc in spec.gucs:
            owners.setdefault(guc.name, spec.name)
    return owners


def _masked(sql: str, *, bodies: bool) -> str:
    """همان متن با همان طول: توضیح و درون متن‌های نقل‌قولی فاصله می‌شود؛ `bodies` بدنهٔ `$$…$$` را هم کد می‌خواند."""
    out: list[str] = []
    position = 0
    for token in sql_tokens(sql):
        out.append(sql[position : token.start()])
        text, position = token[0], token.end()
        if text == "/*":
            position = comment_end(sql, position)
            out.append(" " * (position - token.start()))
        elif text.startswith("$") and bodies:
            edge = len(token["tag"]) + 2
            out += [" " * edge, _masked(text[edge:-edge], bodies=True), " " * edge]
        elif text.startswith(("$", "--")):
            out.append(" " * len(text))
        elif token["name"] is not None:
            out.append(f" {token['name']} ")
        else:  # '…' یا E'…'
            first = text.index("'") + 1
            out.append(text[:first] + " " * (len(text) - first - 1) + "'")
    out.append(sql[position:])
    return "".join(out)


def _settings(sql: str) -> Iterator[_Setting]:
    outer, code = _masked(sql, bodies=False), _masked(sql, bodies=True)
    routines: list[tuple[int, int, str]] = []
    for created in _CREATE_ROUTINE.finditer(outer):
        end = outer.find(";", created.start())
        name = re.sub(r"\s", "", created[1]).lower()
        routines.append((created.start(), len(outer) if end < 0 else end, name))

    def routine_at(offset: int) -> str | None:
        return next((name for start, end, name in routines if start <= offset < end), None)

    for call in _SET_CONFIG.finditer(code):
        literal = sql[call.end() : sql.index("'", call.end())] if call["quote"] else None
        yield _Setting(call.start(), literal, routine_at(call.start()))
    for statement in _SET_NAME.finditer(code):
        yield _Setting(statement.start(), re.sub(r"\s", "", statement[1]), routine_at(statement.start()))
    for execute in _EXECUTED_TEXT.finditer(code):
        start = execute.end() + 1
        text = sql[start : code.index("'", start)]
        for inner in _settings(text.replace("''", "'")):
            yield _Setting(start + inner.offset, inner.name, routine_at(start))


def sql_problems(name: str, sql: str, gucs: Collection[str]) -> list[str]:
    """نام ثبت‌نشده، یا تنظیم از تابع یا دستوری که جدول R-GUC اجازه نداده است."""
    problems = []
    for found in sorted(_settings(sql), key=lambda s: s.offset):
        where = f"{name}:{sql.count(chr(10), 0, found.offset) + 1}"
        if found.name is None:
            problems.append(f"{where}: the GUC name in set_config must be a literal")
        elif found.name not in gucs:
            problems.append(f"{where}: {found.name} is not a registered GUC (ModuleSpec.gucs)")
        elif found.routine not in SQL_SETTERS.get(found.name, frozenset()):
            problems.append(f"{where}: {found.name} may not be set by {found.routine or 'a top-level statement'}")
    return problems


def _strings(tree: ast.Module) -> Iterator[ast.Constant]:
    documented = ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
    docstrings = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, documented) and node.body and isinstance(node.body[0], ast.Expr)
    }
    yield from (n for n in ast.walk(tree) if isinstance(n, ast.Constant) and id(n) not in docstrings)


def python_problems(package: Path, path: Path, text: str, gucs: Mapping[str, str]) -> list[str]:
    """`set_config` و `SET` فقط در UnitOfWork و hk migrate؛ `set_registered_guc` فقط با نام ثابت و از ماژول مالک."""
    relative = path.relative_to(package)
    name, owner = relative.as_posix(), relative.parts[0].removesuffix(".py")
    tree = ast.parse(text, filename=str(path))
    allowed = _PYTHON_SETTERS.get(name)
    problems = []
    for node in _strings(tree):
        if not isinstance(node.value, str) or not _PYTHON_SET.search(node.value):
            continue
        if allowed is None:
            problems.append(f"{name}:{node.lineno}: only the unit of work may use set_config or SET")
        else:
            literals = re.findall(r"set_config\s*\(\s*'([^']*)'", node.value)
            problems += [f"{name}:{node.lineno}: {guc} may not be set here" for guc in literals if guc not in allowed]
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call) or getattr(call.func, "attr", None) != "set_registered_guc":
            continue
        guc = call.args[0] if call.args else None
        if not isinstance(guc, ast.Constant) or not isinstance(guc.value, str):
            problems.append(f"{name}:{call.lineno}: the GUC name must be a literal")
        elif gucs.get(guc.value) != owner:
            problems.append(f"{name}:{call.lineno}: {guc.value} is not in ModuleSpec.gucs of {owner}")
    return problems
