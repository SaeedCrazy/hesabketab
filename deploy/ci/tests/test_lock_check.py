"""هم‌خوانی versions.lock.toml (deploy/ci/lock_check.py): روی خود مخزن سبز و روی هر ناهم‌خوانی ساختگی قرمز."""

from __future__ import annotations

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
    "backend/pyproject.toml",
    "frontend/pnpm-workspace.yaml",
    "frontend/package.json",
    "frontend/.node-version",
    ".github/workflows/ci.yml",
    ".forgejo/workflows/ci.yml",
    ".forgejo/workflows/nightly.yml",
]


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    for rel in FILES:
        dst = tmp_path / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO / rel, dst)
    return tmp_path


def edit(root: Path, rel: str, old: str, new: str) -> None:
    path = root / rel
    text = path.read_text(encoding="utf-8")
    assert old in text, f"{old!r} not in {rel}"
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def test_repository_is_consistent() -> None:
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
        lambda r: edit(r, "deploy/versions.lock.toml", '"@lhci/cli" = "0.15.1"', '"vite" = "8.1.6"'),
        "[npm.planned] vite",
    ),
    "node version drift": (lambda r: edit(r, "frontend/.node-version", "24.16.0", "24.17.0"), "runtime.node"),
    "pnpm drift": (lambda r: edit(r, "frontend/package.json", "pnpm@10.34.1", "pnpm@10.35.0"), "runtime.pnpm"),
    "ci tool unpinned": (
        lambda r: edit(r, "deploy/ci/pyproject.toml", '"pyyaml==6.0.3"', '"pyyaml>=6"'),
        "not pinned exactly",
    ),
    "ci pin not in versions.lock": (
        lambda r: edit(r, "deploy/versions.lock.toml", 'pyyaml = "6.0.3"', 'pyyaml = "6.0.2"'),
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
            "actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683",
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
            "image: docker.io/library/postgres:18.7-trixie@sha256:64c8b0d31e4ab6ea665e8426ea406a94bf52de3c"
            "05b3a4a8bf713704eefa9328",
            "image: docker.io/library/postgres:18",
        ),
        "image without digest",
    ),
    "tool checksum missing": (
        lambda r: edit(
            r,
            "deploy/versions.lock.toml",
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
