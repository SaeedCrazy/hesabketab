"""SBOM فضای کاری pnpm (deploy/ci/sbom_pnpm.py): بستار prod، اسکن sourcemap، سکوی دیگر و طرح CycloneDX 1.6."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

import sbom_pnpm as sp

LOCK: dict[str, Any] = {
    "lockfileVersion": "9.0",
    "importers": {
        ".": {"devDependencies": {"tool": {"specifier": "1.0.0", "version": "1.0.0"}}},
        "apps/web": {
            "dependencies": {
                "@hk/ui": {"specifier": "workspace:*", "version": "link:../../packages/ui"},
                "vue": {"specifier": "3.0.0", "version": "3.0.0(typescript@5.0.0)"},
            },
            "devDependencies": {
                "bundler": {"specifier": "2.0.0", "version": "2.0.0"},
                "typescript": {"specifier": "5.0.0", "version": "5.0.0"},
            },
        },
        "packages/ui": {
            "dependencies": {"@scope/icons": {"specifier": "1.0.0", "version": "1.0.0"}},
            "devDependencies": {"fontpkg": {"specifier": "9.0.0", "version": "9.0.0"}},
        },
    },
    "packages": {
        "vue@3.0.0": {
            "resolution": {"integrity": "sha512-" + "A" * 86 + "=="},
            "peerDependencies": {"typescript": "*"},
            "peerDependenciesMeta": {"typescript": {"optional": True}},
        },
        "typescript@5.0.0": {"resolution": {"integrity": "sha512-" + "B" * 86 + "=="}},
        "@scope/icons@1.0.0": {"resolution": {"integrity": "sha512-" + "C" * 86 + "=="}},
        "shared@1.0.0": {"resolution": {"integrity": "sha512-" + "D" * 86 + "=="}},
        "bundler@2.0.0": {"resolution": {"integrity": "sha512-" + "E" * 86 + "=="}},
        "polyfill@3.0.0": {"resolution": {"integrity": "sha512-" + "F" * 86 + "=="}},
        "binding-darwin@2.0.0": {"resolution": {"integrity": "sha512-" + "G" * 86 + "=="}, "os": ["darwin"]},
        "wasm-helper@1.0.0": {"resolution": {"integrity": "sha512-" + "H" * 86 + "=="}},
        "fontpkg@9.0.0": {"resolution": {"integrity": "sha512-" + "I" * 86 + "=="}},
        "tool@1.0.0": {"resolution": {"integrity": "sha512-" + "J" * 86 + "=="}},
        "string-width@4.0.0": {"resolution": {"integrity": "sha512-" + "K" * 86 + "=="}},
    },
    "snapshots": {
        "vue@3.0.0(typescript@5.0.0)": {
            "dependencies": {"shared": "1.0.0"},
            "optionalDependencies": {"typescript": "5.0.0"},
        },
        "typescript@5.0.0": {},
        "@scope/icons@1.0.0": {},
        "shared@1.0.0": {},
        "bundler@2.0.0": {
            "dependencies": {"polyfill": "3.0.0", "string-width-cjs": "string-width@4.0.0"},
            "optionalDependencies": {"binding-darwin": "2.0.0"},
        },
        "polyfill@3.0.0": {},
        "binding-darwin@2.0.0": {"dependencies": {"wasm-helper": "1.0.0"}},
        "wasm-helper@1.0.0": {},
        "fontpkg@9.0.0": {},
        "tool@1.0.0": {},
        "string-width@4.0.0": {},
    },
}

INSTALLED: dict[str, tuple[str, str, dict[str, Any]]] = {
    "vue@3.0.0_typescript@5.0.0": ("vue", "3.0.0", {"license": "MIT"}),
    "typescript@5.0.0": ("typescript", "5.0.0", {"license": "Apache-2.0"}),
    "@scope+icons@1.0.0": ("@scope/icons", "1.0.0", {"license": "ISC"}),
    "shared@1.0.0": ("shared", "1.0.0", {"licenses": [{"type": "MIT"}, {"type": "Apache-2.0"}]}),
    "bundler@2.0.0": ("bundler", "2.0.0", {"license": {"type": "BSD-3-Clause"}}),
    "polyfill@3.0.0": ("polyfill", "3.0.0", {"license": "MIT"}),
    "fontpkg@9.0.0": ("fontpkg", "9.0.0", {"license": "OFL"}),
    "tool@1.0.0": ("tool", "1.0.0", {"license": "(MIT OR CC0-1.0)"}),
    "string-width@4.0.0": ("string-width", "4.0.0", {"license": "MIT"}),
}


def make_workspace(tmp_path: Path, *, skip: str | None = None) -> Path:
    fe = tmp_path / "frontend"
    fe.mkdir()
    (fe / "pnpm-lock.yaml").write_text(yaml.safe_dump(LOCK), encoding="utf-8")
    (fe / "package.json").write_text('{"name": "@hk/frontend", "version": "2026.11.0"}', encoding="utf-8")
    for dirname, (name, version, extra) in INSTALLED.items():
        if dirname == skip:
            continue
        pkg = fe / "node_modules" / ".pnpm" / dirname / "node_modules" / name
        pkg.mkdir(parents=True)
        (pkg / "package.json").write_text(json.dumps({"name": name, "version": version, **extra}), encoding="utf-8")
    # symlink هم‌سایه (وابستگی) نباید جزء جدا شمرده شود
    link = fe / "node_modules" / ".pnpm" / "vue@3.0.0_typescript@5.0.0" / "node_modules" / "shared"
    link.symlink_to(fe / "node_modules" / ".pnpm" / "shared@1.0.0" / "node_modules" / "shared")
    return fe


def make_policy(tmp_path: Path) -> Path:
    policy = tmp_path / "policy.toml"
    policy.write_text('[shipped_extra]\nnpm = [{ package = "fontpkg", reason = "font subset" }]\n', encoding="utf-8")
    return policy


def make_sourcemaps(tmp_path: Path) -> Path:
    maps = tmp_path / "sm" / "assets"
    maps.mkdir(parents=True)
    sources = [
        "../../../node_modules/.pnpm/polyfill@3.0.0/node_modules/polyfill/index.js",
        "../../../node_modules/.pnpm/@scope+icons@1.0.0/node_modules/@scope/icons/dist/a.js",
        "../../src/main.ts",
    ]
    (maps / "index-abc.js.map").write_text(json.dumps({"version": 3, "sources": sources}), encoding="utf-8")
    return maps.parent


def run(tmp_path: Path, fe: Path, *extra: str) -> tuple[int, dict[str, Any], dict[str, Any]]:
    shipped, build = tmp_path / "out" / "web.json", tmp_path / "out" / "build.json"
    rc = sp.main(
        [
            "--lockfile", str(fe / "pnpm-lock.yaml"),
            "--node-modules", str(fe / "node_modules"),
            "--policy", str(make_policy(tmp_path)),
            "--app", "apps/web",
            "--shipped-out", str(shipped),
            "--build-out", str(build),
            *extra,
        ]
    )  # fmt: skip
    if rc != 0:
        return rc, {}, {}
    return rc, json.loads(shipped.read_text("utf-8")), json.loads(build.read_text("utf-8"))


def by_name(bom: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {c["name"]: c for c in bom["components"]}


def props(component: dict[str, Any]) -> dict[str, str]:
    return {p["name"]: p["value"] for p in component.get("properties", [])}


def test_prod_closure_follows_links_and_skips_optional_peers(tmp_path: Path) -> None:
    rc, shipped, build = run(tmp_path, make_workspace(tmp_path))
    assert rc == 0
    names = set(by_name(shipped))
    # vue و وابستگی‌اش، و آیکون‌ها از راه بستهٔ فضای کاری (link:)؛ typescript (peer اختیاری) نه
    assert {"vue", "shared", "@scope/icons", "fontpkg"} <= names
    assert "typescript" not in names
    assert "typescript" in by_name(build)
    assert "@hk/ui" not in names | set(by_name(build))  # بستهٔ فضای کاری جزء جدا نیست
    meta = {p["name"]: p["value"] for p in shipped["metadata"]["properties"]}
    assert meta == {"hk:artifact": "web-assets", "hk:scopes": "web-assets,onprem-bundle"}


def test_sourcemap_moves_bundled_dev_dependency_to_shipped(tmp_path: Path) -> None:
    fe = make_workspace(tmp_path)
    rc, shipped, build = run(tmp_path, fe, "--sourcemaps", str(make_sourcemaps(tmp_path)))
    assert rc == 0
    polyfill = by_name(shipped)["polyfill"]
    assert "bundled (sourcemap)" in props(polyfill)["hk:shipped-because"]
    assert "polyfill" not in by_name(build)
    assert "prod-dependency" in props(by_name(shipped)["@scope/icons"])["hk:shipped-because"]


def test_licences_hashes_and_purls(tmp_path: Path) -> None:
    rc, shipped, build = run(tmp_path, make_workspace(tmp_path))
    assert rc == 0
    comps = {**by_name(shipped), **by_name(build)}
    assert comps["vue"]["licenses"] == [{"license": {"id": "MIT"}}]
    assert comps["shared"]["licenses"] == [{"expression": "(MIT OR Apache-2.0)"}]  # آرایهٔ قدیمی licenses = OR
    assert comps["bundler"]["licenses"] == [{"license": {"id": "BSD-3-Clause"}}]
    assert comps["fontpkg"]["licenses"] == [{"license": {"name": "OFL"}}]  # نام غیر SPDX؛ دروازه clarification می‌خواهد
    assert comps["@scope/icons"]["purl"] == "pkg:npm/%40scope/icons@1.0.0"
    assert comps["vue"]["hashes"][0]["alg"] == "SHA-512"
    assert len(comps["vue"]["hashes"][0]["content"]) == 128
    assert "string-width" in comps  # وابستگی alias («string-width-cjs: string-width@4.0.0»)


def test_other_platform_binary_and_its_deps_are_marked_not_failed(tmp_path: Path) -> None:
    rc, _, build = run(tmp_path, make_workspace(tmp_path))
    assert rc == 0
    comps = by_name(build)
    for name in ("binding-darwin", "wasm-helper"):
        assert props(comps[name]).get("hk:platform-optional") == "true"
        assert "licenses" not in comps[name]


def test_missing_install_is_an_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc, _, _ = run(tmp_path, make_workspace(tmp_path, skip="polyfill@3.0.0"))
    assert rc == 2
    assert "polyfill@3.0.0 is in the lockfile but not installed" in capsys.readouterr().err


def test_sourcemap_package_not_in_lockfile_is_an_error(tmp_path: Path) -> None:
    fe = make_workspace(tmp_path)
    maps = tmp_path / "sm2"
    maps.mkdir()
    rogue = "node_modules/.pnpm/rogue@1.0.0/node_modules/rogue/x.js"
    (maps / "a.js.map").write_text(json.dumps({"sources": [rogue]}), encoding="utf-8")
    rc, _, _ = run(tmp_path, fe, "--sourcemaps", str(maps))
    assert rc == 2


@pytest.mark.parametrize(
    ("name", "dirname", "version"),
    [
        ("vue", "vue@3.5.42", "3.5.42"),
        ("@vue/shared", "@vue+shared@3.5.42", "3.5.42"),
        ("pinia", "pinia@3.0.4_typescript@5.9.3_vue@3.5.42_typescript@5.9.3_", "3.0.4"),
    ],
)
def test_version_from_store_dir(name: str, dirname: str, version: str) -> None:
    assert sp.version_from_store_dir(name, dirname) == version


def test_generated_bom_is_schema_valid_and_deterministic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1764288000")
    fe = make_workspace(tmp_path)
    _, first, _ = run(tmp_path, fe)
    _, second, _ = run(tmp_path, fe)
    assert first == second
    sp.validate(first)
    assert first["metadata"]["timestamp"] == "2025-11-28T00:00:00Z"
