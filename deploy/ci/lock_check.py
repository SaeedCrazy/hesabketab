"""هم‌خوانی `deploy/versions.lock.toml` با lockfileها، ابزار CI و workflowها (job «lock-check» در ۰۱ §۵-۱۶؛ ADR 0008).

پین‌های backend و ایمیج‌های Dockerfile و Compose را آزمون قرارداد backend می‌سنجد
(`backend/tests/contract/test_versions_lock.py`)؛ این اسکریپت بقیه را:

1. `[npm]` برابر `catalog` در `frontend/pnpm-workspace.yaml` (بی کم و زیاد؛ برنامه‌ریزی‌شده‌ها در `[npm.planned]`).
2. `[python.ci]` و `[python.ci-dev]` برابر پین‌های `deploy/ci/pyproject.toml` و همان نسخه‌ها در `deploy/ci/uv.lock`.
3. `runtime.node` = `frontend/.node-version`، `runtime.pnpm` = `packageManager`، `runtime.uv` = کف `required-version`
   هر دو پروژهٔ uv، و `exclude-newer` یکسان با `selection_cutoff`.
4. ابزارهای باینری CI (`REQUIRED_TOOLS`) asset، upstream و sha256 کامل دارند؛ نسخهٔ `[tools.uv|pnpm|node]` برابر
   `[runtime]`؛ ایمیج runner (`deploy/mirrors/forgejo-runner/Dockerfile`) پایهٔ دارای digest دارد و ابزار را فقط با
   `install-tools.sh` از همین قفل می‌گیرد.
5. `[python.security_floor]` همان کلیدهای `exclude-newer-package` در `backend/pyproject.toml` است و `backend/uv.lock`
   هیچ‌کدام را پایین‌تر از کف ندارد (C-06).
6. workflowها و همهٔ `action.yml`ها به‌صورت YAML خوانده می‌شوند (نه با regex سطری): هر `uses` با SHA کامل commit یا
   `docker://…@sha256:…`، هر `image` و `container` با digest (پیشوند رجیستری `${{ vars.X }}/` استثنا نیست) و همان digest
   در `[images]` با `used_by` همان مسیر؛ و هیچ گام `run` ابزار را فقط با نسخه از pip، pipx یا npm نصب نمی‌کند.

کد خروج: ۰ هم‌خوان، ۱ ناهم‌خوانی (فهرست چاپ می‌شود).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tomllib
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any

import yaml

REQUIRED_TOOLS = ("gitleaks", "actionlint", "cosign", "osv-scanner", "squawk-cli", "uv", "pnpm", "node")
RUNTIME_TOOLS = ("uv", "pnpm", "node")  # نسخه برابر [runtime]
RUNNER_DOCKERFILE = "deploy/mirrors/forgejo-runner/Dockerfile"
WORKFLOW_DIRS = (".forgejo/workflows", ".github/workflows")
ACTION_FILES = frozenset({"action.yml", "action.yaml"})
PRUNED_DIRS = frozenset({".git", "node_modules", ".venv", "out", "dist"})
REQ = re.compile(r"^(?P<name>[A-Za-z0-9_.-]+)(\[[^\]]*\])?==(?P<version>[^;\s]+)")
# «…/library/postgres:18.7-trixie@sha256:…»؛ پیشوند رجیستری می‌تواند Harbor با متغیر باشد (${{ vars.HK_HARBOR }}/…)
IMAGE = re.compile(r"(?P<path>[A-Za-z0-9._/-]+):(?P<tag>[A-Za-z0-9._-]+)@(?P<digest>sha256:[0-9a-f]{64})")
SHA40 = re.compile(r"^[0-9a-f]{40}$")
PINNED_IMAGE = re.compile(rf"^{IMAGE.pattern}$")
REGISTRY_VAR = re.compile(r"^\$\{\{\s*vars\.[A-Za-z_][A-Za-z0-9_]*\s*\}\}/")
# نصب ابزار فقط با نسخه (بی hash) در گام run؛ ابزار از tools/ci/install-tools.sh با sha256 قفل می‌آید
UNHASHED_INSTALL = re.compile(
    r"\bpipx\s+(?:install|run)\b|\bpip3?\s+install\b(?!.*--require-hashes)|\buv\s+tool\s+(?:install|run)\b|\buvx\b"
    r"|\bnpm\s+(?:install|i|add)\b[^\n]*?\s(?:-g|--global)\b|\bcorepack\s+(?:enable|prepare)\b"
    r"|\bcurl\b[^\n]*\|\s*(?:sudo\s+)?(?:ba|z)?sh\b"
)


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


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", version))


def check_security_floor(lock: Mapping[str, Any], root: Path) -> list[str]:
    """وصله‌های امنیتی پس از مهلت (C-06): جدول قفل، exclude-newer-package و uv.lock یک چیز می‌گویند."""
    floor = {canonical(k): str(v) for k, v in lock.get("python", {}).get("security_floor", {}).items()}
    uv_cfg = tomllib.loads((root / "backend/pyproject.toml").read_text(encoding="utf-8")).get("tool", {}).get("uv", {})
    exempted = {canonical(k) for k in uv_cfg.get("exclude-newer-package", {})}
    uv_lock = tomllib.loads((root / "backend/uv.lock").read_text(encoding="utf-8"))
    locked = {canonical(p["name"]): str(p.get("version", "")) for p in uv_lock.get("package", [])}
    problems = [
        f"[python.security_floor] {name}: "
        + ("missing for backend exclude-newer-package" if name in exempted else "has no exclude-newer-package entry")
        for name in sorted(exempted ^ set(floor))
    ]
    for name, minimum in sorted(floor.items()):
        version = locked.get(name)
        if version is None:
            problems.append(f"[python.security_floor] {name} is not in backend/uv.lock; remove the row")
        elif _version_key(version) < _version_key(minimum):
            problems.append(f"backend/uv.lock has {name}=={version}, below the security floor {minimum}")
    return problems


def check_tools(lock: Mapping[str, Any], _root: Path) -> list[str]:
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
    for name in RUNTIME_TOOLS:
        version = tools.get(name, {}).get("version")
        if version != lock.get("runtime", {}).get(name):
            problems.append(f"[tools.{name}].version {version!r} != runtime.{name}")
    fingerprint = str(lock.get("apt", {}).get("pgdg", {}).get("key_fingerprint", ""))
    if not re.fullmatch(r"[0-9A-F]{40}", fingerprint):
        problems.append("[apt.pgdg].key_fingerprint must be the full 40-hex fingerprint of the repository key")
    return problems


def check_runner_image(lock: Mapping[str, Any], root: Path) -> list[str]:
    """ایمیج runner: پایه با digest قفل، ابزار فقط با install-tools.sh (نسخه یا sha256 دوم در Dockerfile نیست)."""
    text = (root / RUNNER_DOCKERFILE).read_text(encoding="utf-8")
    args = dict(re.findall(r"^ARG ([A-Z0-9_]+)=(\S+)$", text, flags=re.MULTILINE))
    base = args.get("BASE_IMAGE", "")
    problems = [f"{RUNNER_DOCKERFILE}: {p}" for p in _image_problems(base, RUNNER_DOCKERFILE, _images_by_digest(lock))]
    problems += [
        f"{RUNNER_DOCKERFILE}: ARG {name} duplicates versions.lock.toml; install-tools.sh reads the lock"
        for name in sorted(args)
        if name.endswith(("_VERSION", "_SHA256"))
    ]
    problems += [
        f"{RUNNER_DOCKERFILE}: {match.group(0).strip()!r} installs a tool without a hash"
        for match in UNHASHED_INSTALL.finditer(text)
    ]
    return problems


def workflow_files(root: Path) -> list[Path]:
    """workflowها و هر action مرکب یا Docker محلی (`**/action.y{a}ml`)."""
    files: list[Path] = []
    for rel in WORKFLOW_DIRS:
        base = root / rel
        if base.is_dir():
            files += sorted(p for p in base.iterdir() if p.suffix in {".yml", ".yaml"})
    if not files:
        return []
    actions: list[Path] = []
    for folder, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in PRUNED_DIRS]
        actions += [Path(folder) / n for n in names if n in ACTION_FILES]
    return files + sorted(actions)


def _scalars(node: yaml.Node | None, key: str = "") -> Iterator[tuple[str, str, int]]:
    """(کلید، مقدار، سطر) هر مقدار ساده در درخت YAML، مستقل از شکل نوشتن (نقل‌قول، سبک flow، anchor)."""
    if isinstance(node, yaml.MappingNode):
        for name, value in node.value:
            yield from _scalars(value, str(name.value) if isinstance(name, yaml.ScalarNode) else "")
    elif isinstance(node, yaml.SequenceNode):
        for value in node.value:
            yield from _scalars(value, "")
    elif isinstance(node, yaml.ScalarNode):
        yield key, str(node.value), node.start_mark.line + 1


def _uses_problem(ref: str, root: Path, scanned: frozenset[Path]) -> str | None:
    if ref.startswith("docker://"):
        return None  # با قاعدهٔ ایمیج سنجیده می‌شود
    if ref.startswith("./"):
        # مسیر محلی فقط اگر خودش هم در همین بررسی خوانده می‌شود (نه پوشهٔ ناموجود یا کنارگذاشته‌شده مثل out/)
        target = (root / ref).resolve()
        found = bool(scanned & {target, *(target / name for name in ACTION_FILES)})
        return None if found else f"local action {ref!r} is missing or not scanned"
    _, _, version = ref.partition("@")
    return None if SHA40.match(version) else f"action {ref!r} must be pinned to a full commit SHA"


def _images_by_digest(lock: Mapping[str, Any]) -> dict[str, tuple[str, Mapping[str, Any]]]:
    return {
        str(image.get("digest")): (name, image)
        for name, image in lock.get("images", {}).items()
        if str(image.get("digest")).startswith("sha256:")
    }


def _image_problems(value: str, rel: str, by_digest: Mapping[str, tuple[str, Mapping[str, Any]]]) -> Iterator[str]:
    image = REGISTRY_VAR.sub("", value.strip()).removeprefix("docker://")
    match = PINNED_IMAGE.match(image)
    if match is None:
        yield f"image without digest: {value}"
        return
    name_tag = f"{match['path'].rsplit('/', 1)[-1]}:{match['tag']}"
    entry = by_digest.get(match["digest"])
    if entry is None:
        yield f"image {name_tag}@{match['digest'][:19]}… is not in [images]"
    elif not str(entry[1].get("ref")).endswith("/" + name_tag):
        yield f"digest of [images.{entry[0]}] used with a different name/tag {name_tag}"
    elif rel not in entry[1].get("used_by", []):
        yield f"[images.{entry[0]}].used_by must list this file"


def check_workflows(lock: Mapping[str, Any], root: Path) -> list[str]:
    problems: list[str] = []
    files = workflow_files(root)
    if not files:
        return ["no workflow files under .forgejo/workflows or .github/workflows"]
    by_digest = _images_by_digest(lock)
    scanned = frozenset(path.resolve() for path in files)
    for path in files:
        rel = path.relative_to(root).as_posix()
        try:
            tree = yaml.compose(path.read_text(encoding="utf-8"), Loader=yaml.SafeLoader)
        except yaml.YAMLError as exc:
            problems.append(f"{rel}: invalid YAML: {exc}")
            continue
        for key, value, line in _scalars(tree):
            if key == "uses":
                problem = _uses_problem(value, root, scanned)
                if problem:
                    problems.append(f"{rel}:{line}: {problem}")
            if key in {"image", "container"} or (key == "uses" and value.startswith("docker://")):
                problems += [f"{rel}:{line}: {p}" for p in _image_problems(value, rel, by_digest)]
            if key == "run":
                problems += [
                    f"{rel}:{line}: {match.group(0).strip()!r} installs a tool without a hash; "
                    "use tools/ci/install-tools.sh with [tools.*]"
                    for match in UNHASHED_INSTALL.finditer(value)
                ]
    return problems


def run(root: Path) -> list[str]:
    lock = tomllib.loads((root / "deploy/versions.lock.toml").read_text(encoding="utf-8"))
    problems: list[str] = []
    for check in (
        check_npm,
        check_python_ci,
        check_runtime,
        check_security_floor,
        check_tools,
        check_runner_image,
        check_workflows,
    ):
        problems += check(lock, root)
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
