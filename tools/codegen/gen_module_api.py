"""`<module>/api/__init__.py`: بازصدور نام‌های عمومی `api/<area>.py` (برنامهٔ فاز ۱ §۱.۲).

نام عمومی همان `__all__` هر ناحیه است. متن با تجزیهٔ AST ساخته می‌شود، نه با import، تا تولید به کهنگی همین فایل‌ها وابسته نباشد.
docstring بسته حفظ می‌شود؛ تنها بخش دستی فایل همان است.
"""

from __future__ import annotations

import ast
from collections.abc import Mapping
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[2] / "backend" / "src" / "hesabketab"
LINE_LENGTH = 120  # backend/ruff.toml
MARKER = "# GENERATED below by tools/codegen/gen_module_api.py — do not edit; run `hk codegen module-api`."


def public_names(path: Path) -> list[str]:
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and [ast.unparse(t) for t in node.targets] == ["__all__"]:
            return sorted(ast.literal_eval(node.value), key=_sort_key)
    raise ValueError(f"{path} must declare __all__: it is the public API of its module")


def _sort_key(name: str) -> tuple[int, str]:
    """ترتیب isort: ثابت، کلاس، تابع."""
    return (0 if name.isupper() else 1 if name[:1].isupper() else 2, name)


def _import_line(module: str, area: str, names: list[str]) -> str:
    names = sorted(names, key=lambda n: (_sort_key(n)[0], n.lower()))  # I001 ignores case; RUF022 (`__all__`) does not
    line = f"from hesabketab.{module}.api.{area} import {', '.join(names)}"
    if len(line) <= LINE_LENGTH:
        return line
    return "\n".join([f"from hesabketab.{module}.api.{area} import (", *(f"    {n}," for n in names), ")"])


def render(package: Path) -> str:
    module = package.parent.name
    docstring = ast.get_docstring(ast.parse((package / "__init__.py").read_text(encoding="utf-8")), clean=False)
    if docstring is None:
        raise ValueError(f"{package}/__init__.py needs a docstring")
    areas = {p.stem: public_names(p) for p in sorted(package.glob("*.py")) if p.stem != "__init__"}
    header = f'"""{docstring}"""\n'
    areas = {area: names for area, names in areas.items() if names}
    if not areas:
        return header
    owners: dict[str, str] = {}
    for area, names in areas.items():
        for name in names:
            if name in owners:
                raise ValueError(f"{module}.api: {name} is public in both {owners[name]} and {area}")
            owners[name] = area
    exported = "\n".join(f'    "{name}",' for name in sorted(owners, key=_sort_key))
    imports = "\n".join(_import_line(module, area, names) for area, names in areas.items())
    return f"{header}\n{MARKER}\n{imports}\n\n__all__ = [\n{exported}\n]\n"


def outputs() -> Mapping[Path, str]:
    return {p: render(p.parent) for p in sorted(PACKAGE_ROOT.glob("*/api/__init__.py"))}
