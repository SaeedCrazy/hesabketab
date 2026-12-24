"""هم‌خوانی versions.lock.toml (deploy/ci/lock_check.py): روی خود مخزن سبز و روی هر ناهم‌خوانی ساختگی قرمز."""

from __future__ import annotations

import re
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

import lock_check as lc

REPO = Path(__file__).resolve().parents[3]
FILES = [
    "deploy/versions.lock.toml",
    "deploy/ci/pyproject.toml",
    "deploy/ci/uv.lock",
    "deploy/mirrors/forgejo-runner/Dockerfile",
    "backend/pyproject.toml",
    "backend/uv.lock",
    "frontend/pnpm-workspace.yaml",
    "frontend/package.json",
    "frontend/.node-version",
    ".github/workflows/ci.yml",
    ".github/actions/toolchain/action.yml",
    ".forgejo/workflows/ci.yml",
    ".forgejo/workflows/nightly.yml",
]
LOCK = "deploy/versions.lock.toml"
RUNNER = "deploy/mirrors/forgejo-runner/Dockerfile"
PG_IMAGE = "postgres:18.7-trixie@sha256:64c8b0d31e4ab6ea665e8426ea406a94bf52de3c05b3a4a8bf713704eefa9328"
HARBOR_PG = "image: ${{ vars.HK_HARBOR }}/upstream/library/"


def pinned(rel: str, action: str) -> str:
    """پین امروز یک action در مخزن؛ ارتقای نسخه این آزمون‌ها را نمی‌شکند."""
    found = re.search(rf"{re.escape(action)}@[0-9a-f]{{40}}\b", (REPO / rel).read_text(encoding="utf-8"))
    assert found is not None, f"{action} is not pinned by commit in {rel}"
    return found.group()


CHECKOUT = pinned(".github/workflows/ci.yml", "actions/checkout")
SETUP_NODE = pinned(".github/actions/toolchain/action.yml", "actions/setup-node")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    for rel in FILES:
        dst = tmp_path / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO / rel, dst)
    return tmp_path


def edit(root: Path, rel: str, old: str, new: str, count: int = 1) -> None:
    path = root / rel
    text = path.read_text(encoding="utf-8")
    assert old in text, f"{old!r} not in {rel}"
    path.write_text(text.replace(old, new, count), encoding="utf-8")


