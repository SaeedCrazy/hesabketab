"""دروازهٔ مجوز حساب‌کتاب (۰۱ §۵-۱۵-۲؛ job «license-scan» در §۵-۱۶؛ ADR 0008 §۴).

ورودی: `license-policy.toml` و یک یا چند SBOM از نوع CycloneDX JSON که `deploy/ci/sbom.sh` می‌سازد. هر SBOM در
`metadata.properties` کلید `hk:scopes` (فهرست scopeها با ویرگول) و `hk:artifact` دارد؛ هر جزء در همهٔ scopeهای
SBOM خودش سنجیده می‌شود. جزء می‌تواند با خاصیت `hk:scopes` scopeهای خودش را جایگزین کند.

قواعد حکم برای هر مجوز منفرد (برگ عبارت SPDX) در scope معین، به ترتیب:

1. `[[exceptions]]` با همان بسته، همان مجوز و همان scope ← `exception`
2. `[deny]` (الگوی glob) ← `denied`، مگر scope از `internal_ops` و مجوز در `[internal_ops_allow]` ← `internal-ops`
3. `[allow]` ← `allowed`
4. `[review]` ← `review` (بی exception رد)
5. هر چیز دیگر ← `unknown` (با `unknown = "deny"` رد)

مجوز اعلام‌شده‌ای که به SPDX نگاشت نمی‌شود (classifier یا متن آزاد) «ناشناخته» است و کنار مجوز روشن هم نادیده گرفته
نمی‌شود؛ تنها استثنا فهرست کوتاه `HARMLESS_VAGUE` است.

`OR` بهترین شاخه و `AND` (و چند مجوز اعلام‌شده برای یک جزء) بدترین شاخه را برمی‌گزیند. خروجی: کد ۰ اگر همه
مجازند، ۱ اگر دست‌کم یک رد هست، ۲ برای ورودی یا سیاست نامعتبر.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import re
import sys
import tomllib
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import IntEnum
from pathlib import Path
from typing import Any

SCHEMA_KEYS = frozenset(
    {"scopes", "allow", "review", "deny", "exceptions", "internal_ops_allow", "clarifications", "shipped_extra"}
)
CATEGORIES = ("shipped", "build_only", "internal_ops")


class PolicyError(ValueError):
    """سیاست یا SBOM نامعتبر (کد خروج ۲)."""


class Verdict(IntEnum):
    """حکم یک مجوز؛ عدد بزرگ‌تر بدتر است (AND = بیشینه، OR = کمینه)."""

    ALLOWED = 0
    EXCEPTION = 1
    INTERNAL_OPS = 2
    REVIEW = 3
    UNKNOWN = 4
    DENIED = 5

    @property
    def ok(self) -> bool:
        return self <= Verdict.INTERNAL_OPS

    @property
    def label(self) -> str:
        return self.name.lower().replace("_", "-")


# ---------------------------------------------------------------- نام‌های رایج غیر SPDX در فرادادهٔ بسته‌ها
# فقط نگاشت‌های بی‌ابهام. «BSD License» یا «GPL» بی نسخه عمداً نیستند: نیاز به [[clarifications]] دارند.
ALIASES: dict[str, str] = {
    "mit license": "MIT",
    "the mit license": "MIT",
    "mit-license": "MIT",
    "expat": "MIT",
    "isc license": "ISC",
    "isc license (iscl)": "ISC",
    "apache 2.0": "Apache-2.0",
    "apache-2": "Apache-2.0",
    "apache 2": "Apache-2.0",
    "apache license 2.0": "Apache-2.0",
    "apache license, version 2.0": "Apache-2.0",
    "apache software license": "Apache-2.0",
    "apache software license 2.0": "Apache-2.0",
    "bsd-3": "BSD-3-Clause",
    "bsd 3-clause": "BSD-3-Clause",
    "new bsd license": "BSD-3-Clause",
    "bsd-2": "BSD-2-Clause",
    "bsd 2-clause": "BSD-2-Clause",
    "simplified bsd license": "BSD-2-Clause",
    "python software foundation license": "PSF-2.0",
    "psf": "PSF-2.0",
    "psfl": "PSF-2.0",
    "mozilla public license 2.0 (mpl 2.0)": "MPL-2.0",
    "mpl 2.0": "MPL-2.0",
    "zlib/libpng license": "Zlib",
    "boost software license 1.0 (bsl-1.0)": "BSL-1.0",
    "mit no attribution license (mit-0)": "MIT-0",
    "sil open font license 1.1": "OFL-1.1",
    "ofl": "OFL-1.1",
    "cc0": "CC0-1.0",
    "the unlicense (unlicense)": "Unlicense",
    "blue oak model license 1.0.0": "BlueOak-1.0.0",
}

# قالب‌های قدیمی SPDX که معنای روشن دارند
DEPRECATED: dict[str, str] = {
    "GPL-1.0": "GPL-1.0-only",
    "GPL-2.0": "GPL-2.0-only",
    "GPL-3.0": "GPL-3.0-only",
    "LGPL-2.0": "LGPL-2.0-only",
    "LGPL-2.1": "LGPL-2.1-only",
    "LGPL-3.0": "LGPL-3.0-only",
    "AGPL-1.0": "AGPL-1.0-only",
    "AGPL-3.0": "AGPL-3.0-only",
}

CLASSIFIER_PREFIX = "License :: "
# پایان classifier (پس از «OSI Approved :: ») ← SPDX؛ بقیه ناشناخته‌اند.
# GPL و LGPL بی نسخه یعنی «هر نسخه» (بند ۹ متن GPL نسخهٔ ۲)
CLASSIFIERS: dict[str, str] = {
    "MIT License": "MIT",
    "MIT No Attribution License (MIT-0)": "MIT-0",
    "Apache Software License": "Apache-2.0",
    "ISC License (ISCL)": "ISC",
    "Python Software Foundation License": "PSF-2.0",
    "Mozilla Public License 2.0 (MPL 2.0)": "MPL-2.0",
    "zlib/libpng License": "Zlib",
    "Boost Software License 1.0 (BSL-1.0)": "BSL-1.0",
    "The Unlicense (Unlicense)": "Unlicense",
    "GNU Library or Lesser General Public License (LGPL)": "LGPL-2.0-or-later",
    "GNU Lesser General Public License v2 (LGPLv2)": "LGPL-2.0-only",
    "GNU Lesser General Public License v2 or later (LGPLv2+)": "LGPL-2.0-or-later",
    "GNU Lesser General Public License v3 (LGPLv3)": "LGPL-3.0-only",
    "GNU Lesser General Public License v3 or later (LGPLv3+)": "LGPL-3.0-or-later",
    "GNU General Public License (GPL)": "GPL-1.0-or-later",
    "GNU General Public License v2 (GPLv2)": "GPL-2.0-only",
    "GNU General Public License v2 or later (GPLv2+)": "GPL-2.0-or-later",
    "GNU General Public License v3 (GPLv3)": "GPL-3.0-only",
    "GNU General Public License v3 or later (GPLv3+)": "GPL-3.0-or-later",
    "GNU Affero General Public License": "AGPL-1.0-or-later",
    "GNU Affero General Public License v3": "AGPL-3.0-only",
    "GNU Affero General Public License v3 or later (AGPLv3+)": "AGPL-3.0-or-later",
}
# مبهم ولی بی‌زیان: فقط شمار بندهای BSD را نمی‌گوید. کنار مجوز روشن نادیده گرفته می‌شود و به‌تنهایی ناشناخته است.
# هر افزوده باید مجوزی باشد که همهٔ معناهایش در [allow] است؛ جای دیگر [[clarifications]] است.
HARMLESS_VAGUE = frozenset({"BSD License"})


# ---------------------------------------------------------------- عبارت SPDX
@dataclass(frozen=True)
class Leaf:
    license: str  # شناسهٔ نرمال‌شده؛ با WITH: «GPL-2.0-or-later WITH Bootloader-exception»


@dataclass(frozen=True)
class Op:
    op: str  # "AND" | "OR"
    args: tuple[Expr, ...]


type Expr = Leaf | Op

_TOKEN = re.compile(r"\s*(\(|\)|[A-Za-z0-9.+:\-_]+)")


def normalize_id(raw: str) -> str:
    """یک شناسهٔ منفرد را به شکل SPDX امروزی می‌برد (بدون ارزیابی)."""
    text = raw.strip()
    alias = ALIASES.get(text.lower())
    if alias:
        return alias
    if text.endswith("+") and text[:-1] in DEPRECATED:
        return DEPRECATED[text[:-1]].replace("-only", "-or-later")
    return DEPRECATED.get(text, text)


def parse_expression(text: str) -> Expr:
    """تجزیهٔ عبارت SPDX با اولویت WITH > AND > OR؛ عملگرها بی‌حساسیت به بزرگی حروف."""
    stripped = text.strip()
    if not stripped:
        raise PolicyError("empty license expression")
    alias = ALIASES.get(stripped.lower())
    if alias:
        return Leaf(alias)
    pos = 0
    tokens: list[str] = []
    while pos < len(stripped):
        match = _TOKEN.match(stripped, pos)
        if not match:
            raise PolicyError(f"cannot parse license expression {text!r} at {stripped[pos:]!r}")
        tokens.append(match.group(1))
        pos = match.end()
        while pos < len(stripped) and stripped[pos].isspace():
            pos += 1
    if any(tok.startswith("LicenseRef-") for tok in tokens):
        return Leaf(stripped)  # مجوز سفارشی؛ همیشه ناشناخته مگر exception همان متن
    parser = _Parser(tokens, text)
    expr = parser.parse_or()
    if parser.pos != len(tokens):
        raise PolicyError(f"trailing tokens in license expression {text!r}")
    return expr


class _Parser:
    def __init__(self, tokens: list[str], source: str) -> None:
        self.tokens = tokens
        self.pos = 0
        self.source = source

    def _peek(self) -> str | None:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def _take(self) -> str:
        tok = self._peek()
        if tok is None:
            raise PolicyError(f"unexpected end of license expression {self.source!r}")
        self.pos += 1
        return tok

    def parse_or(self) -> Expr:
        args = [self.parse_and()]
        while (tok := self._peek()) is not None and tok.upper() == "OR":
            self.pos += 1
            args.append(self.parse_and())
        return args[0] if len(args) == 1 else Op("OR", tuple(args))

    def parse_and(self) -> Expr:
        args = [self.parse_with()]
        while (tok := self._peek()) is not None and tok.upper() == "AND":
            self.pos += 1
            args.append(self.parse_with())
        return args[0] if len(args) == 1 else Op("AND", tuple(args))

    def parse_with(self) -> Expr:
        tok = self._take()
        if tok == "(":
            inner = self.parse_or()
            if self._take() != ")":
                raise PolicyError(f"unbalanced parentheses in {self.source!r}")
            return inner
        if tok == ")" or tok.upper() in {"AND", "OR", "WITH"}:
            raise PolicyError(f"unexpected {tok!r} in license expression {self.source!r}")
        license_id = normalize_id(tok)
        nxt = self._peek()
        if nxt is not None and nxt.upper() == "WITH":
            self.pos += 1
            exception = self._take()
            if exception in {"(", ")"}:
                raise PolicyError(f"WITH needs an exception id in {self.source!r}")
            return Leaf(f"{license_id} WITH {exception}")
        return Leaf(license_id)


def render(expr: Expr) -> str:
    if isinstance(expr, Leaf):
        return expr.license
    return f" {expr.op} ".join(render(a) if isinstance(a, Leaf) else f"({render(a)})" for a in expr.args)


# ---------------------------------------------------------------- سیاست
@dataclass(frozen=True)
class PolicyException:
    package: str
    license: str
    scopes: frozenset[str]
    reason: str
    ecosystem: str | None = None


@dataclass(frozen=True)
class Clarification:
    ecosystem: str
    package: str
    version: str
    license: str
    reason: str


@dataclass
class Policy:
    scopes: dict[str, str]  # scope → category
    allow: frozenset[str]
    review: frozenset[str]
    deny: tuple[str, ...]
    unknown_denied: bool
    internal_ops_allow: frozenset[str]
    exceptions: tuple[PolicyException, ...]
    clarifications: tuple[Clarification, ...]
    shipped_extra: dict[str, tuple[str, ...]]
    used_exceptions: set[int] = field(default_factory=set)
    used_clarifications: set[int] = field(default_factory=set)

    def category(self, scope: str) -> str:
        try:
            return self.scopes[scope]
        except KeyError:
            raise PolicyError(f"unknown scope {scope!r}; declare it under [scopes]") from None

    def is_denied(self, license_id: str) -> bool:
        base = license_id.split(" WITH ", 1)[0]
        return any(fnmatch.fnmatchcase(base, pat) or fnmatch.fnmatchcase(license_id, pat) for pat in self.deny)

    def judge(self, license_id: str, package: str, ecosystem: str, scope: str) -> tuple[Verdict, str]:
        category = self.category(scope)
        for idx, exc in enumerate(self.exceptions):
            if (
                exc.package == package
                and exc.license == license_id
                and scope in exc.scopes
                and (exc.ecosystem is None or exc.ecosystem == ecosystem)
            ):
                self.used_exceptions.add(idx)
                return Verdict.EXCEPTION, exc.reason
        if self.is_denied(license_id):
            if category == "internal_ops" and license_id in self.internal_ops_allow:
                return Verdict.INTERNAL_OPS, "internal_ops_allow"
            return Verdict.DENIED, "deny list"
        if license_id in self.allow:
            return Verdict.ALLOWED, ""
        if license_id in self.review:
            return Verdict.REVIEW, "review licence needs an [[exceptions]] entry for this package and scope"
        if self.unknown_denied:
            return Verdict.UNKNOWN, "licence not on the allow list (unknown = deny)"
        return Verdict.ALLOWED, "unknown allowed by policy"

    def clarify(self, ecosystem: str, package: str, version: str) -> Clarification | None:
        for idx, cla in enumerate(self.clarifications):
            if cla.ecosystem == ecosystem and cla.package == package and cla.version in {"*", version}:
                self.used_clarifications.add(idx)
                return cla
        return None


def _str_list(table: Mapping[str, Any], key: str, where: str) -> list[str]:
    value = table.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise PolicyError(f"{where}.{key} must be a list of non-empty strings")
    return value


def load_policy(path: Path) -> Policy:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise PolicyError(f"{path}: {exc}") from exc
    unknown = set(data) - SCHEMA_KEYS
    if unknown:
        raise PolicyError(f"{path}: unknown top-level keys {sorted(unknown)}")
    scopes: dict[str, str] = {}
    for category in CATEGORIES:
        for scope in _str_list(data.get("scopes", {}), category, "scopes"):
            if scope in scopes:
                raise PolicyError(f"scope {scope!r} declared twice")
            scopes[scope] = category
    if not any(c == "shipped" for c in scopes.values()):
        raise PolicyError("[scopes].shipped must not be empty")
    allow = frozenset(_str_list(data.get("allow", {}), "licenses", "allow"))
    review = frozenset(_str_list(data.get("review", {}), "licenses", "review"))
    deny_table = data.get("deny", {})
    deny = tuple(_str_list(deny_table, "licenses", "deny"))
    unknown_mode = deny_table.get("unknown", "deny")
    if unknown_mode not in {"deny", "allow"}:
        raise PolicyError("deny.unknown must be 'deny' or 'allow'")
    internal_ops_allow = frozenset(_str_list(data.get("internal_ops_allow", {}), "licenses", "internal_ops_allow"))
    overlap = allow & review
    if overlap:
        raise PolicyError(f"licences both allowed and under review: {sorted(overlap)}")
    probe = Policy(scopes, allow, review, deny, True, internal_ops_allow, (), (), {})
    denied_but_allowed = sorted(lic for lic in allow | review if probe.is_denied(lic))
    if denied_but_allowed:
        raise PolicyError(f"licences both allowed/reviewed and denied: {denied_but_allowed}")

    exceptions: list[PolicyException] = []
    for i, raw in enumerate(data.get("exceptions", [])):
        where = f"exceptions[{i}]"
        extra = set(raw) - {"package", "license", "scopes", "reason", "ecosystem"}
        if extra:
            raise PolicyError(f"{where}: unknown keys {sorted(extra)}")
        for key in ("package", "license", "reason"):
            if not isinstance(raw.get(key), str) or not raw[key].strip():
                raise PolicyError(f"{where}.{key} is required")
        exc_scopes = _str_list(raw, "scopes", where)
        if not exc_scopes:
            raise PolicyError(f"{where}.scopes must not be empty")
        for scope in exc_scopes:
            if scope not in scopes:
                raise PolicyError(f"{where}: unknown scope {scope!r}")
        expr = parse_expression(raw["license"])
        if not isinstance(expr, Leaf):
            raise PolicyError(
                f"{where}.license must be a single licence (optionally WITH an exception), not {raw['license']!r}"
            )
        exceptions.append(
            PolicyException(raw["package"], expr.license, frozenset(exc_scopes), raw["reason"], raw.get("ecosystem"))
        )

    clarifications: list[Clarification] = []
    for i, raw in enumerate(data.get("clarifications", [])):
        where = f"clarifications[{i}]"
        for key in ("ecosystem", "package", "version", "license", "reason"):
            if not isinstance(raw.get(key), str) or not raw[key].strip():
                raise PolicyError(f"{where}.{key} is required")
        parse_expression(raw["license"])
        clarifications.append(
            Clarification(raw["ecosystem"], raw["package"], raw["version"], raw["license"], raw["reason"])
        )

    shipped_extra: dict[str, tuple[str, ...]] = {}
    for ecosystem, entries in data.get("shipped_extra", {}).items():
        names: list[str] = []
        for i, entry in enumerate(entries):
            if not isinstance(entry, dict) or not entry.get("package") or not entry.get("reason"):
                raise PolicyError(f"shipped_extra.{ecosystem}[{i}] needs package and reason")
            names.append(str(entry["package"]))
        shipped_extra[ecosystem] = tuple(names)

    return Policy(
        scopes,
        allow,
        review,
        deny,
        unknown_mode == "deny",
        internal_ops_allow,
        tuple(exceptions),
        tuple(clarifications),
        shipped_extra,
    )


# ---------------------------------------------------------------- SBOM
@dataclass(frozen=True)
class Component:
    name: str
    version: str
    ecosystem: str
    purl: str
    declared: tuple[str, ...]  # هر ورودی یک عبارت SPDX یا نام آزاد
    scopes: tuple[str, ...]
    optional_platform: bool = False


def _props(obj: Mapping[str, Any]) -> dict[str, str]:
    return {str(p.get("name")): str(p.get("value", "")) for p in obj.get("properties", []) or []}


def _ecosystem(purl: str) -> str:
    match = re.match(r"pkg:([a-z0-9.+-]+)/", purl)
    return match.group(1) if match else "unknown"


def _declared(component: Mapping[str, Any]) -> tuple[str, ...]:
    out: list[str] = []
    for entry in component.get("licenses", []) or []:
        if "expression" in entry:
            out.append(str(entry["expression"]))
            continue
        lic = entry.get("license", {})
        if lic.get("id"):
            out.append(str(lic["id"]))
        elif lic.get("name"):
            out.append(str(lic["name"]))
    return tuple(out)


def _walk(components: Iterable[Mapping[str, Any]]) -> Iterator[Mapping[str, Any]]:
    for comp in components:
        yield comp
        yield from _walk(comp.get("components", []) or [])


def load_sbom(path: Path) -> tuple[str, list[Component]]:
    try:
        bom = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PolicyError(f"{path}: {exc}") from exc
    if bom.get("bomFormat") != "CycloneDX":
        raise PolicyError(f"{path}: not a CycloneDX BOM")
    meta = _props(bom.get("metadata", {}))
    artifact = meta.get("hk:artifact") or path.stem
    scopes = tuple(s.strip() for s in meta.get("hk:scopes", "").split(",") if s.strip())
    if not scopes:
        raise PolicyError(f"{path}: metadata property hk:scopes is missing")
    out: list[Component] = []
    for comp in _walk(bom.get("components", []) or []):
        if comp.get("type") not in {"library", "framework", "application", None}:
            continue
        props = _props(comp)
        own_scopes = tuple(s.strip() for s in props.get("hk:scopes", "").split(",") if s.strip()) or scopes
        purl = str(comp.get("purl", ""))
        out.append(
            Component(
                name=str(comp.get("name", "")),
                version=str(comp.get("version", "")),
                ecosystem=_ecosystem(purl),
                purl=purl,
                declared=_declared(comp),
                scopes=own_scopes,
                optional_platform=props.get("hk:platform-optional") == "true",
            )
        )
    return artifact, out


# ---------------------------------------------------------------- ارزیابی
@dataclass
class Finding:
    artifact: str
    component: str
    version: str
    purl: str
    scope: str
    category: str
    expression: str
    verdict: Verdict
    detail: str

    def as_json(self) -> dict[str, str]:
        return {
            "artifact": self.artifact,
            "component": self.component,
            "version": self.version,
            "purl": self.purl,
            "scope": self.scope,
            "category": self.category,
            "license": self.expression,
            "verdict": self.verdict.label,
            "detail": self.detail,
        }


def _tail(raw: str) -> str:
    return raw.strip().removeprefix(CLASSIFIER_PREFIX).removeprefix("OSI Approved :: ")


def _mapped(raw: str) -> Expr | None:
    """مجوز اعلام‌شده (classifier پایتون یا عبارت SPDX)؛ None یعنی به SPDX نگاشت نمی‌شود."""
    if raw.startswith(CLASSIFIER_PREFIX):
        spdx = CLASSIFIERS.get(_tail(raw))
        return Leaf(spdx) if spdx else None
    try:
        return parse_expression(raw)
    except PolicyError:
        return None


def component_expression(comp: Component, policy: Policy) -> tuple[Expr | None, str]:
    """عبارت مؤثر مجوز یک جزء: clarification، وگرنه AND همهٔ مجوزهای اعلام‌شده.

    فقط `HARMLESS_VAGUE` کنار مجوز روشن نادیده گرفته می‌شود؛ هر اعلام دیگری که نگاشت ندارد با همان متن خودش در عبارت
    می‌ماند و در داوری «ناشناخته» (رد) است، وگرنه «MIT + Other/Proprietary License» سبز می‌شد.
    """
    clar = policy.clarify(comp.ecosystem, comp.name, comp.version)
    if clar is not None:
        return parse_expression(clar.license), f"clarified: {clar.reason}"
    known: list[Expr] = []
    unknown: list[str] = []
    harmless: list[str] = []
    for raw in comp.declared:
        if _tail(raw) in HARMLESS_VAGUE:
            harmless.append(raw)
            continue
        expr = _mapped(raw)
        if expr is None:
            unknown.append(raw)
        else:
            known.append(expr)
    if not known:
        vague = [*unknown, *harmless]
        return None, ("ambiguous: " + "; ".join(vague)) if vague else "no licence declared"
    args = [*known, *(Leaf(" ".join(raw.split())[:120]) for raw in unknown)]
    note = ("ignored ambiguous: " + "; ".join(harmless)) if harmless else ""
    return (args[0] if len(args) == 1 else Op("AND", tuple(args))), note


def evaluate(expr: Expr, comp: Component, scope: str, policy: Policy) -> tuple[Verdict, list[str]]:
    if isinstance(expr, Leaf):
        verdict, why = policy.judge(expr.license, comp.name, comp.ecosystem, scope)
        return verdict, ([f"{expr.license}: {why}"] if why else [])
    results = [evaluate(arg, comp, scope, policy) for arg in expr.args]
    pick = min if expr.op == "OR" else max
    best = pick(results, key=lambda r: r[0])
    return best[0], best[1]


def gate(policy: Policy, sboms: Sequence[Path]) -> tuple[list[Finding], list[str]]:
    findings: list[Finding] = []
    warnings: list[str] = []
    for path in sboms:
        artifact, components = load_sbom(path)
        other_platform: list[str] = []
        for comp in components:
            expr, note = component_expression(comp, policy)
            if expr is None and comp.optional_platform and all(policy.category(s) != "shipped" for s in comp.scopes):
                # باینری ویژهٔ سکوی دیگر که این‌جا نصب نیست؛ runner همان سکو (مثلاً ویندوز) آن را می‌سنجد
                other_platform.append(f"{comp.name}@{comp.version}")
                continue
            for scope in comp.scopes:
                category = policy.category(scope)
                if expr is None:
                    findings.append(
                        Finding(
                            artifact, comp.name, comp.version, comp.purl, scope, category, "", Verdict.UNKNOWN, note
                        )
                    )
                    continue
                verdict, why = evaluate(expr, comp, scope, policy)
                detail = "; ".join([*why, note] if note else why)
                findings.append(
                    Finding(
                        artifact, comp.name, comp.version, comp.purl, scope, category, render(expr), verdict, detail
                    )
                )
        if other_platform:
            warnings.append(
                f"{artifact}: {len(other_platform)} build-only packages for other platforms are not installed here "
                f"and were not checked: {', '.join(sorted(other_platform))}"
            )
    for idx, exc in enumerate(policy.exceptions):
        if idx not in policy.used_exceptions:
            warnings.append(f"exception not used by any scanned component: {exc.package} ({exc.license})")
    for idx, cla in enumerate(policy.clarifications):
        if idx not in policy.used_clarifications:
            warnings.append(f"clarification not used: {cla.ecosystem}:{cla.package}@{cla.version}")
    return findings, warnings


def summary_markdown(findings: Sequence[Finding], warnings: Sequence[str]) -> str:
    bad = [f for f in findings if not f.verdict.ok]
    lines = ["### License gate", ""]
    by_artifact: dict[str, int] = {}
    for f in findings:
        by_artifact[f.artifact] = by_artifact.get(f.artifact, 0) + 1
    lines.append("| artifact | checks | failures |")
    lines.append("|---|---|---|")
    for artifact, count in sorted(by_artifact.items()):
        lines.append(f"| {artifact} | {count} | {sum(1 for f in bad if f.artifact == artifact)} |")
    if bad:
        lines += ["", "| component | scope | licence | verdict | detail |", "|---|---|---|---|---|"]
        lines += [
            f"| {f.component}@{f.version} | {f.scope} | {f.expression or '—'} | {f.verdict.label} | {f.detail} |"
            for f in bad
        ]
    exc = sorted({(f.component, f.expression, f.scope) for f in findings if f.verdict is Verdict.EXCEPTION})
    if exc:
        lines += ["", "Exceptions applied: " + ", ".join(f"{c} ({lic}, {s})" for c, lic, s in exc)]
    if warnings:
        lines += ["", "Warnings:", *[f"- {w}" for w in warnings]]
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--report", type=Path, help="JSON report path")
    parser.add_argument("--summary", type=Path, help="Markdown summary path")
    parser.add_argument("sbom", type=Path, nargs="+")
    args = parser.parse_args(argv)
    try:
        policy = load_policy(args.policy)
        findings, warnings = gate(policy, args.sbom)
    except PolicyError as exc:
        print(f"license-gate: {exc}", file=sys.stderr)
        return 2
    bad = [f for f in findings if not f.verdict.ok]
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(
            json.dumps(
                {"findings": [f.as_json() for f in findings], "warnings": list(warnings), "failures": len(bad)},
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    text = summary_markdown(findings, warnings)
    if args.summary:
        args.summary.parent.mkdir(parents=True, exist_ok=True)
        args.summary.write_text(text, encoding="utf-8")
    sys.stdout.write(text)
    components = {(f.artifact, f.purl or f.component) for f in findings}
    status = "FAIL" if bad else "PASS"
    print(f"license-gate: {status}: {len(components)} components, {len(findings)} checks, {len(bad)} failures")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
