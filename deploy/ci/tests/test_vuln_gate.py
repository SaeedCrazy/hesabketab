"""دروازهٔ آسیب‌پذیری (deploy/ci/vuln_gate.py): High/Critical با اصلاح، waiver سی‌روزه، نام مستعار و انقضا."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

import vuln_gate as vg

CI_DIR = Path(__file__).resolve().parents[1]
TODAY = dt.date(2026, 11, 28)


def vuln(vid: str, severity: str, fixed: str | None, package: str = "starlette") -> dict[str, Any]:
    events: list[dict[str, str]] = [{"introduced": "0"}]
    if fixed:
        events.append({"fixed": fixed})
    return {
        "id": vid,
        "summary": f"{vid} summary",
        "database_specific": {"severity": severity},
        "affected": [{"package": {"name": package, "ecosystem": "PyPI"}, "ranges": [{"events": events}]}],
    }


def report(*packages: dict[str, Any]) -> dict[str, Any]:
    return {"results": [{"source": {"path": "backend/uv.lock"}, "packages": list(packages)}]}


def package(name: str, version: str, vulns: list[dict[str, Any]], groups: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "package": {"name": name, "version": version, "ecosystem": "PyPI"},
        "vulnerabilities": vulns,
        "groups": groups,
    }


HIGH_WITH_FIX = package(
    "starlette",
    "1.2.1",
    [vuln("GHSA-82w8-qh3p-5jfq", "HIGH", "1.3.1"), vuln("PYSEC-2026-249", "", "1.3.1")],
    [{"ids": ["GHSA-82w8-qh3p-5jfq", "PYSEC-2026-249"], "aliases": ["CVE-2026-54283"], "max_severity": "7.5"}],
)
MODERATE = package(
    "mako", "1.3.12", [vuln("GHSA-5639", "MODERATE", "1.4.2", "mako")], [{"ids": ["GHSA-5639"], "max_severity": "6.5"}]
)
HIGH_NO_FIX = package(
    "nofix", "1.0", [vuln("GHSA-nofx", "HIGH", None, "nofix")], [{"ids": ["GHSA-nofx"], "max_severity": "8.0"}]
)


def waivers_file(tmp_path: Path, body: str = "") -> Path:
    path = tmp_path / "w.toml"
    path.write_text('format = "hk-vuln-waivers/1"\nmax_days = 30\n' + body, encoding="utf-8")
    return path


def waiver(wid: str = "CVE-2026-54283", *, granted: str = "2026-11-28", expires: str = "2026-12-28", **kw: str) -> str:
    extra = "".join(f'{k} = "{v}"\n' for k, v in kw.items())
    return (
        f'[[waiver]]\nid = "{wid}"\npackage = "starlette"\necosystem = "PyPI"\nversions = ["1.2.1"]\n'
        f'reason = "no form endpoints yet"\ngranted = {granted}\nexpires = {expires}\napproved_by = "ci"\n{extra}'
    )


def gate(tmp_path: Path, rep: Any, waivers: str = "", today: dt.date = TODAY) -> int:
    path = tmp_path / "osv.json"
    path.write_text(json.dumps(rep), encoding="utf-8")
    return vg.main(["--waivers", str(waivers_file(tmp_path, waivers)), "--today", today.isoformat(), str(path)])


def test_parse_groups_aliases_and_fix() -> None:
    (finding,) = vg.parse_osv(report(HIGH_WITH_FIX))
    assert finding.ids == ("CVE-2026-54283", "GHSA-82w8-qh3p-5jfq", "PYSEC-2026-249")
    assert finding.severity == "HIGH"
    assert finding.score == 7.5
    assert finding.fixed == ("1.3.1",)
    assert finding.blocking


def test_only_high_or_critical_with_fix_blocks() -> None:
    findings = vg.parse_osv(report(HIGH_WITH_FIX, MODERATE, HIGH_NO_FIX))
    assert [f.package for f in findings if f.blocking] == ["starlette"]


def test_high_with_fix_fails_without_waiver(tmp_path: Path) -> None:
    assert gate(tmp_path, report(HIGH_WITH_FIX)) == 1
    assert gate(tmp_path, report(MODERATE, HIGH_NO_FIX)) == 0


def test_malicious_package_blocks_without_severity_or_fix(tmp_path: Path) -> None:
    by_id = package("evil", "1.0", [vuln("MAL-2026-1", "", None, "evil")], [{"ids": ["MAL-2026-1"]}])
    by_alias = package(
        "evil", "1.0", [vuln("GHSA-mal1", "LOW", None, "evil")], [{"ids": ["GHSA-mal1"], "aliases": ["MAL-2026-2"]}]
    )
    assert gate(tmp_path, report(by_id)) == 1
    assert gate(tmp_path, report(by_alias)) == 1


def test_malicious_package_cannot_be_waived(tmp_path: Path) -> None:
    mal = package("starlette", "1.2.1", [vuln("MAL-2026-1", "", "1.3.1")], [{"ids": ["MAL-2026-1"]}])
    assert gate(tmp_path, report(mal), waiver("MAL-2026-1")) == 1


def test_unknown_severity_with_fix_blocks_until_waived(tmp_path: Path) -> None:
    unknown = package(
        "starlette", "1.2.1", [vuln("PYSEC-2026-1", "", "1.3.1")], [{"ids": ["PYSEC-2026-1"], "max_severity": ""}]
    )
    assert gate(tmp_path, report(unknown)) == 1
    assert gate(tmp_path, report(unknown), waiver("PYSEC-2026-1")) == 0
    no_fix = package("starlette", "1.2.1", [vuln("PYSEC-2026-1", "", None)], [{"ids": ["PYSEC-2026-1"]}])
    assert gate(tmp_path, report(no_fix)) == 0
    # شدت معلومِ پایین‌تر از High با برچسب ناشناختهٔ پایگاه، ناشناخته نیست
    scored = package(
        "starlette", "1.2.1", [vuln("PYSEC-2026-1", "", "1.3.1")], [{"ids": ["PYSEC-2026-1"], "max_severity": "5.3"}]
    )
    assert gate(tmp_path, report(scored)) == 0


@pytest.mark.parametrize("broken", [{}, {"results": None}, {"error": "database missing"}, []])
def test_report_without_results_is_exit_2(tmp_path: Path, broken: Any) -> None:
    assert gate(tmp_path, broken) == 2
    assert gate(tmp_path, {"results": []}) == 0


def test_waiver_by_alias_passes(tmp_path: Path) -> None:
    assert gate(tmp_path, report(HIGH_WITH_FIX), waiver("CVE-2026-54283")) == 0
    assert gate(tmp_path, report(HIGH_WITH_FIX), waiver("GHSA-82w8-qh3p-5jfq")) == 0


def test_waiver_for_other_version_does_not_cover(tmp_path: Path) -> None:
    other = waiver().replace('versions = ["1.2.1"]', 'versions = ["1.2.0"]')
    assert gate(tmp_path, report(HIGH_WITH_FIX), other) == 1


def test_expired_waiver_fails(tmp_path: Path) -> None:
    assert gate(tmp_path, report(HIGH_WITH_FIX), waiver(), today=dt.date(2026, 12, 29)) == 1


def test_waiver_longer_than_thirty_days_fails(tmp_path: Path) -> None:
    assert gate(tmp_path, report(HIGH_WITH_FIX), waiver(expires="2027-01-15")) == 1


def test_waiver_granted_in_future_fails(tmp_path: Path) -> None:
    assert gate(tmp_path, report(HIGH_WITH_FIX), waiver(granted="2026-12-01", expires="2026-12-20")) == 1


def test_malformed_waiver_file_is_exit_2(tmp_path: Path) -> None:
    assert gate(tmp_path, report(), waiver(note="x")) == 2  # کلید ناشناخته
    assert gate(tmp_path, report(), waiver().replace('approved_by = "ci"\n', "")) == 2
    bad_format = tmp_path / "bad.toml"
    bad_format.write_text('format = "other"\n', encoding="utf-8")
    assert vg.main(["--waivers", str(bad_format), "--check-waivers-only"]) == 2


@pytest.mark.parametrize("max_days", ["0", "31"])
def test_max_days_is_bounded_by_design(tmp_path: Path, max_days: str) -> None:
    path = tmp_path / "w.toml"
    path.write_text(f'format = "hk-vuln-waivers/1"\nmax_days = {max_days}\n', encoding="utf-8")
    assert vg.main(["--waivers", str(path), "--check-waivers-only"]) == 2


def test_repository_waiver_file_is_valid_on_its_grant_date() -> None:
    assert (
        vg.main(["--waivers", str(CI_DIR / "vuln-waivers.toml"), "--check-waivers-only", "--today", "2026-11-28"]) == 0
    )
    waivers, errors = vg.load_waivers(CI_DIR / "vuln-waivers.toml", TODAY)
    assert errors == []
    assert all((w.expires - w.granted).days <= 30 for w in waivers)
