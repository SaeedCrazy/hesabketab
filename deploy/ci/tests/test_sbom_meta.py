"""برچسب و تجمیع SBOM (deploy/ci/sbom_meta.py)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import sbom_meta as sm


def bom(*purls: str, scopes: str | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "$schema": "http://cyclonedx.org/schema/bom-1.6.schema.json",
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "version": 1,
        "metadata": {"component": {"type": "application", "bom-ref": "root", "name": "root", "version": "1"}},
        "components": [
            {"type": "library", "bom-ref": p, "name": p.split("/")[-1].split("@")[0], "version": "1", "purl": p}
            for p in purls
        ],
        "dependencies": [{"ref": "root", "dependsOn": list(purls)}],
    }
    if scopes:
        data["metadata"]["properties"] = [{"name": "hk:scopes", "value": scopes}]
    return data


def write(path: Path, data: dict[str, Any]) -> Path:
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_tag_sets_scopes_and_excludes_other_sbom(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1764288000")
    full = write(tmp_path / "full.json", bom("pkg:pypi/a@1", "pkg:pypi/b@1", "pkg:pypi/c@1"))
    runtime = write(tmp_path / "rt.json", bom("pkg:pypi/a@1"))
    out = tmp_path / "dev.json"
    assert (
        sm.main(
            ["tag", str(full), str(out), "--artifact", "dev", "--scopes", "test,ci-tools", "--exclude", str(runtime)]
        )
        == 0
    )
    data = json.loads(out.read_text("utf-8"))
    assert [c["purl"] for c in data["components"]] == ["pkg:pypi/b@1", "pkg:pypi/c@1"]
    assert data["dependencies"] == [{"ref": "root", "dependsOn": ["pkg:pypi/b@1", "pkg:pypi/c@1"]}]
    props = {p["name"]: p["value"] for p in data["metadata"]["properties"]}
    assert props == {"hk:artifact": "dev", "hk:scopes": "test,ci-tools"}
    assert data["metadata"]["timestamp"] == "2025-11-28T00:00:00Z"


def test_merge_unions_component_scopes(tmp_path: Path) -> None:
    shipped = write(tmp_path / "s.json", bom("pkg:npm/vue@1", "pkg:npm/x@1", scopes="web-assets"))
    build = write(tmp_path / "b.json", bom("pkg:npm/x@1", "pkg:npm/vite@1", scopes="ci-tools,test"))
    out = tmp_path / "agg.json"
    assert sm.main(["merge", str(out), str(shipped), str(build), "--name", "hk", "--version", "2026.11.0"]) == 0
    comps = {c["purl"]: c for c in json.loads(out.read_text("utf-8"))["components"]}
    scopes = {k: next(p["value"] for p in v["properties"] if p["name"] == "hk:scopes") for k, v in comps.items()}
    assert scopes == {
        "pkg:npm/vue@1": "web-assets",
        "pkg:npm/x@1": "ci-tools,test,web-assets",
        "pkg:npm/vite@1": "ci-tools,test",
    }


def test_invalid_bom_is_rejected(tmp_path: Path) -> None:
    broken = bom("pkg:npm/a@1")
    broken["components"][0]["type"] = "not-a-type"
    src = write(tmp_path / "broken.json", broken)
    assert sm.main(["tag", str(src), str(tmp_path / "o.json"), "--artifact", "a", "--scopes", "test"]) == 2
    assert not (tmp_path / "o.json").exists()
