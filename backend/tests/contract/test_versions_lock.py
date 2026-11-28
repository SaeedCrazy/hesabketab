"""deploy/versions.lock.toml منبع اجرایی نسخه‌هاست (۰۱ §۳-ب؛ job lock-check در ۰۱ §۵-۱۶).

هر پین backend با pyproject و uv.lock برابر است و هر ایمیج ارجاع‌شده در Dockerfileها و Compose همان ref و digest
فایل قفل را دارد؛ digest یا sha256 کامل است یا صریحاً "TODO-pin".
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any

import pytest

from hesabketab.kernel.db.sqlfiles import backend_root

ROOT = backend_root().parent
LOCK: dict[str, Any] = tomllib.loads((ROOT / "deploy" / "versions.lock.toml").read_text(encoding="utf-8"))
PYPROJECT: dict[str, Any] = tomllib.loads((backend_root() / "pyproject.toml").read_text(encoding="utf-8"))
UV_LOCK: dict[str, Any] = tomllib.loads((backend_root() / "uv.lock").read_text(encoding="utf-8"))
REQ = re.compile(r"^(?P<name>[A-Za-z0-9_.-]+)(\[[^\]]*\])?==(?P<version>[^;\s]+)")
DIGEST = re.compile(r"^(sha256:[0-9a-f]{64}|TODO-pin)$")
IMAGE_REF = re.compile(
    r"(?P<ref>[a-z0-9.-]+\.[a-z]{2,}(?::\d+)?/[a-z0-9._/-]+:[A-Za-z0-9._-]+)"  # registry/repo:tag
    r"@(?P<digest>sha256:[0-9a-f]{64})"
)
FILES_WITH_IMAGES = [
    "backend/Dockerfile",
    "deploy/docker/pgbouncer/Dockerfile",
    "deploy/compose/dev.yml",
]


def _pins(requirements: list[str]) -> dict[str, str]:
    pins: dict[str, str] = {}
    for line in requirements:
        match = REQ.match(line)
        assert match, f"dependency is not pinned exactly: {line!r}"
        pins[_canonical(match["name"])] = match["version"]
    return pins


def _canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def test_backend_pins_match_lock_file() -> None:
    runtime = _pins(PYPROJECT["project"]["dependencies"])
    dev = _pins(PYPROJECT["dependency-groups"]["dev"])
    assert runtime == {_canonical(k): v for k, v in LOCK["python"]["backend"].items() if _canonical(k) in runtime}
    assert set(runtime) <= {_canonical(k) for k in LOCK["python"]["backend"]}
    assert dev == {_canonical(k): v for k, v in LOCK["python"]["backend-dev"].items()}
    build = _pins(PYPROJECT["build-system"]["requires"])
    assert build == {_canonical(k): v for k, v in LOCK["python"]["build"].items()}


def test_uv_lock_resolves_the_same_versions() -> None:
    locked = {_canonical(p["name"]): p["version"] for p in UV_LOCK["package"]}
    for section in ("backend", "backend-dev"):
        for name, version in LOCK["python"][section].items():
            assert locked.get(_canonical(name)) == version, f"uv.lock has {name}=={locked.get(_canonical(name))}"
    assert PYPROJECT["tool"]["uv"]["exclude-newer"].startswith(LOCK["selection_cutoff"])


def test_image_digests_are_pinned_or_explicitly_todo() -> None:
    for name, image in LOCK["images"].items():
        assert DIGEST.fullmatch(image["digest"]), f"images.{name}.digest must be sha256:<64 hex> or TODO-pin"


@pytest.mark.parametrize("path", FILES_WITH_IMAGES)
def test_every_referenced_image_is_in_the_lock_file(path: str) -> None:
    text = (ROOT / path).read_text(encoding="utf-8")
    found = {(m["ref"], m["digest"]) for m in IMAGE_REF.finditer(text)}
    assert found, f"{path} references no digest-pinned image"
    known = {(i["ref"], i["digest"]) for i in LOCK["images"].values()}
    assert found <= known, f"{path}: not in versions.lock.toml: {sorted(found - known)}"
    for image in LOCK["images"].values():
        if (image["ref"], image["digest"]) in found:
            assert path in image["used_by"], f"{image['ref']} used_by should list {path}"
    # هیچ ایمیج بیرونی بی digest (فقط ایمیج‌های محلی hk-*)
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(("FROM ", "image:")) or re.match(r"^ARG [A-Z_]+_IMAGE=", stripped):
            target = stripped.split("=", 1)[-1] if stripped.startswith("ARG") else stripped.split(None, 1)[1]
            if target.startswith(("hk-", "${")):
                continue
            assert "@sha256:" in target, f"{path}: unpinned image {target!r}"


def test_runtime_versions_match_images_and_dockerfiles() -> None:
    images = LOCK["images"]
    assert images["python"]["ref"].endswith(f":{LOCK['runtime']['python']}-slim-trixie")
    assert images["postgres"]["ref"].endswith(f":{LOCK['runtime']['postgresql']}-trixie")
    assert images["valkey"]["ref"].endswith(f":{LOCK['runtime']['valkey']}-trixie")
    assert images["uv"]["ref"].endswith(f":{LOCK['runtime']['uv']}")
    pgbouncer = (ROOT / "deploy/docker/pgbouncer/Dockerfile").read_text(encoding="utf-8")
    assert f"ARG PGBOUNCER_VERSION={LOCK['runtime']['pgbouncer']}" in pgbouncer
    assert LOCK["images"]["hk-pgbouncer"]["version"] == LOCK["runtime"]["pgbouncer"]


def test_security_floors_are_respected() -> None:
    def key(version: str) -> tuple[int, ...]:
        return tuple(int(x) for x in re.findall(r"\d+", version))

    for name, floor in LOCK["runtime"]["security_floor"].items():
        assert key(LOCK["runtime"][name]) >= key(floor)


def test_tool_checksums_are_pinned_or_explicitly_todo() -> None:
    for name, tool in LOCK["tools"].items():
        assert re.fullmatch(r"([0-9a-f]{64}|TODO-pin)", tool["sha256"]), f"tools.{name}.sha256"
        assert re.fullmatch(r"\d+\.\d+\.\d+", tool["version"]), f"tools.{name}.version"


def test_lock_file_has_no_floating_tags() -> None:
    for name, image in LOCK["images"].items():
        tag = image["ref"].rsplit(":", 1)[-1] if ":" in image["ref"].split("/")[-1] else ""
        if image["digest"] == "TODO-pin":
            continue
        assert tag not in {"", "latest"}, f"images.{name} pins a floating tag"


def test_paths_in_used_by_exist() -> None:
    for image in LOCK["images"].values():
        for path in image.get("used_by", []):
            assert (ROOT / path).is_file(), path
        if "build" in image:
            assert Path(ROOT / image["build"]).is_file()
