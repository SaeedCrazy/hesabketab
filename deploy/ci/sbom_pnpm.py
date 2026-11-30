"""SBOM CycloneDX 1.6 برای فضای کاری pnpm فرانت (۰۱ §۵-۱۵-۳؛ ADR 0008 §۵).

`cyclonedx-npm` چیدمان node_modules در pnpm را نمی‌شناسد (روی `npm ls` تکیه دارد)، پس SBOM از خود
`pnpm-lock.yaml` (گراف، نسخه و integrity) و `package.json` نصب‌شدهٔ هر بسته در `node_modules/.pnpm` (مجوز) ساخته
می‌شود. دو SBOM خروجی:

- **تحویلی** (`--shipped-out`، scopeهای `--shipped-scopes`): بستار وابستگی‌های `dependencies` برنامه‌ها
  (`--app`؛ بی peer اختیاری)، به‌اضافهٔ هر بسته‌ای که در sourcemap یک build آزمایشی دیده شد (`--sourcemaps`؛ مثل
  core-js که plugin-legacy در bundle می‌گذارد) و بسته‌های `[shipped_extra].npm` سیاست مجوز.
- **build** (`--build-out`، scopeهای `--build-scopes`): بقیهٔ بسته‌های قفل.

بستهٔ ویژهٔ سکوی دیگر (`os`/`cpu` در قفل) که این‌جا نصب نیست با خاصیت `hk:platform-optional=true` و بی مجوز
می‌آید. بستهٔ فضای کاری (`link:`) جزء برنامهٔ ریشه است و جزء جدا نیست.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import sys
import tomllib
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from cyclonedx.schema import SchemaVersion
from cyclonedx.spdx import fixup_id, is_expression
from cyclonedx.validation.json import JsonStrictValidator

SOURCEMAP_PKG = re.compile(r"node_modules/\.pnpm/(?P<dir>[^/]+)/node_modules/(?P<name>(?:@[^/]+/)?[^/]+)/")


class SbomError(RuntimeError):
    pass


@dataclass(frozen=True, order=True)
class PkgId:
    name: str
    version: str

    @property
    def key(self) -> str:
        return f"{self.name}@{self.version}"

    @property
    def purl(self) -> str:
        name = self.name.replace("@", "%40", 1) if self.name.startswith("@") else self.name
        return f"pkg:npm/{name}@{self.version}"


@dataclass
class PkgInfo:
    pid: PkgId
    integrity: str | None
    platform_specific: bool
    optional_peers: frozenset[str]
    deps: set[PkgId] = field(default_factory=set)
    prod_deps: set[PkgId] = field(default_factory=set)
    license: str | None = None
    installed: bool = False
    shipped_reasons: set[str] = field(default_factory=set)


def split_key(key: str) -> tuple[str, str]:
    """«@scope/name@1.2.3(peer@1)» ← («@scope/name», «1.2.3(peer@1)»)."""
    at = key.find("@", 1)
    if at < 0:
        raise SbomError(f"bad lockfile key {key!r}")
    return key[:at], key[at + 1 :]


def base_version(ref: str) -> str:
    return ref.split("(", 1)[0]


def resolve_ref(name: str, ref: str) -> str | None:
    """مقدار وابستگی در قفل ← کلید snapshot؛ None برای link: (بستهٔ فضای کاری)."""
    if ref.startswith("link:"):
        return None
    head = ref.split("(", 1)[0]
    if "@" in head[1:]:
        return ref  # alias: «string-width@4.2.3»
    return f"{name}@{ref}"


def pkg_id_of(snapshot_key: str) -> PkgId:
    name, ref = split_key(snapshot_key)
    return PkgId(name, base_version(ref))


class Lock:
    def __init__(self, path: Path) -> None:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if str(data.get("lockfileVersion")) != "9.0":
            raise SbomError(f"{path}: unsupported lockfileVersion {data.get('lockfileVersion')!r}")
        self.importers: dict[str, Mapping[str, Any]] = data.get("importers", {}) or {}
        self.packages: dict[str, Mapping[str, Any]] = data.get("packages", {}) or {}
        self.snapshots: dict[str, Mapping[str, Any]] = data.get("snapshots", {}) or {}
        self.infos: dict[PkgId, PkgInfo] = {}
        for key, meta in self.packages.items():
            name, version = split_key(key)
            pid = PkgId(name, version)
            peers_meta = meta.get("peerDependenciesMeta", {}) or {}
            optional_peers = frozenset(n for n, m in peers_meta.items() if (m or {}).get("optional"))
            self.infos[pid] = PkgInfo(
                pid=pid,
                integrity=(meta.get("resolution", {}) or {}).get("integrity"),
                platform_specific=any(k in meta for k in ("os", "cpu", "libc")),
                optional_peers=optional_peers,
            )
        for skey, snap in self.snapshots.items():
            pid = pkg_id_of(skey)
            info = self.infos.get(pid)
            if info is None:
                raise SbomError(f"snapshot {skey} has no packages entry")
            for section in ("dependencies", "optionalDependencies"):
                for dep, ref in (snap.get(section, {}) or {}).items():
                    target = resolve_ref(dep, str(ref))
                    if target is None:
                        continue
                    dep_id = pkg_id_of(target)
                    info.deps.add(dep_id)
                    if dep not in info.optional_peers:
                        info.prod_deps.add(dep_id)

    def importer_deps(self, importer: str, sections: Iterable[str]) -> tuple[set[PkgId], set[str]]:
        """وابستگی‌های مستقیم یک importer: (بسته‌ها، importerهای link‌شده)."""
        imp = self.importers.get(importer)
        if imp is None:
            raise SbomError(f"importer {importer!r} not in lockfile")
        pkgs: set[PkgId] = set()
        links: set[str] = set()
        for section in sections:
            for dep, spec in (imp.get(section, {}) or {}).items():
                ref = str(spec["version"]) if isinstance(spec, dict) else str(spec)
                target = resolve_ref(dep, ref)
                if target is None:
                    links.add(os.path.normpath(os.path.join(importer, ref.removeprefix("link:"))))
                else:
                    pkgs.add(pkg_id_of(target))
        return pkgs, links

    def closure(self, roots: Iterable[PkgId], *, prod: bool, skip: frozenset[PkgId] = frozenset()) -> set[PkgId]:
        seen: set[PkgId] = set()
        stack = list(roots)
        while stack:
            pid = stack.pop()
            if pid in seen or pid in skip:
                continue
            seen.add(pid)
            info = self.infos.get(pid)
            if info is None:
                raise SbomError(f"{pid.key} referenced but not in packages")
            stack.extend(info.prod_deps if prod else info.deps)
        return seen

    def prod_closure(self, importers: Iterable[str]) -> set[PkgId]:
        roots: set[PkgId] = set()
        pending = list(importers)
        visited: set[str] = set()
        while pending:
            imp = pending.pop()
            if imp in visited:
                continue
            visited.add(imp)
            pkgs, links = self.importer_deps(imp, ("dependencies", "optionalDependencies"))
            roots |= pkgs
            pending.extend(links)
        return self.closure(roots, prod=True)

    def all_reachable(self, skip: frozenset[PkgId] = frozenset()) -> set[PkgId]:
        roots: set[PkgId] = set()
        for imp in self.importers:
            pkgs, _ = self.importer_deps(imp, ("dependencies", "devDependencies", "optionalDependencies"))
            roots |= pkgs
        return self.closure(roots, prod=False, skip=skip)


def license_of(manifest: Mapping[str, Any]) -> str | None:
    """فیلد مجوز package.json ← عبارت SPDX (آرایهٔ قدیمی `licenses` = OR)."""
    lic = manifest.get("license")
    if isinstance(lic, str) and lic.strip():
        return lic.strip()
    if isinstance(lic, dict) and lic.get("type"):
        return str(lic["type"])
    legacy = manifest.get("licenses")
    if isinstance(legacy, list):
        kinds = [str(x["type"] if isinstance(x, dict) else x) for x in legacy if x]
        if kinds:
            return kinds[0] if len(kinds) == 1 else "(" + " OR ".join(kinds) + ")"
    return None


def index_installed(node_modules: Path) -> dict[PkgId, str | None]:
    """همهٔ بسته‌های واقعی (نه symlink) زیر node_modules/.pnpm ← مجوز."""
    found: dict[PkgId, str | None] = {}
    store = node_modules / ".pnpm"
    if not store.is_dir():
        raise SbomError(f"{store} not found; run pnpm install first")
    for entry in os.scandir(store):
        nm = Path(entry.path) / "node_modules"
        if not entry.is_dir(follow_symlinks=False) or not nm.is_dir():
            continue
        candidates: list[Path] = []
        for child in os.scandir(nm):
            if child.is_symlink():
                continue
            if child.name.startswith("@") and child.is_dir():
                candidates += [Path(c.path) for c in os.scandir(child.path) if not c.is_symlink()]
            elif child.is_dir():
                candidates.append(Path(child.path))
        for pkg_dir in candidates:
            manifest_path = pkg_dir / "package.json"
            if not manifest_path.is_file():
                continue
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if "name" in manifest and "version" in manifest:
                found[PkgId(str(manifest["name"]), str(manifest["version"]))] = license_of(manifest)
    return found


def sourcemap_packages(dirs: Iterable[Path]) -> set[tuple[str, str]]:
    """(نام بسته، نام پوشهٔ .pnpm) برای هر منبع node_modules در فایل‌های *.map."""
    out: set[tuple[str, str]] = set()
    for root in dirs:
        maps = sorted(root.rglob("*.map"))
        if not maps:
            raise SbomError(f"no *.map files under {root}")
        for path in maps:
            for source in json.loads(path.read_text(encoding="utf-8")).get("sources", []):
                match = SOURCEMAP_PKG.search(str(source).replace("\\", "/"))
                if match:
                    out.add((match["name"], match["dir"]))
    return out


def version_from_store_dir(name: str, dirname: str) -> str:
    """«@vue+shared@3.5.42» یا «pinia@3.0.4_typescript@5.9.3_vue@3.5.42…» ← نسخه."""
    prefix = name.replace("/", "+") + "@"
    if not dirname.startswith(prefix):
        raise SbomError(f"store dir {dirname!r} does not belong to {name!r}")
    return dirname[len(prefix) :].split("_", 1)[0]


def sri_to_hash(integrity: str) -> tuple[str, str] | None:
    algo, _, b64 = integrity.partition("-")
    names = {"sha512": "SHA-512", "sha384": "SHA-384", "sha256": "SHA-256", "sha1": "SHA-1"}
    if algo not in names or not b64:
        return None
    return names[algo], base64.b64decode(b64).hex()


def build_bom(
    *,
    root_name: str,
    root_version: str,
    artifact: str,
    scopes: Sequence[str],
    pkgs: Sequence[PkgInfo],
    timestamp: datetime,
) -> dict[str, Any]:
    """BOM به شکل dict (CycloneDX 1.6 JSON)؛ اعتبارسنجی با طرح رسمی در validate()."""
    included = {p.pid for p in pkgs}
    components: list[dict[str, Any]] = []
    for info in sorted(pkgs, key=lambda p: p.pid):
        comp: dict[str, Any] = {
            "type": "library",
            "bom-ref": info.pid.purl,
            "name": info.pid.name,
            "version": info.pid.version,
            "purl": info.pid.purl,
        }
        if info.license:
            comp["licenses"] = [license_entry(info.license)]
        if info.integrity and (h := sri_to_hash(info.integrity)):
            comp["hashes"] = [{"alg": h[0], "content": h[1]}]
        props = []
        if info.platform_specific and not info.installed:
            props.append({"name": "hk:platform-optional", "value": "true"})
        if info.shipped_reasons:
            props.append({"name": "hk:shipped-because", "value": ",".join(sorted(info.shipped_reasons))})
        if props:
            comp["properties"] = props
        components.append(comp)
    dependencies = [
        {"ref": info.pid.purl, "dependsOn": sorted(d.purl for d in info.deps if d in included)}
        for info in sorted(pkgs, key=lambda p: p.pid)
    ]
    payload = json.dumps([c["purl"] for c in components] + list(scopes) + [artifact], sort_keys=True)
    serial = uuid.UUID(hashlib.sha256(payload.encode()).hexdigest()[:32], version=5)
    return {
        "$schema": "http://cyclonedx.org/schema/bom-1.6.schema.json",
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "serialNumber": f"urn:uuid:{serial}",
        "version": 1,
        "metadata": {
            "timestamp": timestamp.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "tools": {"components": [{"type": "application", "name": "hk-sbom-pnpm", "version": "1"}]},
            "component": {
                "type": "application",
                "bom-ref": f"hk:{artifact}",
                "name": root_name,
                "version": root_version,
            },
            "properties": [
                {"name": "hk:artifact", "value": artifact},
                {"name": "hk:scopes", "value": ",".join(scopes)},
            ],
        },
        "components": components,
        "dependencies": dependencies,
    }


def license_entry(text: str) -> dict[str, Any]:
    """شناسهٔ معتبر SPDX ← id؛ عبارت معتبر ← expression؛ هر چیز دیگر ← name (دروازه آن را ناشناخته می‌داند)."""
    if fixed := fixup_id(text):
        return {"license": {"id": fixed}}
    if is_expression(text):
        return {"expression": text}
    return {"license": {"name": text}}


def validate(bom: Mapping[str, Any]) -> None:
    error = JsonStrictValidator(SchemaVersion.V1_6).validate_str(json.dumps(bom))
    if error is not None:
        raise SbomError(f"generated SBOM fails CycloneDX 1.6 schema: {error}")


def run(args: argparse.Namespace) -> int:
    lock = Lock(args.lockfile)
    policy = tomllib.loads(args.policy.read_text(encoding="utf-8"))
    extra_names = {str(e["package"]) for e in policy.get("shipped_extra", {}).get("npm", [])}
    installed = index_installed(args.node_modules)

    everything = lock.all_reachable()
    shipped: set[PkgId] = set()
    for pid in lock.prod_closure(args.app):
        lock.infos[pid].shipped_reasons.add("prod-dependency")
        shipped.add(pid)
    for name, dirname in sourcemap_packages(args.sourcemaps):
        pid = PkgId(name, version_from_store_dir(name, dirname))
        if pid not in lock.infos:
            raise SbomError(f"sourcemap references {pid.key}, which is not in the lockfile")
        lock.infos[pid].shipped_reasons.add("bundled (sourcemap)")
        shipped.add(pid)
    for pid in everything:
        if pid.name in extra_names:
            lock.infos[pid].shipped_reasons.add("shipped_extra")
            shipped.add(pid)
    missing_extra = extra_names - {p.name for p in everything}
    if missing_extra:
        raise SbomError(f"[shipped_extra].npm names not in the lockfile: {sorted(missing_extra)}")

    # بستهٔ ویژهٔ سکوی دیگر و هرچه فقط از راه آن لازم است (مثل وابستگی‌های binding نوع wasm32)
    other_platform = frozenset(p for p in everything if lock.infos[p].platform_specific and p not in installed)
    needed_here = lock.all_reachable(skip=other_platform)
    problems: list[str] = []
    for pid in everything:
        info = lock.infos[pid]
        if pid in installed:
            info.installed = True
            info.license = installed[pid]
        elif pid in needed_here:
            problems.append(f"{pid.key} is in the lockfile but not installed (run pnpm install --frozen-lockfile)")
        else:
            info.platform_specific = True
    if problems:
        raise SbomError("; ".join(sorted(problems)[:10]))

    root = json.loads((args.lockfile.parent / "package.json").read_text(encoding="utf-8"))
    epoch = os.environ.get("SOURCE_DATE_EPOCH")
    stamp = datetime.fromtimestamp(int(epoch), UTC) if epoch else datetime.now(UTC)
    outputs = (
        (args.shipped_out, args.shipped_artifact, args.shipped_scopes, sorted(shipped)),
        (args.build_out, args.build_artifact, args.build_scopes, sorted(everything - shipped)),
    )
    for out, artifact, scopes, pids in outputs:
        bom = build_bom(
            root_name=str(root.get("name", "frontend")),
            root_version=str(root.get("version", "0")),
            artifact=artifact,
            scopes=[s.strip() for s in scopes.split(",") if s.strip()],
            pkgs=[lock.infos[p] for p in pids],
            timestamp=stamp,
        )
        validate(bom)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(bom, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"sbom-pnpm: {out}: {len(pids)} components ({artifact}; scopes {scopes})")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CycloneDX 1.6 SBOMs for the pnpm workspace")
    parser.add_argument("--lockfile", type=Path, required=True)
    parser.add_argument("--node-modules", type=Path, required=True)
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--app", action="append", required=True, help="importer whose prod closure is shipped")
    parser.add_argument("--sourcemaps", type=Path, action="append", default=[], help="dir with *.map of a build")
    parser.add_argument("--shipped-out", type=Path, required=True)
    parser.add_argument("--shipped-artifact", default="web-assets")
    parser.add_argument("--shipped-scopes", default="web-assets,onprem-bundle")
    parser.add_argument("--build-out", type=Path, required=True)
    parser.add_argument("--build-artifact", default="frontend-build")
    parser.add_argument("--build-scopes", default="ci-tools,test")
    args = parser.parse_args(argv)
    try:
        return run(args)
    except (SbomError, OSError, yaml.YAMLError, tomllib.TOMLDecodeError) as exc:
        print(f"sbom-pnpm: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
