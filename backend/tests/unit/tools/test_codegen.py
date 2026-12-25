"""موتور codegen، بازصدور API ماژول و گزارش INV (`tools/codegen`؛ برنامهٔ فاز ۱ §۱.۲، §۱.۱۱)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

import codegen
import gen_i18n
import gen_module_api
import invariants

GENERATOR = "from pathlib import Path\ndef outputs():\n    return {{Path({target!r}): {text!r}}}\n"


@pytest.fixture
def tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folders = (tmp_path / "arch", tmp_path / "codegen")
    for folder in folders:
        folder.mkdir()
    monkeypatch.setattr(codegen, "GENERATOR_DIRS", folders)
    return tmp_path


def generator(tools: Path, name: str, target: Path, text: str) -> None:
    (tools / "codegen" / f"gen_{name}.py").write_text(GENERATOR.format(target=str(target), text=text), encoding="utf-8")


def test_real_generators_are_found() -> None:
    assert {"errors", "i18n", "importlinter", "jalali-vectors", "module-api", "openapi"} <= set(codegen.generators())


def test_check_reports_and_never_writes(tools: Path) -> None:
    first, second = tools / "out" / "a.txt", tools / "out" / "b.txt"
    generator(tools, "demo_one", first, "یک\n")
    generator(tools, "demo_two", second, "دو\n")
    assert codegen.run("demo-one", check=True) == [first]
    assert not first.exists()
    assert codegen.run("demo-one", check=False) == [first]
    assert first.read_text(encoding="utf-8") == "یک\n"
    assert codegen.run("all", check=True) == [second]
    assert codegen.run("all", check=False) == [second]
    assert codegen.run("all", check=True) == []
    first.write_text("ویرایش دستی\n", encoding="utf-8")
    assert codegen.run("all", check=True) == [first]


def test_files_the_application_imports_come_first(tools: Path) -> None:
    """`api-client` به ترتیب نام پیش از `errors` است و برنامه را import می‌کند؛ با کد خطای کهنه نمی‌شد."""
    codes = tools / "codes.txt"
    generator(tools, "errors", codes, "تازه")
    (tools / "codegen" / "gen_api_client.py").write_text(
        f"from pathlib import Path\nassert Path({str(codes)!r}).read_text(encoding='utf-8') == 'تازه'\n"
        "def outputs():\n    return {}\n",
        encoding="utf-8",
    )
    codes.write_text("کهنه", encoding="utf-8")
    assert codegen.run("all", check=True) == [codes]  # بقیه بار نمی‌شوند، وگرنه خطای import جای پیام «stale» را می‌گرفت
    assert codegen.run("all", check=False) == [codes]
    assert codegen.run("all", check=True) == []


def test_the_command_starts_without_generated_files() -> None:
    """`hk codegen` چیزی را که خودش می‌سازد import نمی‌کند، پس فایل کهنه یا خراب را هم درست می‌کند."""
    script = "import sys, hesabketab.cli; print([m for m in sys.modules if m.endswith(('.error_codes', '.api'))])"
    env = {**os.environ, "PYTHONPATH": str(codegen.REPO_ROOT / "tools" / "codegen")}
    for source in ("", *(f"import codegen; codegen.run({name!r}, check=True); " for name in codegen.BEFORE_IMPORT)):
        command = [sys.executable, "-c", source + script]
        done = subprocess.run(command, capture_output=True, text=True, check=True, env=env)  # noqa: S603 — همین مفسر
        assert done.stdout.strip() == "[]", source


def test_unknown_and_duplicate_names_fail(tools: Path) -> None:
    with pytest.raises(KeyError, match="nothing"):
        codegen.run("nothing", check=True)
    generator(tools, "demo", tools / "x", "x")
    (tools / "arch" / "gen_demo.py").write_text("", encoding="utf-8")
    with pytest.raises(ValueError, match="'demo' is defined twice"):
        codegen.generators()


# ---------------------------------------------------------------- پیام‌های هر ماژول


@pytest.fixture
def messages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(gen_i18n, "I18N", tmp_path)
    for lang in gen_i18n.LANGS:
        (tmp_path / "locales" / lang).mkdir(parents=True)
        for name in ("core", "ledger"):
            (tmp_path / "locales" / lang / f"{name}.json").write_text(f'{{"{name}": {{}}}}', encoding="utf-8")
    return tmp_path


def test_messages_of_every_module_are_joined(messages: Path) -> None:
    text = gen_i18n.outputs()[messages / "generated" / "fa.ts"]
    assert "import core from '../locales/fa/core.json'\nimport ledger from '../locales/fa/ledger.json'\n" in text
    assert text.endswith("export default {\n  ...core,\n  ...ledger,\n}\n")


@pytest.mark.parametrize("content", ['{"core": {}}', '{"ledger": {}, "core": {}}', "{}"])
def test_a_module_cannot_overwrite_messages_of_another(messages: Path, content: str) -> None:
    (messages / "locales" / "en" / "ledger.json").write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="exactly one root key, 'ledger'"):
        gen_i18n.outputs()


def test_a_module_needs_both_languages(messages: Path) -> None:
    (messages / "locales" / "en" / "ledger.json").unlink()
    with pytest.raises(ValueError, match=r"only in one: \{'ledger'\}"):
        gen_i18n.outputs()


# ---------------------------------------------------------------- <module>/api/__init__.py


@pytest.fixture
def api(tmp_path: Path) -> Path:
    package = tmp_path / "sample" / "api"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text('"""رابط نمونه."""\n\nstale = 1\n', encoding="utf-8")
    return package


def area(package: Path, name: str, public: list[str]) -> None:
    (package / f"{name}.py").write_text(f"__all__ = {public!r}\n", encoding="utf-8")


def test_module_api_reexports_every_public_name(api: Path) -> None:
    area(api, "journals", ["void", "JournalService", "MAX_LINES"])
    area(api, "accounts", ["AccountService"])
    area(api, "private", [])
    text = gen_module_api.render(api)
    assert text == (
        '"""رابط نمونه."""\n'
        "\n"
        f"{gen_module_api.MARKER}\n"
        "from hesabketab.sample.api.accounts import AccountService\n"
        "from hesabketab.sample.api.journals import MAX_LINES, JournalService, void\n"
        "\n"
        "__all__ = [\n"
        '    "MAX_LINES",\n    "AccountService",\n    "JournalService",\n    "void",\n'
        "]\n"
    )
    (api / "__init__.py").write_text(text, encoding="utf-8")
    assert gen_module_api.render(api) == text


def test_long_imports_are_wrapped(api: Path) -> None:
    names = [f"VeryLongPublicServiceName{i}" for i in range(6)]
    area(api, "journals", names)
    text = gen_module_api.render(api)
    assert "from hesabketab.sample.api.journals import (\n    VeryLongPublicServiceName0,\n" in text
    assert max(map(len, text.splitlines())) <= gen_module_api.LINE_LENGTH


def test_module_api_refuses_ambiguity(api: Path) -> None:
    assert gen_module_api.render(api) == '"""رابط نمونه."""\n'
    area(api, "one", ["Same"])
    area(api, "two", ["Same"])
    with pytest.raises(ValueError, match="Same is public in both one and two"):
        gen_module_api.render(api)
    (api / "two.py").write_text("x = 1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="must declare __all__"):
        gen_module_api.render(api)
    (api / "__init__.py").write_text("", encoding="utf-8")
    with pytest.raises(ValueError, match="needs a docstring"):
        gen_module_api.render(api)


# ---------------------------------------------------------------- INV


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("INV-LED-26", ["INV-LED-26"]),
        ("INV-ARCH-07..09, 13", ["INV-ARCH-07", "INV-ARCH-08", "INV-ARCH-09", "INV-ARCH-13"]),
        ("INV-OPS-06, 10, 11 and INV-FE-03", ["INV-OPS-06", "INV-OPS-10", "INV-OPS-11", "INV-FE-03"]),
    ],
)
def test_invariant_series(text: str, expected: list[str]) -> None:
    assert list(invariants.expand(text)) == expected


def test_scan_compares_design_plan_and_tests(tmp_path: Path) -> None:
    mark, name = "mark." + 'inv("INV-AB-01")', "test_inv" + "_ab_03_holds"  # تکه‌تکه تا گزارش واقعی این‌ها را نخواند
    files = {
        "docs/design/01-x.md": "| **INV-AB-01** | a |\n| `INV-AB-02` | b |\n| INV-AB-03 | c |\n\nINV-AB-09 در متن\n",
        "docs/implementation/phase-1-plan.md": "| INV-AB-01, 02 | S04 |\n| INV-AB-03 | later phase |\n",
        "backend/tests/unit/test_a.py": f"@pytest.{mark}\ndef test_x(): ...\n# INV-AB-02 فقط در توضیح\n",
        "deploy/ci/tests/test_b.py": f"def {name}(): ...\n",
        "frontend/packages/money/test/a.spec.ts": "it('INV-AB-77 parity', () => {})\n",
        "frontend/apps/web/test/b.spec.ts": "it('INV-AB-78 page', () => {})\n",
    }
    for name, content in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(content, encoding="utf-8")
    report = invariants.scan(tmp_path)
    assert report.defined == {"INV-AB-01", "INV-AB-02", "INV-AB-03"}
    assert report.due == {"INV-AB-01", "INV-AB-02"}
    assert report.tested == {"INV-AB-01", "INV-AB-03", "INV-AB-77", "INV-AB-78"}
    assert report.missing == {"INV-AB-02"}
