"""زیرمجموعه‌سازی و راستی‌آزمایی فونت Vazirmatn (۰۱ §۵-۲۳-۹ و §۵-۲۳-۱۱؛ spike R-09، ADR 0006).

منبع: بستهٔ npm `vazirmatn@33.0.3` (پین در pnpm-lock.yaml با integrity) ← فقط ۴ وزن 400، 500، 700 و 800، با
زیرمجموعهٔ عربی، فارسی و لاتین پایه و **همهٔ** ویژگی‌های چیدمان (از جمله tnum). خروجی در src/fonts/ commit
می‌شود و src/fonts/fonts.lock.json منبع و خروجی را با sha256 ثبت می‌کند. مجوز OFL-1.1 بی «نام رزروشده» است،
پس زیرمجموعه با همان نام مجاز است.

    pnpm --filter @hk/ui fonts:subset   # بازسازی خروجی‌ها و manifest
    pnpm --filter @hk/ui fonts:verify   # بازسازی در پوشهٔ موقت، برابری بایت‌به‌بایت، tnum و پوشش نویسه
"""

from __future__ import annotations

import hashlib
import io
import json
import sys
import tempfile
from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont

ROOT = Path(__file__).resolve().parent.parent
SOURCE_DIR = ROOT / "node_modules" / "vazirmatn" / "fonts" / "webfonts"
OUT_DIR = ROOT / "src" / "fonts"
MANIFEST = OUT_DIR / "fonts.lock.json"
WEIGHTS = {400: "Regular", 500: "Medium", 700: "Bold", 800: "ExtraBold"}
UNICODES = (
    "U+0020-007E,U+00A0,U+00AB,U+00BB,U+00D7,U+00F7,U+0600-06FF,U+200C-200F,U+2010-2014,"
    "U+2018-201D,U+2022,U+2026,U+2066-2069,U+2212,U+FDFC"
)
REQUIRED = (
    [*range(0x30, 0x3A), *range(0x6F0, 0x6FA), *range(0x660, 0x66A), 0x66B, 0x66C, 0x200C, 0x2212, 0x0020]
    + [ord(c) for c in "ابپتثجچحخدذرزژسشصضطظعغفقکگلمنوهیآأؤئءۀ"]
)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def subset_one(src: Path, dst: Path) -> None:
    options = subset.Options()
    options.layout_features = ["*"]
    options.flavor = "woff2"
    options.name_IDs = ["*"]
    options.name_languages = ["*"]
    options.notdef_outline = True
    font = subset.load_font(str(src), options)
    font.recalcTimestamp = False  # head.modified منبع حفظ شود تا خروجی بازتولیدپذیر بماند
    subsetter = subset.Subsetter(options)
    subsetter.populate(unicodes=subset.parse_unicodes(UNICODES))
    subsetter.subset(font)
    subset.save_font(font, str(dst), options)


def build(out_dir: Path) -> dict:
    files = []
    for weight, name in WEIGHTS.items():
        src = SOURCE_DIR / f"Vazirmatn-{name}.woff2"
        dst = out_dir / f"Vazirmatn-{name}.subset.woff2"
        subset_one(src, dst)
        files.append(
            {
                "weight": weight,
                "file": dst.name,
                "source": f"vazirmatn/fonts/webfonts/{src.name}",
                "sourceSha256": sha256(src),
                "sha256": sha256(dst),
                "bytes": dst.stat().st_size,
            }
        )
    return {
        "font": "Vazirmatn",
        "package": "vazirmatn@33.0.3",
        "license": "OFL-1.1 (no Reserved Font Name)",
        "tool": "fonttools 4.60.1 + brotli 1.2.1 + uharfbuzz 0.51.1 (repacker)",
        "unicodes": UNICODES,
        "layoutFeatures": "*",
        "files": files,
        "totalBytes": sum(f["bytes"] for f in files),
    }


def tnum_report(path: Path) -> dict:
    import uharfbuzz as hb  # فقط در verify

    tt = TTFont(str(path))
    tt.flavor = None
    buf = io.BytesIO()
    tt.save(buf)
    font = hb.Font(hb.Face(buf.getvalue()))

    def advances(text: str, features: dict) -> list[int]:
        b = hb.Buffer()
        b.add_str(text)
        b.guess_segment_properties()
        hb.shape(font, b, features)
        return [p.x_advance for p in b.glyph_positions]

    gsub = {fr.FeatureTag for fr in tt["GSUB"].table.FeatureList.FeatureRecord}
    cmap = tt.getBestCmap()
    result = {"gsubHasTnum": "tnum" in gsub, "missing": [hex(c) for c in REQUIRED if c not in cmap]}
    for label, text in (("persian", "۰۱۲۳۴۵۶۷۸۹"), ("arabicIndic", "٠١٢٣٤٥٦٧٨٩"), ("latin", "0123456789")):
        result[label] = {
            "defaultWidths": sorted(set(advances(text, {}))),
            "tnumWidths": sorted(set(advances(text, {"tnum": True}))),
        }
    return result


def main() -> int:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "verify"
    if cmd == "subset":
        manifest = build(OUT_DIR)
        MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(manifest, ensure_ascii=False, indent=2))
        return 0
    if cmd == "verify":
        expected = json.loads(MANIFEST.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmp:
            rebuilt = build(Path(tmp))
        ok = rebuilt["files"] == expected["files"]
        report = {"reproducible": ok, "fonts": {}}
        for f in expected["files"]:
            report["fonts"][f["file"]] = {"committedSha256Matches": sha256(OUT_DIR / f["file"]) == f["sha256"]}
            report["fonts"][f["file"]].update(tnum_report(OUT_DIR / f["file"]))
        for name in ("Regular", "ExtraBold"):
            report["fonts"][f"source:{name}"] = tnum_report(SOURCE_DIR / f"Vazirmatn-{name}.woff2")
        print(json.dumps(report, ensure_ascii=False, indent=2))
        good = ok and all(
            v.get("committedSha256Matches", True)
            and v["gsubHasTnum"]
            and not v["missing"]
            and len(v["persian"]["tnumWidths"]) == 1
            and len(v["arabicIndic"]["tnumWidths"]) == 1
            and len(v["latin"]["tnumWidths"]) == 1
            for v in report["fonts"].values()
        )
        return 0 if good else 1
    print(f"unknown command {cmd}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
