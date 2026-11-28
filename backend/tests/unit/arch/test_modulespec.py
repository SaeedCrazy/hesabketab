"""INV-ARCH-07: گراف import ماژول‌ها DAG و برابر `ModuleSpec.depends_on` است (۰۱ §۵-۲).

- فایل commitشدهٔ `backend/.importlinter` همان خروجی `tools/arch/gen_importlinter.py` است؛
- `lint-imports` روی درخت فعلی سبز است؛
- و قراردادها واقعاً نقض را می‌گیرند: نقض‌های تزریقی در کپی موقت درخت منبع باید قرمز شوند.
"""

from __future__ import annotations

import importlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import gen_importlinter
from hesabketab.kernel.db.sqlfiles import backend_root
from hesabketab.registry import load_specs

CONFIG = backend_root() / ".importlinter"
SRC = backend_root() / "src"


def test_specs_match_layers_and_importlinter() -> None:
    assert CONFIG.read_text(encoding="utf-8") == gen_importlinter.render(), (
        "backend/.importlinter is stale: (cd backend && uv run python ../tools/arch/gen_importlinter.py --write)"
    )


def test_generator_check_mode_agrees() -> None:
    assert gen_importlinter.main(["--check"]) == 0


def test_layer_order_follows_design_table() -> None:
    lines = gen_importlinter.layer_lines(load_specs())
    assert lines[:3] == ["cli", "app", "registry"]
    assert lines[-2:] == ["kernel", "contracts"]
    # لایهٔ دارای یال هم‌لایه دو زیرلایه می‌شود (۰۱ §۵-۲ بند ۱)
    assert lines.index("catalog") < lines.index("parties")
    assert lines.index("treasury") < lines.index("assets | inventory | tax")
    assert lines.index("core") < lines.index("ref")
    assert lines.index("packs") < lines.index("migration | reports")
    assert "payroll | purchase | sales" in lines
    assert "edge | platform" in lines


def test_forbidden_contracts_cover_undeclared_lower_layer_edges() -> None:
    text = gen_importlinter.render()

    def forbidden_of(module: str) -> set[str]:
        section = text.split(f"[importlinter:contract:deps-{module}]", 1)[1].split("\n[", 1)[0]
        block = section.split("forbidden_modules =\n", 1)[1].split("allow_indirect_imports", 1)[0]
        return {line.strip().removeprefix("hesabketab.") for line in block.splitlines() if line.strip()}

    # ستون «وابستگی مجاز» فهرست کامل است، نه بستار گذرا (۰۱ §۵-۱؛ R-XFK بند ۵)
    assert "ledger" in forbidden_of("pos")
    assert {"catalog", "inventory", "assets"} <= forbidden_of("treasury")
    assert "assets" in forbidden_of("sales")
    assert "migration" in forbidden_of("packs")
    assert "reports" not in forbidden_of("packs")
    assert "tax" not in forbidden_of("treasury")


def test_lint_imports_passes_on_the_tree() -> None:
    configuration = importlib.import_module("importlinter.configuration")
    use_cases = importlib.import_module("importlinter.application.use_cases")
    configuration.configure()
    assert use_cases.lint_imports(config_filename=str(CONFIG), cache_dir=None) is True


# (فایل هدف، import تزریقی، نام قراردادی که باید BROKEN شود)
_INJECTED = {
    "pos->ledger": ("pos/api/__init__.py", "import hesabketab.ledger.api", "pos imports only"),
    "treasury->catalog": ("treasury/api/__init__.py", "import hesabketab.catalog.api", "treasury imports"),
    "private-domain": ("sales/api/__init__.py", "import hesabketab.ledger.domain", "private to ledger"),
    "kernel->core": ("kernel/modules.py", "import hesabketab.core.api", "Module DAG layers"),
    "ref->core": ("ref/api/__init__.py", "import hesabketab.core.api", "Module DAG layers"),
    "contracts->sqlalchemy": ("contracts/events/__init__.py", "import sqlalchemy", "pure-Pydantic"),
    "platform->core": ("platform/api/__init__.py", "import hesabketab.core.api", "control plane imports"),
    "llm-not-assistant": ("tax/api/__init__.py", "import hesabketab.integrations.llm", "integrations.llm"),
}
VIOLATIONS = [
    pytest.param(target, line + "\n", expected, id=key) for key, (target, line, expected) in _INJECTED.items()
]


@pytest.mark.parametrize(("target", "injected", "expected"), VIOLATIONS)
def test_contracts_catch_injected_violation(tmp_path: Path, target: str, injected: str, expected: str) -> None:
    tree = tmp_path / "src"
    shutil.copytree(SRC, tree, ignore=shutil.ignore_patterns("__pycache__"))
    victim = tree / "hesabketab" / target
    victim.write_text(victim.read_text(encoding="utf-8") + "\n" + injected, encoding="utf-8")
    lint_imports = Path(sys.executable).with_name("lint-imports")
    env = {**os.environ, "PYTHONPATH": str(tree)}
    result = subprocess.run(  # noqa: S603  # ابزار خود venv با آرگومان ثابت
        [str(lint_imports), "--config", str(CONFIG), "--no-cache"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=180,
    )
    assert result.returncode != 0, result.stdout
    # همان قرارداد باید در بخش «Broken contracts» گزارش شود، نه فقط «یک قرارداد»
    assert "Broken contracts" in result.stdout, result.stdout
    assert expected in result.stdout.split("Broken contracts", 1)[1], result.stdout