def add_file(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def composite(uses: str) -> str:
    return f"name: x\ndescription: x\nruns:\n  using: composite\n  steps:\n    - uses: {uses}\n"


def test_inv_ops_11_repository_is_consistent() -> None:
    assert lc.run(REPO) == []


def test_copy_is_consistent(repo: Path) -> None:
    assert lc.run(repo) == []


MUTATIONS: dict[str, tuple[Callable[[Path], None], str]] = {
    "catalog bump without lock": (
        lambda r: edit(r, "frontend/pnpm-workspace.yaml", "vitest: 4.1.12", "vitest: 4.1.13"),
        "[npm] vitest",
    ),
    "new catalog entry": (
        lambda r: edit(r, "frontend/pnpm-workspace.yaml", "  vue: 3.5.42", "  vue: 3.5.42\n  left-pad: 1.3.0"),
        "[npm] left-pad",
    ),
    "planned already in catalog": (
        lambda r: edit(r, LOCK, '"decimal.js" = "10.6.0"', '"vite" = "8.1.7"'),
        "[npm.planned] vite",
    ),
    "node version drift": (lambda r: edit(r, "frontend/.node-version", "24.16.0", "24.17.0"), "runtime.node"),
    "pnpm drift": (lambda r: edit(r, "frontend/package.json", "pnpm@10.34.1", "pnpm@10.35.0"), "runtime.pnpm"),
    "ci tool unpinned": (
        lambda r: edit(r, "deploy/ci/pyproject.toml", '"pyyaml==6.0.3"', '"pyyaml>=6"'),
        "not pinned exactly",
    ),
    "ci pin not in versions.lock": (
        lambda r: edit(
            r,
            LOCK,
            'cyclonedx-python-lib = "11.7.0"\npyyaml = "6.0.3"',
            'cyclonedx-python-lib = "11.7.0"\npyyaml = "6.0.2"',
        ),
        "[python.ci]",
    ),
    "uv floor drift": (
        lambda r: edit(r, "deploy/ci/pyproject.toml", 'required-version = ">=0.11.17', 'required-version = ">=0.11.18'),
        "required-version floor",
    ),
    "exclude-newer drift": (
        lambda r: edit(r, "deploy/ci/pyproject.toml", 'exclude-newer = "2026-06-01', 'exclude-newer = "2026-09-01'),
        "exclude-newer",
    ),
    "action pinned to tag": (
        lambda r: edit(
            r,
            ".github/workflows/ci.yml",
            CHECKOUT,
            "actions/checkout@v4",
        ),
        "must be pinned to a full commit SHA",
    ),
    "unknown image digest": (
        lambda r: edit(r, ".forgejo/workflows/ci.yml", "@sha256:64c8b0d31e", "@sha256:00c8b0d31e"),
        "is not in [images]",
    ),
    "image without digest": (
        lambda r: edit(
            r,
            ".github/workflows/ci.yml",
            "image: docker.io/library/" + PG_IMAGE,
            "image: docker.io/library/postgres:18",
        ),
        "image without digest",
    ),
    # RC-03: پیشوند متغیری Harbor استثنای digest نیست
    "forgejo ci image without digest": (
        lambda r: edit(r, ".forgejo/workflows/ci.yml", HARBOR_PG + PG_IMAGE, HARBOR_PG + "postgres:latest"),
        "image without digest: ${{ vars.HK_HARBOR }}/upstream/library/postgres:latest",
    ),
    "forgejo nightly images without digest": (
        lambda r: edit(r, ".forgejo/workflows/nightly.yml", HARBOR_PG + PG_IMAGE, HARBOR_PG + "postgres:latest", -1),
        "image without digest: ${{ vars.HK_HARBOR }}/upstream/library/postgres:latest",
    ),
    "image from a variable": (
        lambda r: edit(r, ".forgejo/workflows/ci.yml", HARBOR_PG + PG_IMAGE, "image: ${{ vars.HK_PG_IMAGE }}"),
        "image without digest: ${{ vars.HK_PG_IMAGE }}",
    ),
    "digest hidden in a comment": (
        lambda r: edit(
            r, ".forgejo/workflows/ci.yml", HARBOR_PG + PG_IMAGE, HARBOR_PG + f"postgres:latest # was {PG_IMAGE}"
        ),
        "image without digest",
    ),
    "job container without digest": (
        lambda r: edit(
            r,
            ".forgejo/workflows/ci.yml",
            "    runs-on: hk-linux\n",
            "    runs-on: hk-linux\n    container: ${{ vars.HK_HARBOR }}/hk/ci-runner:latest\n",
        ),
        "image without digest: ${{ vars.HK_HARBOR }}/hk/ci-runner:latest",
    ),
    # RC-04: action مرکب، کلید نقل‌قول‌دار، سبک flow و docker://
    "composite action pinned to branch": (
        lambda r: edit(r, ".github/actions/toolchain/action.yml", SETUP_NODE, "actions/setup-node@main"),
        "action 'actions/setup-node@main' must be pinned",
    ),
    "composite action elsewhere in the tree": (
        lambda r: add_file(r, "tools/actions/x/action.yaml", composite("actions/cache@v4")),
        "tools/actions/x/action.yaml:6: action 'actions/cache@v4' must be pinned",
    ),
    "quoted uses key": (
        lambda r: edit(r, ".github/workflows/ci.yml", f"uses: {CHECKOUT}", '"uses": actions/checkout@v4'),
        "action 'actions/checkout@v4' must be pinned",
    ),
    "flow style step": (
        lambda r: edit(r, ".github/workflows/ci.yml", f"- uses: {CHECKOUT}", "- {name: x, uses: actions/checkout@v4}"),
        "action 'actions/checkout@v4' must be pinned",
    ),
    "docker action by tag": (
        lambda r: edit(r, ".github/workflows/ci.yml", f"uses: {CHECKOUT}", "uses: docker://alpine:latest"),
        "image without digest: docker://alpine:latest",
    ),
    "docker action with unknown digest": (
        lambda r: edit(
            r, ".github/workflows/ci.yml", f"uses: {CHECKOUT}", f"uses: docker://alpine:3.22@sha256:{'0' * 64}"
        ),
        "is not in [images]",
    ),
    "local action outside the scan": (
        lambda r: edit(r, ".github/workflows/ci.yml", "uses: ./.github/actions/toolchain", "uses: ./out/toolchain"),
        "local action './out/toolchain' is missing or not scanned",
    ),
    "tool installed by version only": (
        lambda r: edit(
            r, ".github/actions/toolchain/action.yml", "tools/ci/install-tools.sh pnpm", 'npm install -g "pnpm@10.34.1"'
        ),
        "installs a tool without a hash",
    ),
    "uv from pipx": (
        lambda r: edit(r, ".github/actions/toolchain/action.yml", "tools/ci/install-tools.sh uv", "pipx install uv"),
        "'pipx install' installs a tool without a hash",
    ),
    "runner base image without digest": (
        lambda r: edit(
            r,
            RUNNER,
            "@sha256:aa938a849bcb82dce8f49480f056ab82bf5c1c3ebc294f0430f37b6820e7f286",
            "",
        ),
        "forgejo-runner/Dockerfile: image without digest",
    ),
    "runner image pins its own tool version": (
        lambda r: edit(
            r,
            RUNNER,
            "ARG TOOL_VAULT\n",
            "ARG TOOL_VAULT\nARG UV_VERSION=0.11.18\n",
        ),
        "ARG UV_VERSION duplicates versions.lock.toml",
    ),
    "pinned tool differs from runtime": (
        lambda r: edit(r, LOCK, '[tools.uv]\nversion = "0.11.17"', '[tools.uv]\nversion = "0.11.18"'),
        "[tools.uv].version '0.11.18' != runtime.uv",
    ),
    "repository key fingerprint missing": (
        lambda r: edit(r, LOCK, "B97B0AFCAA1A47F044F244A07FCC7D46ACCC4CF8", "ACCC4CF8"),
        "[apt.pgdg].key_fingerprint",
    ),
    # C-06: کف وصله‌های امنیتی backend
    "locked version below the security floor": (
        lambda r: edit(r, LOCK, 'starlette = "1.3.1"', 'starlette = "1.3.2"'),
        "backend/uv.lock has starlette==1.3.1, below the security floor 1.3.2",
    ),
    "exemption without a floor": (
        lambda r: edit(r, LOCK, 'mako = "1.4.2"', '# mako = "1.4.2"'),
        "[python.security_floor] mako: missing for backend exclude-newer-package",
    ),
    "floor without an exemption": (
        lambda r: edit(r, "backend/pyproject.toml", 'anyio = "2026-07-13', '# anyio = "2026-07-13'),
        "[python.security_floor] anyio: has no exclude-newer-package entry",
    ),
    "tool checksum missing": (
        lambda r: edit(
            r,
            LOCK,
            'sha256 = "551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb"',
            'sha256 = "TODO-pin"',
        ),
        "[tools.gitleaks].sha256",
    ),
}


@pytest.mark.parametrize("case", sorted(MUTATIONS))
def test_each_drift_is_reported(repo: Path, case: str) -> None:
    mutate, expected = MUTATIONS[case]
    mutate(repo)
    problems = lc.run(repo)
    assert any(expected in p for p in problems), problems


def test_cli_exit_codes(repo: Path) -> None:
    assert lc.main(["--root", str(repo)]) == 0
    edit(repo, "frontend/package.json", "pnpm@10.34.1", "pnpm@9.0.0")
    assert lc.main(["--root", str(repo)]) == 1
