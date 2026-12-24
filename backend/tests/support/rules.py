"""بستهٔ قواعد آزمایشی: ساخت محتوا، امضا با کلیدهای همان آزمون، نصب، و بسته‌های آمادهٔ `testdata/rules`.

بسته‌های آماده با ریشهٔ توسعه امضا شده‌اند و فقط `deployment` برابر `dev` یا `test` می‌پذیردشان. نیمهٔ خصوصی کلیدها دور
ریخته می‌شود؛ پس از تغییر `testdata/rules/<code>.test.json` هر سه بسته و فایل ریشه‌ها با هم از نو ساخته می‌شوند:

    uv run --project backend python -m tests.support.rules        # در پوشهٔ backend
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable, Iterable, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine
from tests.support.database import Database
from tests.support.settings import scoped
from tests.support.signing import NOW, Authority
from tests.support.tenants import SeedTenant

from hesabketab import __version__
from hesabketab.kernel.canonical import jcs
from hesabketab.kernel.db.engine import async_engine
from hesabketab.kernel.security.signing import FileKeyringStore, Keyring
from hesabketab.rules.api.golden import RulesCalculators, UnknownCalculatorError
from hesabketab.rules.api.installer import AppliedPackage, HkrulesPayload, RulePackageInstaller
from hesabketab.rules.domain.golden import GoldenCalculator

FOLDER = Path(__file__).resolve().parents[3] / "testdata" / "rules"
ROOTS_FILE = FOLDER / "dev-roots.json"
READY = ("ir.formats", "ir.calendar", "ir.general")
PAYLOAD = "payload/rules.json"
SOURCE = "دادهٔ آزمون"


def ready(code: str) -> Path:
    return FOLDER / f"{code}.test.hkrules"


def rule(key: str, value: Any, **changes: Any) -> dict[str, Any]:
    """یک مقدار؛ عدد یا متن تنها همان `{"v": …}` است."""
    body = value if isinstance(value, dict) else {"v": value}
    base = {"key": key, "effective_from": "2024-03-20", "value": body, "source_ref": SOURCE, "confidence": "high"}
    return base | changes


def irr(amount: str, unit: str = "IRR") -> dict[str, str]:
    return {"amount": amount, "unit": unit}


def lookup(key: str, on: str, expected: Mapping[str, Any], *, qualifier: str = "", code: str = "") -> dict[str, Any]:
    named = {"qualifier": qualifier} if qualifier else {}
    return {
        "code": code or f"t-{uuid4().hex[:8]}", "calculator": "rules.lookup", "as_of": on,
        "input": {"key": key} | named, "expected": dict(expected), "signed_by": "حسابدار آزمون",
    }  # fmt: skip


def content(
    code: str = "ir.payroll",
    values: Iterable[Mapping[str, Any]] = (),
    tests: Iterable[Mapping[str, Any]] = (),
    *,
    seq: int = 1,
    **changes: Any,
) -> dict[str, Any]:
    """محتوای یک بسته. آزمون نداده: برای نخستین مقدار یک آزمون درست ساخته می‌شود."""
    listed = [dict(v) for v in values]
    first = listed[0] if listed else None
    cases = [dict(t) for t in tests] or (
        [lookup(first["key"], first["effective_from"], {"value": first["value"]}, qualifier=first.get("qualifier", ""))]
        if first
        else []
    )
    base: dict[str, Any] = {
        "format": "hkrules/1", "package_id": str(uuid4()), "code": code, "version": f"1405.{seq}", "seq": seq,
        "covers_from": "2024-03-20", "covers_to": None, "min_engine_version": __version__,
        "authored_by": "نویسندهٔ آزمون", "approved_by": ["تأییدکنندهٔ آزمون"], "changelog_fa": "بستهٔ آزمون",
        "values": listed, "golden_tests": cases,
    }  # fmt: skip
    return base | changes


def ring_of(authority: Authority, version: int = 1, **changes: Any) -> Keyring:
    document = authority.document(version, **changes)
    return Keyring.verify(document, authority.signatures(document), roots=authority.roots, allow_development=True)


class Publisher:
    """ناشر آزمون: مرجع امضا، بسته‌سازی و نصب‌کننده‌ای که فقط به همین ریشه‌ها اعتماد دارد."""

    def __init__(self, folder: Path, *, prefix: str = "dev-root", **options: Any) -> None:
        self.authority = Authority(prefix=prefix)
        self.development = prefix.startswith("dev-")
        self.ring = ring_of(self.authority)
        self.store = FileKeyringStore(
            folder / "keyring.json", roots=self.authority.roots, allow_development=self.development
        )
        self._options = options

    def installer(self, **options: Any) -> RulePackageInstaller:
        given: dict[str, Any] = {
            "calculators": find_in(RulesCalculators.calculators),
            "allow_development": self.development,
        }
        return RulePackageInstaller(
            keyrings=self.store, roots=self.authority.roots, **(given | self._options | options)
        )

    def package(self, document: Mapping[str, Any] | bytes, **options: Any) -> bytes:
        raw = document if isinstance(document, bytes) else json.dumps(document, ensure_ascii=False).encode()
        return self.authority.package(files={PAYLOAD: raw}, **({"keyring": self.ring} | options))

    def payload(self, document: Mapping[str, Any]) -> HkrulesPayload:
        return self.installer().verify(self.package(document))

    async def apply(self, engine: AsyncEngine, document: Mapping[str, Any], **options: Any) -> AppliedPackage:
        return await self.installer(**options).apply(engine, self.payload(document))


def find_in(calculators: Iterable[GoldenCalculator]) -> Callable[[str], GoldenCalculator]:
    known = {calculator.code: calculator for calculator in calculators}

    def find(code: str) -> GoldenCalculator:
        try:
            return known[code]
        except KeyError:
            raise UnknownCalculatorError(f"this engine has no calculator {code}") from None

    return find


# پایگاه الگوی آزمون را ابرکاربر می‌سازد و جدول‌ها به نام او می‌مانند؛ در نصب واقعی مالک همهٔ اشیا `hk_migrator` است
# (۰۱ D-06). تابع‌های definer مالک جدای خودشان را دارند و دست نمی‌خورند.
OWNED_BY_MIGRATOR = """
DO $$
DECLARE o record;
BEGIN
  FOR o IN SELECT format('ALTER TABLE %s OWNER TO hk_migrator', c.oid::regclass) AS stmt
             FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname IN ('core','ref','rules','ledger') AND c.relkind IN ('r','p') AND NOT c.relispartition
              AND c.relowner = (SELECT oid FROM pg_roles WHERE rolname = current_user)
           UNION ALL
           SELECT format('ALTER FUNCTION %s OWNER TO hk_migrator', p.oid::regprocedure)
             FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
            WHERE n.nspname IN ('core','ref','rules','ledger') AND NOT p.prosecdef
              AND p.proowner = (SELECT oid FROM pg_roles WHERE rolname = current_user)
              AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = p.oid AND d.deptype = 'e') LOOP
    EXECUTE o.stmt;
  END LOOP;
