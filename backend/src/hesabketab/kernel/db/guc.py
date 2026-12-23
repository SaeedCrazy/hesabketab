"""رجیستری GUC (R-GUC؛ ۰۲ §۵.۱۸) و نگهبان دستورهای `SET`.

زمینهٔ مستأجر و پرچم‌های تراکنشی فقط از `UnitOfWork` تنظیم می‌شوند. نگهبان روی هر engine هر راه دیگر عوض کردن GUC را رد
می‌کند: یک `SET` سطح نشست از PgBouncer به درخواست مستأجر دیگر نشت می‌کند. نگهبان برای اشتباه برنامه‌نویس است، نه برای
SQL دشمن (آن را پارامتر بستن می‌گیرد)، پس دستور را پیش از سنجش از توضیح، متن و نام نقل‌قولی پاک می‌کند تا شکل نوشتن آن مهم
نباشد. راهی که باز هم دیده نشود اثرش یک تراکنش است: UnitOfWork در آغاز هر تراکنش **همهٔ** GUCهای ثبت‌شده را می‌گذارد یا
خالی می‌کند (`module_gucs`).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping
from functools import lru_cache
from typing import Any

from hesabketab.kernel.modules import GucSpec

__all__ = [
    "GUC_OPTION",
    "UOW_ONLY_GUCS",
    "UnregisteredGucError",
    "check_guc",
    "comment_end",
    "configure_gucs",
    "module_gucs",
    "reject_foreign_set",
    "sql_skeleton",
    "sql_tokens",
]

# فقط خود UnitOfWork این‌ها را می‌گذارد؛ هیچ ماژولی نمی‌تواند با set_registered_guc عوضشان کند
UOW_ONLY_GUCS = frozenset(
    {
        "app.tenant_id",
        "app.user_id",
        "app.request_id",
        "app.actor_via",
        "app.impersonation_session_id",
        "app.job_lock_token",
        "app.worker_id",
        "hk.tenant_write_scope",
        "app.system_role_sync",
        "statement_timeout",
        "lock_timeout",
    }
)
GUC_OPTION = "hk_guc"
UOW_TOKEN = object()  # گزینهٔ اجرا با همین شیء یعنی دستور از خود UnitOfWork است
_registry: dict[str, GucSpec] = {}

_SUSPECT_RE = re.compile(r'set|\bdo\b|\balter\b|\bdiscard\b|u&"', re.IGNORECASE)
_TOKEN_RE = re.compile(
    r"""--[^\n]*                                   # توضیح یک‌خطی
      | /\*                                        # توضیح چندخطی تودرتو؛ پایانش جدا پیدا می‌شود
      | (?<![\w$])[eE]'(?:[^'\\]|\\.|'')*'         # متن با گریز
      | '(?:[^']|'')*'
      | (?<![\w$])\$(?P<tag>(?:[^\W\d]\w*)?)\$.*?\$(?P=tag)\$
      | "(?P<name>(?:[^"]|"")*)"
    """,
    re.VERBOSE | re.DOTALL,
)
_COMMENT_EDGE_RE = re.compile(r"/\*|\*/")
_FORBIDDEN_RE = re.compile(
    r"""\bset_config\b
      | \bupdate\s+(?:only\s+)?(?:pg_catalog\s*\.\s*)?pg_settings\b
      | \bu&"
      | (?:^|;)\s*(?:
            set\b(?!\s+(?:transaction|constraints)\b)
          | (?:reset|discard)\b
          | alter\s+(?:role|user|database|system)\b
        )
    """,
    re.VERBOSE | re.IGNORECASE,
)


# بدنهٔ DO متن است و در اسکلت نمی‌ماند؛ پس در آن همین واژه‌ها، حتی درون EXECUTE، ممنوع‌اند
_DO_RE = re.compile(r"(?:^|;)\s*do\b", re.IGNORECASE)
_DO_BODY_RE = re.compile(r"\b(?:re)?set\b|set_config|pg_settings|\bdiscard\b|\bexecute\b", re.IGNORECASE)


class UnregisteredGucError(RuntimeError):
    """تنظیم GUC بیرون از UnitOfWork یا رجیستری R-GUC؛ همیشه باگ برنامه است."""


def configure_gucs(specs: Iterable[GucSpec]) -> None:
    """رجیستری را از `ModuleSpec.gucs` پر می‌کند (ریشهٔ ترکیب؛ هر بار جایگزین کامل)."""
    fresh = {spec.name: spec for spec in specs}
    _registry.clear()
    _registry.update(fresh)


def module_gucs() -> tuple[str, ...]:
    """پرچم‌های ماژول‌ها که UnitOfWork در آغاز هر تراکنش خالی می‌کند."""
    return tuple(sorted(_registry.keys() - UOW_ONLY_GUCS))


def check_guc(name: str, value: str) -> None:
    spec = _registry.get(name)
    if name in UOW_ONLY_GUCS or spec is None:
        raise UnregisteredGucError(f"{name} is not a module GUC registered in ModuleSpec.gucs")
    if not re.fullmatch(spec.pattern, value):
        raise UnregisteredGucError(f"{name} does not accept this value")


def sql_tokens(sql: str) -> Iterator[re.Match[str]]:
    """توضیح، متن، بدنهٔ `$$` و نام نقل‌قولی. نشانهٔ `/*` فقط آغاز است و پایانش با `comment_end` پیدا می‌شود؛ پس نشانه‌ای
    که پیش از آن پایان آمده نشانه نیست."""
    position = 0
    while (token := _TOKEN_RE.search(sql, position)) is not None:
        yield token
        position = comment_end(sql, token.end()) if token[0] == "/*" else token.end()


def sql_skeleton(statement: str) -> str:
    """دستور بی توضیح و بی متن؛ نام نقل‌قولی بی گیومه می‌آید، چون `"set_config"(…)` همان تابع است."""
    out: list[str] = []
    position = 0
    for token in sql_tokens(statement):
        out.append(statement[position : token.start()])
        position = token.end()
        if token[0] == "/*":
            position = comment_end(statement, position)
            out.append(" ")
        elif token["name"] is not None:
            unicode_name = statement[max(0, token.start() - 2) : token.start()].lower() == "u&"
            out.append('"' if unicode_name else token["name"])  # گریز `U&"…"` بازخوانده نمی‌شود؛ خودش ممنوع است
        else:
            out.append(" ")
    out.append(statement[position:])
    return "".join(out)


def comment_end(statement: str, position: int) -> int:
    depth = 1
    while depth and (edge := _COMMENT_EDGE_RE.search(statement, position)) is not None:
        depth += 1 if edge[0] == "/*" else -1
        position = edge.end()
    return len(statement) if depth else position


@lru_cache(maxsize=2048)
def _changes_a_guc(statement: str) -> bool:
    if _SUSPECT_RE.search(statement) is None:
        return False
    skeleton = sql_skeleton(statement)
    if _DO_RE.search(skeleton) and _DO_BODY_RE.search(statement):
        return True
    return _FORBIDDEN_RE.search(skeleton) is not None


def reject_foreign_set(statement: str, execution_options: Mapping[str, Any]) -> None:
    if execution_options.get(GUC_OPTION) is not UOW_TOKEN and _changes_a_guc(statement):
        raise UnregisteredGucError("only kernel/db/uow.py may use set_config or SET (01 §5-5, R-GUC)")
