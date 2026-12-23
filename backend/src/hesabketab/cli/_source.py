"""ابزارهایی که فقط در checkout مخزن اجرا می‌شوند (`tools/**`، `docs/**`)، نه در ایمیج."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

from hesabketab.cli._base import EXIT_CONFIG, fail

__all__ = ["load_tool", "repo_root"]


def repo_root() -> Path:
    from hesabketab.kernel.db.sqlfiles import backend_root

    return backend_root().parent


def load_tool(relative: str) -> ModuleType:
    path = repo_root() / relative
    spec = importlib.util.spec_from_file_location(path.stem, path)
    if spec is None or spec.loader is None or not path.is_file():
        fail(f"{path} not found: this command runs from a source checkout", EXIT_CONFIG)
    module = importlib.util.module_from_spec(spec)
    sys.modules[path.stem] = module
    spec.loader.exec_module(module)
    return module
