"""برچسب و تجمیع SBOMهای CycloneDX (۰۱ §۵-۱۵-۳؛ ADR 0008 §۵).

- `tag`: کلیدهای `hk:artifact` و `hk:scopes` را در `metadata.properties` می‌نشاند (دروازهٔ مجوز scope را از همین‌جا
  می‌خواند) و با `--exclude` هر جزئی را که purl آن در SBOM دیگری هست کنار می‌گذارد (مثلاً گروه dev منهای وابستگی‌های
  زمان اجرا)؛ با `SOURCE_DATE_EPOCH` زمان و شمارهٔ سریال تکرارپذیر می‌شوند.
- `merge`: SBOM تجمیعی یک نسخه (همهٔ اجزا با purl یکتا، هر کدام با scopeهای SBOM مبدأ در خاصیت `hk:scopes`).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import uuid
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cyclonedx.schema import SchemaVersion
from cyclonedx.validation.json import JsonStrictValidator


def _load(path: Path) -> dict[str, Any]:
    bom: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    if bom.get("bomFormat") != "CycloneDX":
        raise ValueError(f"{path}: not a CycloneDX BOM")
    return bom


def _purls(bom: dict[str, Any]) -> set[str]:
    return {str(c["purl"]) for c in bom.get("components", []) if c.get("purl")}


def validate(bom: dict[str, Any], where: Path) -> None:
    """طرح رسمی CycloneDX 1.6 (سخت‌گیر)؛ SBOM نامعتبر هرگز نوشته نمی‌شود."""
    error = JsonStrictValidator(SchemaVersion.V1_6).validate_str(json.dumps(bom))
    if error is not None:
        raise ValueError(f"{where}: fails the CycloneDX 1.6 schema: {error}")


def _set_prop(props: list[dict[str, str]], name: str, value: str) -> None:
    props[:] = [p for p in props if p.get("name") != name]
    props.append({"name": name, "value": value})


def _stamp(bom: dict[str, Any], seed: Iterable[str]) -> None:
    epoch = os.environ.get("SOURCE_DATE_EPOCH")
    if not epoch:
        return
    bom["metadata"]["timestamp"] = datetime.fromtimestamp(int(epoch), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    digest = hashlib.sha256("\n".join(sorted(seed)).encode()).hexdigest()[:32]
    bom["serialNumber"] = f"urn:uuid:{uuid.UUID(digest, version=5)}"


def tag(src: Path, dst: Path, artifact: str, scopes: str, exclude: Sequence[Path]) -> int:
    bom = _load(src)
    drop: set[str] = set()
    for other in exclude:
        drop |= _purls(_load(other))
    before = len(bom.get("components", []))
    kept = [c for c in bom.get("components", []) if c.get("purl") not in drop]
    bom["components"] = kept
    kept_refs = {c.get("bom-ref") for c in kept} | {bom.get("metadata", {}).get("component", {}).get("bom-ref")}
    if "dependencies" in bom:
        bom["dependencies"] = [
            {**d, "dependsOn": [r for r in d.get("dependsOn", []) if r in kept_refs]}
            for d in bom["dependencies"]
            if d.get("ref") in kept_refs
        ]
    meta = bom.setdefault("metadata", {})
    props = meta.setdefault("properties", [])
    _set_prop(props, "hk:artifact", artifact)
    _set_prop(props, "hk:scopes", scopes)
    _stamp(bom, [artifact, scopes, *(str(c.get("purl")) for c in kept)])
    validate(bom, dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(json.dumps(bom, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"sbom-meta: {dst}: {len(kept)} components ({before - len(kept)} excluded; {artifact}; scopes {scopes})")
    return 0


def merge(sources: Sequence[Path], dst: Path, name: str, version: str) -> int:
    components: dict[str, dict[str, Any]] = {}
    for path in sources:
        bom = _load(path)
        scopes = next(
            (p["value"] for p in bom.get("metadata", {}).get("properties", []) if p.get("name") == "hk:scopes"), ""
        )
        for comp in bom.get("components", []):
            key = str(comp.get("purl") or comp.get("bom-ref"))
            entry = components.setdefault(key, {**comp, "properties": list(comp.get("properties", []))})
            current = next((p for p in entry["properties"] if p.get("name") == "hk:scopes"), None)
            merged = sorted({*(current["value"].split(",") if current else []), *scopes.split(",")} - {""})
            _set_prop(entry["properties"], "hk:scopes", ",".join(merged))
    out = {
        "$schema": "http://cyclonedx.org/schema/bom-1.6.schema.json",
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "version": 1,
        "metadata": {
            "timestamp": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "component": {"type": "application", "bom-ref": f"hk:{name}", "name": name, "version": version},
            "properties": [
                {"name": "hk:artifact", "value": "aggregate"},
                {"name": "hk:sources", "value": ",".join(p.name for p in sources)},
            ],
        },
        "components": [components[k] for k in sorted(components)],
    }
    _stamp(out, components)
    out.setdefault("serialNumber", f"urn:uuid:{uuid.uuid4()}")
    validate(out, dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"sbom-meta: {dst}: {len(components)} unique components from {len(sources)} SBOMs")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="tag or merge CycloneDX SBOMs")
    sub = parser.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("tag")
    t.add_argument("src", type=Path)
    t.add_argument("dst", type=Path)
    t.add_argument("--artifact", required=True)
    t.add_argument("--scopes", required=True)
    t.add_argument("--exclude", type=Path, action="append", default=[])
    m = sub.add_parser("merge")
    m.add_argument("dst", type=Path)
    m.add_argument("sources", type=Path, nargs="+")
    m.add_argument("--name", default="hesabketab")
    m.add_argument("--version", default="0")
    args = parser.parse_args(argv)
    try:
        if args.cmd == "tag":
            return tag(args.src, args.dst, args.artifact, args.scopes, args.exclude)
        return merge(args.sources, args.dst, args.name, args.version)
    except (OSError, ValueError, KeyError) as exc:
        print(f"sbom-meta: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