END $$
"""


def give_tables_to_migrator(db: Database) -> None:
    with db.admin() as conn:
        conn.execute(OWNED_BY_MIGRATOR)


def add_workshop(db: Database, tenant: SeedTenant) -> UUID:
    """کارگاهی از شرکت نخست، برای جایگزین سطح کارگاه؛ سرویسش در فاز ۵ می‌آید."""
    with scoped(db, tenant.id) as conn:
        row = conn.execute(
            "INSERT INTO payroll.workshop (tenant_id, company_id, code, name, employer_name, address, dsk_rate,"
            " salary_tax_format, opened_on)"
            " VALUES (%s, %s, '1234567890', 'کارگاه', 'کارفرما', 'نشانی', 27, 'test', '2024-03-20') RETURNING id",
            (tenant.id, tenant.company_id),
        ).fetchone()
    assert row is not None
    found: UUID = row["id"]
    return found


@pytest.fixture
def publisher(tmp_path: Path) -> Publisher:
    return Publisher(tmp_path)


@pytest.fixture
async def migrator(db: Database) -> AsyncIterator[AsyncEngine]:
    """موتور نقش `hk_migrator`؛ بسته سراسری است، پس آزمونش `@pytest.mark.fresh_db` می‌خواهد."""
    give_tables_to_migrator(db)
    async with migrator_on(db.dsn("hk_migrator")) as engine:
        yield engine


@asynccontextmanager
async def migrator_on(dsn: str) -> AsyncIterator[AsyncEngine]:
    engine = async_engine(dsn, prepare_threshold=None, pool_size=4, application_name="s07-rules-test")
    try:
        yield engine
    finally:
        await engine.dispose()


def build_ready(folder: Path = FOLDER) -> None:
    """هر سه بستهٔ آماده و ریشه‌های توسعه‌شان، با کلیدهای یک‌بارمصرف."""
    authority = Authority(prefix="dev-root")
    ring = ring_of(authority)
    roots = [{"name": root.name, "pub": root.public.hex()} for root in authority.roots]
    notice = "TEST ONLY. The private halves were thrown away. Only deployment dev and test accept these roots."
    (folder / ROOTS_FILE.name).write_text(json.dumps({"notice": notice, "roots": roots}, indent=2) + "\n", "utf-8")
    for code in READY:
        document = json.loads((folder / f"{code}.test.json").read_text("utf-8"))
        blob = authority.package(files={PAYLOAD: jcs(document)}, keyring=ring, signed_at=NOW)
        (folder / f"{code}.test.hkrules").write_bytes(blob)


if __name__ == "__main__":
    build_ready()
