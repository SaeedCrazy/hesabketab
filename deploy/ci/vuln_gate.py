"""دروازهٔ آسیب‌پذیری (۰۱ §۵-۱۵-۳؛ job «vuln-scan» در §۵-۱۶؛ ADR 0008 §۶).

ورودی: خروجی JSON از `osv-scanner scan source --format json` و `vuln-waivers.toml`. قاعده: هر یافتهٔ Critical یا High
(CVSS ≥ ۷ یا برچسب پایگاه HIGH/CRITICAL) که نسخهٔ اصلاح‌شده دارد شکست است، مگر waiver معتبر (همان شناسه یا یکی از
نام‌های مستعار، همان بسته و اکوسیستم، نسخهٔ پوشش‌داده‌شده، تاریخ امروز ≤ انقضا). یافته‌ای که شدتش معلوم نیست (نه CVSS
و نه برچسب شناخته) و اصلاح دارد مثل High است. بستهٔ مخرب (`MAL-*`) همیشه شکست است، حتی بی اصلاح، و waiver نمی‌پذیرد.
waiver بی‌استفاده هشدار است و waiver منقضی یا با بازهٔ بیش از `max_days` شکست. کد خروج: ۰ سبز، ۱ شکست، ۲ ورودی
نامعتبر (از جمله گزارشی که کلید `results` ندارد: خروجی osv-scanner نیست).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SEVERITY_RANK = {"LOW": 1, "MODERATE": 2, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}
WAIVER_KEYS = {"id", "package", "ecosystem", "versions", "severity", "reason", "granted", "expires", "approved_by"}


class GateError(ValueError):
    pass


@dataclass(frozen=True)
class Waiver:
    id: str
    package: str
    ecosystem: str
    versions: frozenset[str]
    reason: str
    granted: dt.date
    expires: dt.date

    def covers(self, ids: Iterable[str], package: str, ecosystem: str, version: str) -> bool:
        return (
            self.id in set(ids)
            and self.package.lower() == package.lower()
            and self.ecosystem.lower() == ecosystem.lower()
            and (not self.versions or version in self.versions)
        )


@dataclass(frozen=True)
class Finding:
    ids: tuple[str, ...]
    package: str
    ecosystem: str
    version: str
    source: str
    severity: str
    score: float | None
    fixed: tuple[str, ...]
    summary: str

    @property
    def malicious(self) -> bool:
        """گزارش بستهٔ مخرب OSV (شناسه یا نام مستعار `MAL-*`)؛ معمولاً نه شدت دارد و نه نسخهٔ اصلاح‌شده."""
        return any(i.upper().startswith("MAL-") for i in self.ids)

    @property
    def blocking(self) -> bool:
        rank = SEVERITY_RANK.get(self.severity, 0)
        unknown = self.score is None and rank == 0
        high = (self.score is not None and self.score >= 7.0) or rank >= 3
        return self.malicious or ((high or unknown) and bool(self.fixed))

    @property
    def label(self) -> str:
        return f"{self.ecosystem}:{self.package}@{self.version} {'/'.join(self.ids)}"


def load_waivers(path: Path, today: dt.date) -> tuple[list[Waiver], list[str]]:
    """waiverها و فهرست خطاهای ساختاری (انقضا، بازهٔ بیش از حد، کلید ناشناخته)."""
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise GateError(f"{path}: {exc}") from exc
    if data.get("format") != "hk-vuln-waivers/1":
        raise GateError(f"{path}: format must be 'hk-vuln-waivers/1'")
    max_days = int(data.get("max_days", 30))
    if not 1 <= max_days <= 30:
        raise GateError(f"{path}: max_days must be between 1 and 30 (01 §5-15-3)")
    waivers: list[Waiver] = []
    errors: list[str] = []
    for i, raw in enumerate(data.get("waiver", [])):
        where = f"waiver[{i}]"
        extra = set(raw) - WAIVER_KEYS
        if extra:
            raise GateError(f"{where}: unknown keys {sorted(extra)}")
        for key in ("id", "package", "ecosystem", "reason", "approved_by"):
            if not isinstance(raw.get(key), str) or not raw[key].strip():
                raise GateError(f"{where}.{key} is required")
        granted, expires = raw.get("granted"), raw.get("expires")
        if not isinstance(granted, dt.date) or not isinstance(expires, dt.date):
            raise GateError(f"{where}: granted and expires must be TOML dates")
        if expires < granted:
            raise GateError(f"{where}: expires before granted")
        name = f"{where} {raw['id']} ({raw['package']})"
        if (expires - granted).days > max_days:
            errors.append(f"{name}: valid for {(expires - granted).days} days, more than {max_days}")
        if granted > today:
            errors.append(f"{name}: granted in the future ({granted})")
        if expires < today:
            errors.append(f"{name}: expired on {expires}; upgrade or renew deliberately")
        versions = raw.get("versions", [])
        if not isinstance(versions, list) or not all(isinstance(v, str) for v in versions):
            raise GateError(f"{where}.versions must be a list of strings")
        waivers.append(
            Waiver(raw["id"], raw["package"], raw["ecosystem"], frozenset(versions), raw["reason"], granted, expires)
        )
    return waivers, errors


def _score(text: object) -> float | None:
    try:
        return float(str(text))
    except ValueError:
        return None


def _fixed_versions(vuln: Mapping[str, Any], package: str) -> set[str]:
    fixed: set[str] = set()
    for affected in vuln.get("affected", []) or []:
        name = (affected.get("package") or {}).get("name", package)
        if str(name).lower() != package.lower():
            continue
        for rng in affected.get("ranges", []) or []:
            fixed.update(str(ev["fixed"]) for ev in rng.get("events", []) or [] if "fixed" in ev)
    return fixed


def parse_osv(report: Any) -> list[Finding]:
    """یک یافته برای هر گروه OSV (شناسه‌های هم‌ارز یک آسیب‌پذیری) در هر بسته."""
    if not isinstance(report, Mapping) or not isinstance(report.get("results"), list):
        raise GateError("not an osv-scanner report: key 'results' (list) is missing")
    findings: list[Finding] = []
    for result in report["results"]:
        source = str((result.get("source") or {}).get("path", ""))
        for pkg in result.get("packages", []) or []:
            meta = pkg.get("package") or {}
            name, version, eco = str(meta.get("name")), str(meta.get("version")), str(meta.get("ecosystem"))
            vulns = {str(v["id"]): v for v in pkg.get("vulnerabilities", []) or []}
            groups = pkg.get("groups") or [{"ids": [vid]} for vid in vulns]
            for group in groups:
                ids = [str(i) for i in group.get("ids", [])]
                aliases = [str(a) for a in group.get("aliases", []) or []]
                members = [vulns[i] for i in ids if i in vulns]
                labels = [str((v.get("database_specific") or {}).get("severity", "")).upper() for v in members]
                severity = max(labels, key=lambda s: SEVERITY_RANK.get(s, 0), default="")
                fixed: set[str] = set()
                for v in members:
                    fixed |= _fixed_versions(v, name)
                summary = next((str(v.get("summary")) for v in members if v.get("summary")), "")
                findings.append(
                    Finding(
                        ids=tuple(sorted(set(ids) | set(aliases))),
                        package=name,
                        ecosystem=eco,
                        version=version,
                        source=source,
                        severity=severity or "UNKNOWN",
                        score=_score(group.get("max_severity", "")),
                        fixed=tuple(sorted(fixed)),
                        summary=summary,
                    )
                )
    return findings


def gate(findings: Sequence[Finding], waivers: Sequence[Waiver]) -> tuple[list[Finding], list[str], set[int]]:
    """(یافته‌های شکست‌دهنده، یادداشت‌ها، شمارهٔ waiverهای به‌کاررفته)."""
    failing: list[Finding] = []
    notes: list[str] = []
    used: set[int] = set()
    for f in findings:
        if not f.blocking:
            continue
        hit = next((i for i, w in enumerate(waivers) if w.covers(f.ids, f.package, f.ecosystem, f.version)), None)
        if hit is None or f.malicious:
            failing.append(f)
        else:
            used.add(hit)
            notes.append(f"waived until {waivers[hit].expires}: {f.label}")
    return failing, notes, used


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="fail on High/Critical vulnerabilities with a fix, unless waived")
    parser.add_argument("--waivers", type=Path, required=True)
    parser.add_argument("--today", type=dt.date.fromisoformat, default=None, help="override date (tests)")
    parser.add_argument("--summary", type=Path)
    parser.add_argument("--check-waivers-only", action="store_true", help="validate the waiver file and exit")
    parser.add_argument("report", type=Path, nargs="?")
    args = parser.parse_args(argv)
    today = args.today or dt.datetime.now(dt.UTC).date()
    try:
        waivers, errors = load_waivers(args.waivers, today)
        if args.check_waivers_only:
            for e in errors:
                print(f"vuln-gate: {e}", file=sys.stderr)
            print(f"vuln-gate: {len(waivers)} waivers, {len(errors)} problems")
            return 1 if errors else 0
        if args.report is None:
            raise GateError("osv-scanner JSON report path is required")
        findings = parse_osv(json.loads(args.report.read_text(encoding="utf-8")))
    except (GateError, OSError, json.JSONDecodeError) as exc:
        print(f"vuln-gate: {exc}", file=sys.stderr)
        return 2
    failing, notes, used = gate(findings, waivers)
    unused = [w for i, w in enumerate(waivers) if i not in used]
    lines = [
        "### Vulnerability gate",
        "",
        f"findings: {len(findings)}; blocking (High/Critical or unknown severity with a fix, malicious packages): "
        f"{sum(1 for f in findings if f.blocking)}; failing after waivers: {len(failing)}",
        "",
    ]
    lines += [
        f"- FAIL {f.label} [{'MALICIOUS' if f.malicious else f.severity} {f.score or ''}] "
        f"fixed in {', '.join(f.fixed) or 'no version: remove the package'} — {f.summary}"
        for f in failing
    ]
    lines += [f"- {n}" for n in notes]
    lines += [f"- warning: waiver {w.id} ({w.package}) matched nothing; remove it" for w in unused]
    lines += [f"- ERROR {e}" for e in errors]
    lines += [f"- info {f.label} [{f.severity} {f.score or ''}] (not blocking)" for f in findings if not f.blocking]
    text = "\n".join(lines) + "\n"
    if args.summary:
        args.summary.parent.mkdir(parents=True, exist_ok=True)
        args.summary.write_text(text, encoding="utf-8")
    sys.stdout.write(text)
    ok = not failing and not errors
    print(f"vuln-gate: {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
