"""هم‌خوانی `deploy/versions.lock.toml` با lockfileها، ابزار CI و workflowها (job «lock-check» در ۰۱ §۵-۱۶؛ ADR 0008).

پین‌های backend و ایمیج‌های Dockerfile و Compose را آزمون قرارداد backend می‌سنجد
(`backend/tests/contract/test_versions_lock.py`)؛ این اسکریپت بقیه را:

1. `[npm]` برابر `catalog` در `frontend/pnpm-workspace.yaml` (بی کم و زیاد؛ برنامه‌ریزی‌شده‌ها در `[npm.planned]`).
2. `[python.ci]` و `[python.ci-dev]` برابر پین‌های `deploy/ci/pyproject.toml` و همان نسخه‌ها در `deploy/ci/uv.lock`.
3. `runtime.node` = `frontend/.node-version`، `runtime.pnpm` = `packageManager`، `runtime.uv` = کف `required-version`
   هر دو پروژهٔ uv، و `exclude-newer` یکسان با `selection_cutoff`.
4. ابزارهای باینری CI (`REQUIRED_TOOLS`) asset، upstream و sha256 کامل دارند.
5. هر `uses:` در workflowها با SHA کامل commit پین است و هر ایمیج در workflowها با digest در `[images]` هست و
   `used_by` آن مسیر را دارد.

کد خروج: ۰ هم‌خوان، ۱ ناهم‌خوانی (فهرست چاپ می‌شود).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import yaml

REQUIRED_TOOLS = ("gitleaks", "actionlint", "cosign", "osv-scanner")
WORKFLOW_DIRS = (".forgejo/workflows", ".github/workflows")
REQ = re.compile(r"^(?P<name>[A-Za-z0-9_.-]+)(\[[^\]]*\])?==(?P<version>[^;\s]+)")
USES = re.compile(r"^\s*(?:-\s*)?uses:\s*['\"]?(?P<ref>[^'\"\s#]+)")
# «…/library/postgres:18.7-trixie@sha256:…»؛ پیشوند رجیستری می‌تواند Harbor با متغیر باشد (${{ vars.HK_HARBOR }}/…)
IMAGE = re.compile(r"(?P<path>[A-Za-z0-9._/-]+):(?P<tag>[A-Za-z0-9._-]+)@(?P<digest>sha256:[0-9a-f]{64})")
SHA40 = re.compile(r"^[0-9a-f]{40}$")


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _pins(requirements: Iterable[str], where: str, problems: list[str]) -> dict[str, str]:
    pins: dict[str, str] = {}
    for line in requirements:
        match = REQ.match(line)
        if not match:
            problems.append(f"{where}: dependency is not pinned exactly: {line!r}")
            continue
        pins[canonical(match["name"])] = match["version"]
    return pins


def _lower_bound(spec: str) -> str | None:
    match = re.search(r">=\s*([0-9][0-9.]*)", spec)
    return match.group(1) if match else None


def check_npm(lock: Mapping[str, Any], root: Path) -> list[str]:
    workspace = yaml.safe_load((root / "frontend/pnpm-workspace.yaml").read_text(encoding="utf-8"))
    catalog = {str(k): str(v) for k, v in (workspace.get("catalog") or {}).items()}
    pinned = {k: str(v) for k, v in lock.get("npm", {}).items() if k != "planned"}
    problems = [
        f"[npm] {name} = {pinned.get(name)!r} but catalog has {catalog.get(name)!r}"
        for name in sorted(set(catalog) | set(pinned))
        if catalog.get(name) != pinned.get(name)
    ]
    planned = set(lock.get("npm", {}).get("planned", {}))
    problems += [
        f"[npm.planned] {name} is already in the catalog; move it to [npm]" for name in sorted(planned & set(catalog))
    ]
    return problems


def check_python_ci(lock: Mapping[str, Any], root: Path) -> list[str]:
    problems: list[str] = []
    project = tomllib.loads((root / "deploy/ci/pyproject.toml").read_text(encoding="utf-8"))
    runtime = _pins(project["project"]["dependencies"], "deploy/ci/pyproject.toml", problems)
    dev = _pins(project.get("dependency-groups", {}).get("dev", []), "deploy/ci/pyproject.toml [dev]", problems)
    python = lock.get("python", {})
    for section, pins in (("ci", runtime), ("ci-dev", dev)):
        expected = {canonical(k): str(v) for k, v in python.get(section, {}).items()}
        if expected != pins:
            problems.append(f"[python.{section}] {expected} != deploy/ci/pyproject.toml {pins}")
    uv_lock = tomllib.loads((root / "deploy/ci/uv.lock").read_text(encoding="utf-8"))
    locked = {canonical(p["name"]): p["version"] for p in uv_lock.get("package", [])}
    problems += [
        f"deploy/ci/uv.lock resolves {name}=={locked.get(name)}, pinned {version}"
        for name, version in {**runtime, **dev}.items()
        if locked.get(name) != version
    ]
    return problems


def check_runtime(lock: Mapping[str, Any], root: Path) -> list[str]:
    problems: list[str] = []
    runtime = lock.get("runtime", {})
    node = (root / "frontend/.node-version").read_text(encoding="utf-8").strip().removeprefix("v")
    if runtime.get("node") != node:
        problems.append(f"runtime.node = {runtime.get('node')!r} but frontend/.node-version = {node!r}")
    package = json.loads((root / "frontend/package.json").read_text(encoding="utf-8"))
    manager = str(package.get("packageManager", ""))
    if manager != f"pnpm@{runtime.get('pnpm')}":
        problems.append(
            f"runtime.pnpm = {runtime.get('pnpm')!r} but frontend/package.json packageManager = {manager!r}"
        )
    cutoff = str(lock.get("selection_cutoff", ""))
    for project_path in ("backend/pyproject.toml", "deploy/ci/pyproject.toml"):
        uv_cfg = tomllib.loads((root / project_path).read_text(encoding="utf-8")).get("tool", {}).get("uv", {})
        floor = _lower_bound(str(uv_cfg.get("required-version", "")))
        if floor != runtime.get("uv"):
            problems.append(
                f"{project_path}: tool.uv.required-version floor {floor!r} != runtime.uv {runtime.get('uv')!r}"
            )
        if not str(uv_cfg.get("exclude-newer", "")).startswith(cutoff):
            problems.append(f"{project_path}: tool.uv.exclude-newer does not start with selection_cutoff {cutoff}")
    return problems


def check_tools(lock: Mapping[str, Any]) -> list[str]:
    problems: list[str] = []
    tools = lock.get("tools", {})
    for name in REQUIRED_TOOLS:
        tool = tools.get(name)
        if tool is None:
            problems.append(f"[tools.{name}] missing (used by CI)")
            continue
        if not re.fullmatch(r"[0-9a-f]{64}", str(tool.get("sha256", ""))):
            problems.append(f"[tools.{name}].sha256 must be pinned (CI installs it from the tool vault)")
        for key in ("asset", "upstream"):
            if not tool.get(key):
                problems.append(f"[tools.{name}].{key} is required")
    return problems


def workflow_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for rel in WORKFLOW_DIRS:
        base = root / rel
        if base.is_dir():
            files += sorted(p for p in base.iterdir() if p.suffix in {".yml", ".yaml"})
    return files


def check_workflows(lock: Mapping[str, Any], root: Path) -> list[str]:
    problems: list[str] = []
    files = workflow_files(root)
    if not files:
        return ["no workflow files under .forgejo/workflows or .github/workflows"]
    images = lock.get("images", {})
    by_digest = {
        str(i.get("digest")): (name, i) for name, i in images.items() if str(i.get("digest")).startswith("sha256:")
    }
    for path in files:
        rel = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8")
        try:
            yaml.safe_load(text)
        except yaml.YAMLError as exc:
            problems.append(f"{rel}: invalid YAML: {exc}")
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            match = USES.match(line)
            if not match:
                continue
            ref = match["ref"]
            if ref.startswith(("./", "docker://")):
                continue
            _, _, version = ref.partition("@")
            if not SHA40.match(version):
                problems.append(f"{rel}:{lineno}: action {ref!r} must be pinned to a full commit SHA")
        for match in IMAGE.finditer(text):
            name_tag = f"{match['path'].rsplit('/', 1)[-1]}:{match['tag']}"
            entry = by_digest.get(match["digest"])
            if entry is None:
                problems.append(f"{rel}: image {name_tag}@{match['digest'][:19]}… is not in [images]")
            elif not str(entry[1].get("ref")).endswith("/" + name_tag):
                problems.append(f"{rel}: digest of [images.{entry[0]}] used with a different name/tag {name_tag}")
            elif rel not in entry[1].get("used_by", []):
                problems.append(f"{rel}: [images.{entry[0]}].used_by must list this file")
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("image:") and "@sha256:" not in stripped and "${{" not in stripped:
                problems.append(f"{rel}: image without digest: {stripped}")
    return problems


def run(root: Path) -> list[str]:
    lock = tomllib.loads((root / "deploy/versions.lock.toml").read_text(encoding="utf-8"))
    problems: list[str] = []
    for check in (check_npm, check_python_ci, check_runtime, check_workflows):
        problems += check(lock, root)
    problems += check_tools(lock)
    return list(dict.fromkeys(problems))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="versions.lock.toml consistency (lock-check)")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    args = parser.parse_args(argv)
    problems = run(args.root)
    for problem in problems:
        print(f"lock-check: {problem}", file=sys.stderr)
    print(f"lock-check: {'FAIL' if problems else 'PASS'} ({len(problems)} problems)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
