"""دروازهٔ مجوز (deploy/ci/license_gate.py): عبارت SPDX، ترتیب حکم، scope و رفتار CLI (ADR 0008 §۴)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import license_gate as lg

CI_DIR = Path(__file__).resolve().parents[1]
REAL_POLICY = CI_DIR / "license-policy.toml"

MINI_POLICY = """
[scopes]
shipped = ["backend-image", "web-assets", "agent"]
build_only = ["test"]
internal_ops = ["grafana"]
[allow]
licenses = ["MIT", "Apache-2.0", "BSD-3-Clause", "ISC"]
[review]
licenses = ["LGPL-3.0-only"]
[deny]
licenses = ["GPL-*", "AGPL-*", "SSPL-*"]
unknown = "deny"
[[exceptions]]
package = "psycopg"
license = "LGPL-3.0-only"
scopes = ["backend-image"]
reason = "dynamic import"
[[exceptions]]
package = "pyinstaller"
license = "GPL-2.0-or-later WITH Bootloader-exception"
scopes = ["agent"]
reason = "bootloader exception"
[[clarifications]]
ecosystem = "pypi"
package = "vague"
version = "1.0"
license = "BSD-3-Clause"
reason = "LICENSE file is BSD-3-Clause"
[internal_ops_allow]
licenses = ["AGPL-3.0-only"]
"""


@pytest.fixture
def policy(tmp_path: Path) -> lg.Policy:
    path = tmp_path / "policy.toml"
    path.write_text(MINI_POLICY, encoding="utf-8")
    return lg.load_policy(path)


def comp(name: str, *declared: str, ecosystem: str = "pypi", version: str = "1.0", **kw: Any) -> lg.Component:
    return lg.Component(
        name=name,
        version=version,
        ecosystem=ecosystem,
        purl=f"pkg:{ecosystem}/{name}@{version}",
        declared=declared,
        scopes=kw.get("scopes", ("backend-image",)),
        optional_platform=kw.get("optional_platform", False),
    )


def verdict(policy: lg.Policy, component: lg.Component, scope: str) -> lg.Verdict:
    expr, _ = lg.component_expression(component, policy)
    assert expr is not None
    return lg.evaluate(expr, component, scope, policy)[0]


# ---------------------------------------------------------------- عبارت SPDX
@pytest.mark.parametrize(
    ("text", "rendered"),
    [
        ("MIT", "MIT"),
        ("(MIT OR Apache-2.0)", "MIT OR Apache-2.0"),
        ("MIT AND BSD-3-Clause OR ISC", "(MIT AND BSD-3-Clause) OR ISC"),
        ("MIT AND (BSD-3-Clause OR ISC)", "MIT AND (BSD-3-Clause OR ISC)"),
        ("mit or apache-2.0", "mit OR apache-2.0"),
        ("GPL-2.0-or-later WITH Bootloader-exception", "GPL-2.0-or-later WITH Bootloader-exception"),
        ("GPL-2.0+", "GPL-2.0-or-later"),
        ("LGPL-3.0", "LGPL-3.0-only"),
        ("MIT License", "MIT"),
        ("Apache License 2.0", "Apache-2.0"),
        ("LicenseRef-Custom", "LicenseRef-Custom"),
    ],
)
def test_parse_and_render(text: str, rendered: str) -> None:
    assert lg.render(lg.parse_expression(text)) == rendered


@pytest.mark.parametrize("bad", ["", "(MIT", "MIT OR", "AND MIT", "MIT Apache-2.0", "MIT WITH", "MIT )"])
def test_parse_rejects_malformed(bad: str) -> None:
    with pytest.raises(lg.PolicyError):
        lg.parse_expression(bad)


# ---------------------------------------------------------------- ترتیب حکم
def test_allowed_licence(policy: lg.Policy) -> None:
    assert verdict(policy, comp("fastapi", "MIT"), "backend-image") is lg.Verdict.ALLOWED


def test_inv_ops_10_gpl_is_denied_in_shipped_scope(policy: lg.Policy) -> None:
    assert verdict(policy, comp("x", "GPL-3.0-only"), "web-assets") is lg.Verdict.DENIED
    assert verdict(policy, comp("x", "AGPL-3.0-or-later"), "backend-image") is lg.Verdict.DENIED
    assert verdict(policy, comp("x", "SSPL-1.0"), "backend-image") is lg.Verdict.DENIED


def test_gpl_denied_even_in_build_only_scope(policy: lg.Policy) -> None:
    assert verdict(policy, comp("x", "GPL-3.0-only"), "test") is lg.Verdict.DENIED


def test_internal_ops_allow_only_in_internal_ops_scope(policy: lg.Policy) -> None:
    assert verdict(policy, comp("grafana", "AGPL-3.0-only"), "grafana") is lg.Verdict.INTERNAL_OPS
    assert verdict(policy, comp("grafana", "AGPL-3.0-only"), "web-assets") is lg.Verdict.DENIED


def test_exception_is_scoped_and_package_specific(policy: lg.Policy) -> None:
    assert verdict(policy, comp("psycopg", "LGPL-3.0-only"), "backend-image") is lg.Verdict.EXCEPTION
    assert verdict(policy, comp("psycopg", "LGPL-3.0-only"), "test") is lg.Verdict.REVIEW
    assert verdict(policy, comp("other", "LGPL-3.0-only"), "backend-image") is lg.Verdict.REVIEW


def test_exception_overrides_deny_with_exact_with_clause(policy: lg.Policy) -> None:
    gpl_boot = "GPL-2.0-or-later WITH Bootloader-exception"
    assert verdict(policy, comp("pyinstaller", gpl_boot), "agent") is lg.Verdict.EXCEPTION
    assert verdict(policy, comp("pyinstaller", gpl_boot), "backend-image") is lg.Verdict.DENIED
    assert verdict(policy, comp("pyinstaller", "GPL-2.0-or-later"), "agent") is lg.Verdict.DENIED


def test_unknown_licence_is_denied(policy: lg.Policy) -> None:
    assert verdict(policy, comp("x", "CC-BY-4.0"), "test") is lg.Verdict.UNKNOWN
    assert verdict(policy, comp("x", "LicenseRef-Proprietary"), "test") is lg.Verdict.UNKNOWN


def test_or_takes_best_and_and_takes_worst(policy: lg.Policy) -> None:
    assert verdict(policy, comp("x", "MIT OR GPL-3.0-only"), "web-assets") is lg.Verdict.ALLOWED
    assert verdict(policy, comp("x", "MIT AND GPL-3.0-only"), "web-assets") is lg.Verdict.DENIED
    # چند مجوز اعلام‌شدهٔ جدا = AND
    assert verdict(policy, comp("x", "MIT", "GPL-3.0-only"), "web-assets") is lg.Verdict.DENIED


@pytest.mark.parametrize(
    ("classifier", "expected"),
    [
        ("License :: OSI Approved :: GNU General Public License (GPL)", lg.Verdict.DENIED),
        ("License :: OSI Approved :: GNU Affero General Public License", lg.Verdict.DENIED),
        ("License :: OSI Approved :: GNU Library or Lesser General Public License (LGPL)", lg.Verdict.UNKNOWN),
        ("License :: Other/Proprietary License", lg.Verdict.UNKNOWN),
        ("License :: Free for non-commercial use", lg.Verdict.UNKNOWN),
        ("License :: Free To Use But Restricted", lg.Verdict.UNKNOWN),
        ("License :: Some Future Classifier", lg.Verdict.UNKNOWN),
        ("Commercial licence, see vendor", lg.Verdict.UNKNOWN),  # متن آزاد فیلد License
    ],
)
def test_unmapped_or_copyleft_declaration_beside_mit_is_not_ignored(
    policy: lg.Policy, classifier: str, expected: lg.Verdict
) -> None:
    both = comp("sneaky", "MIT", classifier)
    assert verdict(policy, both, "backend-image") is expected
    assert not expected.ok


def test_gate_rejects_mit_with_proprietary_classifier(tmp_path: Path) -> None:
    declared = [{"license": {"id": "MIT"}}, {"license": {"name": "License :: Other/Proprietary License"}}]
    sbom = write_sbom(tmp_path / "x.cdx.json", "backend-image", [lib("sneaky", declared)])
    assert lg.main(["--policy", str(REAL_POLICY), str(sbom)]) == 1


def test_classifiers_map_and_harmless_vague_ones_are_ignored_beside_spdx(policy: lg.Policy) -> None:
    uvloop = comp("uvloop", "MIT", "License :: OSI Approved :: Apache Software License")
    assert verdict(policy, uvloop, "backend-image") is lg.Verdict.ALLOWED
    vague_with_spdx = comp("y", "ISC", "License :: OSI Approved :: BSD License")
    expr, note = lg.component_expression(vague_with_spdx, policy)
    assert expr == lg.Leaf("ISC")
    assert "ignored ambiguous" in note
    gpl_classifier = comp("z", "License :: OSI Approved :: GNU General Public License v3 (GPLv3)")
    assert verdict(policy, gpl_classifier, "test") is lg.Verdict.DENIED


def test_ambiguous_only_is_unknown_unless_clarified(policy: lg.Policy) -> None:
    expr, note = lg.component_expression(comp("bsdish", "License :: OSI Approved :: BSD License"), policy)
    assert expr is None
    assert note.startswith("ambiguous")
    clarified = comp("vague", "License :: OSI Approved :: BSD License", version="1.0")
    assert verdict(policy, clarified, "backend-image") is lg.Verdict.ALLOWED
    # نسخهٔ دیگر همان بسته دوباره بازبینی می‌خواهد
    assert lg.component_expression(comp("vague", "BSD License", version="2.0"), policy)[0] is None


# ---------------------------------------------------------------- اعتبارسنجی سیاست
@pytest.mark.parametrize(
    ("patch", "message"),
    [
        ("[bogus]\nx = 1\n", "unknown top-level keys"),
        ('[[exceptions]]\npackage = "a"\nlicense = "MIT"\nscopes = ["nope"]\nreason = "r"\n', "unknown scope"),
        ('[[exceptions]]\npackage = "a"\nlicense = "MIT"\nscopes = ["test"]\n', "reason is required"),
        ('[[exceptions]]\npackage = "a"\nlicense = "MIT AND ISC"\nscopes = ["test"]\nreason = "r"\n', "single licence"),
    ],
)
def test_invalid_policies_are_rejected(tmp_path: Path, patch: str, message: str) -> None:
    path = tmp_path / "p.toml"
    path.write_text(MINI_POLICY + patch, encoding="utf-8")
    with pytest.raises(lg.PolicyError, match=message):
        lg.load_policy(path)


def test_allow_and_deny_must_not_overlap(tmp_path: Path) -> None:
    path = tmp_path / "p.toml"
    path.write_text(
        MINI_POLICY.replace('licenses = ["MIT", "Apache-2.0"', 'licenses = ["GPL-3.0-only", "MIT", "Apache-2.0"')
    )
    with pytest.raises(lg.PolicyError, match="both allowed"):
        lg.load_policy(path)


def test_repository_policy_matches_design_rules() -> None:
    """سیاست واقعی: متن ۰۱ §۵-۱۵-۲ (GPL، AGPL و SSPL در scope تحویلی ممنوع) با افزوده‌های ثبت‌شده در ADR 0008."""
    policy = lg.load_policy(REAL_POLICY)
    shipped = [s for s, c in policy.scopes.items() if c == "shipped"]
    assert set(shipped) == {"backend-image", "web-assets", "onprem-bundle", "desktop", "android", "edge", "agent"}
    for scope in shipped:
        for bad in ("GPL-3.0-only", "GPL-2.0-or-later", "AGPL-3.0-only", "SSPL-1.0", "BUSL-1.1"):
            assert policy.judge(bad, "anything", "npm", scope)[0] is lg.Verdict.DENIED, (bad, scope)
    assert policy.judge("LGPL-3.0-only", "psycopg", "pypi", "backend-image")[0] is lg.Verdict.EXCEPTION
    assert policy.judge("LGPL-3.0-only", "psycopg", "pypi", "web-assets")[0] is lg.Verdict.REVIEW
    assert policy.judge("CC-BY-4.0", "caniuse-lite", "npm", "web-assets")[0] is lg.Verdict.UNKNOWN
    assert all(e.reason.strip() for e in policy.exceptions)


# ---------------------------------------------------------------- SBOM و CLI
def write_sbom(path: Path, scopes: str, components: list[dict[str, Any]]) -> Path:
    path.write_text(
        json.dumps(
            {
                "bomFormat": "CycloneDX",
                "specVersion": "1.6",
                "metadata": {
                    "properties": [{"name": "hk:artifact", "value": path.stem}, {"name": "hk:scopes", "value": scopes}]
                },
                "components": components,
            }
        ),
        encoding="utf-8",
    )
    return path


def lib(
    name: str, licenses: list[dict[str, Any]], *, eco: str = "npm", props: list[dict[str, str]] | None = None
) -> dict[str, Any]:
    return {
        "type": "library",
        "name": name,
        "version": "1.0.0",
        "purl": f"pkg:{eco}/{name}@1.0.0",
        "licenses": licenses,
        "properties": props or [],
    }


def test_cli_passes_clean_sbom_and_writes_report(tmp_path: Path) -> None:
    sbom = write_sbom(
        tmp_path / "web-assets.cdx.json",
        "web-assets,onprem-bundle",
        [lib("vue", [{"license": {"id": "MIT"}}]), lib("dual", [{"expression": "(MIT OR CC0-1.0)"}])],
    )
    report = tmp_path / "out" / "report.json"
    assert lg.main(["--policy", str(REAL_POLICY), "--report", str(report), str(sbom)]) == 0
    data = json.loads(report.read_text(encoding="utf-8"))
    assert data["failures"] == 0
    assert {f["scope"] for f in data["findings"]} == {"web-assets", "onprem-bundle"}


def test_cli_fails_on_gpl_in_shipped_artifact(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    sbom = write_sbom(
        tmp_path / "web-assets.cdx.json",
        "web-assets",
        [lib("vue", [{"license": {"id": "MIT"}}]), lib("copyleft-widget", [{"license": {"id": "GPL-3.0-only"}}])],
    )
    assert lg.main(["--policy", str(REAL_POLICY), str(sbom)]) == 1
    out = capsys.readouterr().out
    assert "copyleft-widget@1.0.0" in out
    assert "denied" in out


def test_cli_fails_on_missing_licence_in_shipped_scope(tmp_path: Path) -> None:
    sbom = write_sbom(tmp_path / "a.json", "web-assets", [lib("nolicense", [])])
    assert lg.main(["--policy", str(REAL_POLICY), str(sbom)]) == 1


def test_other_platform_build_only_package_is_a_warning_not_a_failure(tmp_path: Path) -> None:
    optional = lib("@rolldown/binding-darwin-arm64", [], props=[{"name": "hk:platform-optional", "value": "true"}])
    build = write_sbom(tmp_path / "frontend-build.cdx.json", "ci-tools,test", [optional])
    policy = lg.load_policy(REAL_POLICY)
    findings, warnings = lg.gate(policy, [build])
    assert findings == []
    assert any("other platforms" in w for w in warnings)
    # همان بسته در scope تحویلی شکست است
    shipped = write_sbom(tmp_path / "web.cdx.json", "web-assets", [optional])
    assert lg.main(["--policy", str(REAL_POLICY), str(shipped)]) == 1


def test_component_level_scope_override(tmp_path: Path) -> None:
    sbom = write_sbom(
        tmp_path / "agg.json",
        "test",
        [lib("caniuse-lite", [{"license": {"id": "CC-BY-4.0"}}], props=[{"name": "hk:scopes", "value": "web-assets"}])],
    )
    assert lg.main(["--policy", str(REAL_POLICY), str(sbom)]) == 1


def test_cli_returns_2_for_invalid_input(tmp_path: Path) -> None:
    not_cdx = tmp_path / "x.json"
    not_cdx.write_text('{"bomFormat": "SPDX"}', encoding="utf-8")
    assert lg.main(["--policy", str(REAL_POLICY), str(not_cdx)]) == 2
    no_scopes = tmp_path / "y.json"
    no_scopes.write_text('{"bomFormat": "CycloneDX", "components": []}', encoding="utf-8")
    assert lg.main(["--policy", str(REAL_POLICY), str(no_scopes)]) == 2
