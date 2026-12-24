"""موتور `hk codegen <نام>|all [--check]`.

هر فایل `gen_<name>.py` در `tools/codegen` یا `tools/arch` تابع `outputs() -> dict[Path, str]` دارد: مسیر هر فایل تولیدی و
متن کامل آن. افزودن تولیدکنندهٔ تازه یعنی افزودن یک فایل؛ این‌جا فهرستی نیست که دو برش هم‌زمان ویرایش کنند. فایل‌های تولیدی
دستی ویرایش نمی‌شوند و CI با `--check` کهنه بودنشان را رد می‌کند.

`all` اول فایل‌های پایتونی را می‌سازد که خود برنامه import می‌کند (`BEFORE_IMPORT`)؛ با کد خطا یا `api/__init__.py` کهنه برنامه
بالا نمی‌آید و سند OpenAPI و کلاینت ساخته نمی‌شود.
"""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import cast

REPO_ROOT = Path(__file__).resolve().parents[2]
GENERATOR_DIRS: tuple[Path, ...] = (REPO_ROOT / "tools" / "arch", REPO_ROOT / "tools" / "codegen")

BEFORE_IMPORT = ("errors", "module-api")  # فقط متن مخزن را می‌خوانند

Outputs = Callable[[], Mapping[Path, str]]


def generators() -> dict[str, Path]:
    """نام → فایل، به ترتیب نام."""
    found: dict[str, Path] = {}
    for directory in GENERATOR_DIRS:
        for path in sorted(directory.glob("gen_*.py")):
            name = path.stem.removeprefix("gen_").replace("_", "-")
            if name in found:
                raise ValueError(f"generator {name!r} is defined twice: {found[name]} and {path}")
            found[name] = path
    return dict(sorted(found.items()))


def load_outputs(path: Path) -> Outputs:
    spec = importlib.util.spec_from_file_location(path.stem, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[path.stem] = module
    spec.loader.exec_module(module)
    return cast("Outputs", module.outputs)


def run(name: str, *, check: bool) -> list[Path]:
    """فایل‌هایی که با تولید تازه فرق دارند؛ بی `check` همان‌ها نوشته می‌شوند."""
    table = generators()
    if name != "all" and name not in table:
        raise KeyError(name)
    if name != "all":
        return _run([table[name]], check=check)
    first = [path for known, path in table.items() if known in BEFORE_IMPORT]
    changed = _run(first, check=check)
    if check and changed:  # بقیه برنامه را import می‌کنند و با این فایل‌های کهنه خطای بی‌ربط می‌دهند
        return changed
    return changed + _run([path for path in table.values() if path not in first], check=check)


def _run(paths: Iterable[Path], *, check: bool) -> list[Path]:
    changed: list[Path] = []
    for path in paths:
        for target, text in load_outputs(path)().items():
            current = target.read_text(encoding="utf-8") if target.is_file() else None
            if current == text:
                continue
            changed.append(target)
            if not check:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8")
    return changed
