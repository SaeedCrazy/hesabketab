"""نصب بستهٔ قواعد (۰۷ §۵-۳؛ INV-RUL-01 تا ۱۰، ۱۷ و INV-CMP-08). فقط در فرایند `hk` با نقش `hk_migrator`.

ترتیب ثابت است: امضا ← خواندن محتوا ← سازگاری با همین موتور ← درج ← آزمون طلایی با ماشین‌حساب‌های واقعی ← فعال‌سازی ←
خبر به مستأجرها. درج، آزمون و فعال‌سازی یک تراکنش‌اند: یا بستهٔ تازه فعال است یا هیچ چیز عوض نشده؛ تنها ردی که می‌ماند
بسته‌ای است که آزمونش شکست خورده (`rejected`، با گزارش). بستهٔ فعال پیشین تا لحظهٔ فعال شدن بستهٔ تازه برقرار است و پس از
کنار رفتن هیچ مسیری به آن برنمی‌گردد. حق پشتیبانی هرگز پرسیده نمی‌شود (D3-2).
"""

from __future__ import annotations

import hashlib
import io
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from typing import Any, Self
from uuid import UUID

import structlog
from sqlalchemy import func, select
from sqlalchemy.engine import RowMapping
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from hesabketab import __version__
from hesabketab.kernel.security.hksb import HksbArchive, HksbKind, HksbLimits
from hesabketab.kernel.security.roots import accepts_development_keys, trusted_roots
from hesabketab.kernel.security.signing import FileKeyringStore, Keyring, KeyringStore, RootKey
from hesabketab.kernel.settings import Settings
from hesabketab.kernel.time.clock import Clock, to_utc
from hesabketab.rules.api.golden import find_calculator
from hesabketab.rules.domain.golden import GoldenCalculator, UnknownCalculatorError, run_golden_tests
from hesabketab.rules.domain.package import (
    HkrulesContent,
    HkrulesPayload,
    PackageRefusal,
    PackageRefusedError,
    check_content,
    check_engine,
    parse_content,
)
from hesabketab.rules.infra.installer import PackageStore

__all__ = [
    "MAX_PACKAGE_BYTES",
    "AppliedPackage",
    "GoldenRunOut",
    "HkrulesContent",
    "HkrulesPayload",
    "PackageRefusal",
    "PackageRefusedError",
    "RulePackageInstaller",
]

log = structlog.get_logger("hesabketab.rules")

PAYLOAD = "payload/rules.json"
MAX_PACKAGE_BYTES = 32 << 20
# بستهٔ قواعد یک سند JSON است؛ سقف‌های آن بسیار کمتر از سقف به‌روزرسانی نرم‌افزار است
_LIMITS = HksbLimits(entries=8, total_bytes=64 << 20, ratio=200, manifest_bytes=64 << 10)
FAN_OUT_BATCH = 500
MIN_REASON = 10
_ENDED = {"superseded": PackageRefusal.OUTDATED, "withdrawn": PackageRefusal.ENDED, "rejected": PackageRefusal.ENDED}


@dataclass(frozen=True, slots=True)
class GoldenRunOut:
    run_id: UUID
    package_id: UUID
    code: str
    version: str
    engine_version: str
    total: int
    failed: int
    failures: tuple[Mapping[str, Any], ...]

    @property
    def ok(self) -> bool:
        return self.total > 0 and self.failed == 0


@dataclass(frozen=True, slots=True)
class AppliedPackage:
    package_id: UUID
    code: str
    version: str
    golden: GoldenRunOut | None  # None: همین بسته از پیش فعال بود
    event_id: UUID | None  # None: آزمون طلایی شکست خورد و بسته رد شد

    @property
    def active(self) -> bool:
        return self.event_id is not None


def _distrustful(roots: tuple[RootKey, ...], *, allow_development: bool) -> Keyring:
    """نقطهٔ آغاز نصبی که هنوز هیچ keyringی ندیده است: هیچ کلید برخطی را نمی‌شناسد. نخستین keyring را خود بسته می‌آورد و
    `Keyring.successor` آن را با دو امضا از سه ریشهٔ درون همین برنامه می‌سنجد."""
    return Keyring(
        version=0, issued_at=datetime.min.replace(tzinfo=UTC), keys={}, revoked=frozenset(), roots=roots,
        allow_development=allow_development, document=b"", signatures=b"",
    )  # fmt: skip


class RulePackageInstaller:
    def __init__(
        self,
        *,
        keyrings: KeyringStore,
        roots: tuple[RootKey, ...],
        allow_development: bool = False,
        calculators: Callable[[str], GoldenCalculator] = find_calculator,
        engine_version: str = __version__,
        clock: Clock | None = None,
    ) -> None:
        self._keyrings = keyrings
        self._roots = roots
        self._allow_development = allow_development
        self._find = calculators
        self._engine = engine_version
        self._clock = clock
        self._store = PackageStore()

    @classmethod
    def from_settings(cls, settings: Settings) -> Self:
        roots = trusted_roots(settings.deployment, settings.signing.development_roots_file)
        development = accepts_development_keys(settings.deployment)
        store = FileKeyringStore(settings.signing.keyring_file, roots=roots, allow_development=development)
        return cls(keyrings=store, roots=roots, allow_development=development)

    # ------------------------------------------------------------ پیش از پایگاه داده

    def verify(self, blob: bytes) -> HkrulesPayload:
        """امضای بسته (keyring دو از سه، بی برگشت؛ کلید هدف `rules`)، سپس محتوا.

        هیچ بایتی از محتوا پیش از درستی امضا تجزیه نمی‌شود. keyring تازه‌تر همین‌جا نگه داشته می‌شود تا بسته‌ای با
        keyring کهنه‌تر پس از آن پذیرفته نشود.
        """
        if len(blob) > MAX_PACKAGE_BYTES:
            raise PackageRefusedError(PackageRefusal.MALFORMED, "a rules package is never this large")
        known = self._keyrings.load() or _distrustful(self._roots, allow_development=self._allow_development)
        with HksbArchive(io.BytesIO(blob), known, kind=HksbKind.RULES, limits=_LIMITS, clock=self._clock) as archive:
            if archive.files.keys() != {PAYLOAD}:
                raise PackageRefusedError(PackageRefusal.MALFORMED, f"a rules package holds only {PAYLOAD}")
            raw = archive.read(PAYLOAD)
            ring, signer, signed_at = archive.keyring, archive.signer.kid, archive.manifest.get("signed_at")
        if signed_at is None:
            raise PackageRefusedError(PackageRefusal.MALFORMED, "the manifest has no signed_at")
        if ring is not known:
            self._keyrings.accept(ring.document, ring.signatures)
        return HkrulesPayload(
            content=parse_content(raw, self._engine),
            payload_sha256=hashlib.sha256(raw).digest(),
            hksb_sha256=hashlib.sha256(blob).digest(),
            signer_kid=signer,
            published_at=to_utc(datetime.fromisoformat(str(signed_at))),
            development=any(root.is_development for root in ring.roots),
        )

    # ------------------------------------------------------------ گام‌ها، هرکدام در تراکنش فراخوان

    async def install(self, conn: AsyncConnection, payload: HkrulesPayload) -> UUID:
        """بسته را تا `installed` می‌برد. همان بسته با همان محتوا دوباره نصب نمی‌شود و خطا هم نیست."""
        content = payload.content
        if payload.development and not self._allow_development:
            raise PackageRefusedError(PackageRefusal.TEST_PACKAGE, "this package is signed with development keys")
        check_engine(content.min_engine_version, self._engine)
        if (migrated := await self._store.engine_version(conn)) != self._engine:
            raise PackageRefusedError(
                PackageRefusal.ENGINE_NOT_MIGRATED,
                f"the database belongs to engine {migrated}, this is {self._engine}; run hk migrate first",
            )
        await self._store.lock(conn, content.code)
        if await self._installed_before(conn, payload):
            return content.package_id
        definitions, deprecated = await self._store.catalog(conn)
        check_content(content, definitions, deprecated)
        for code in sorted({test.calculator for test in content.golden_tests}):
            try:
                self._find(code)
            except UnknownCalculatorError as exc:
                raise PackageRefusedError(PackageRefusal.ENGINE_TOO_OLD, f"{exc}; upgrade the software first") from None
        await self._store.insert(conn, payload, via="test_fixture" if payload.development else "offline_file")
        return content.package_id

    async def _installed_before(self, conn: AsyncConnection, payload: HkrulesPayload) -> bool:
        content = payload.content
        same = await self._store.find(conn, content.package_id)
        if same is not None:
            if same["payload_sha256"] != payload.payload_sha256:
                raise PackageRefusedError(
                    PackageRefusal.CONFLICTING, f"another content is installed under the id {content.package_id}"
                )
            return True
        siblings = await self._store.of_code(conn, content.code)
        for row in siblings:
            if row["seq"] == content.seq or row["version"] == content.version:
                raise PackageRefusedError(
                    PackageRefusal.CONFLICTING,
                    f"{content.code} {row['version']} (seq {row['seq']}) is already installed with another id",
                )
        newest = max((row["seq"] for row in siblings if row["status"] != "rejected"), default=0)
        if content.seq < newest:
            raise PackageRefusedError(
                PackageRefusal.OUTDATED, f"seq {content.seq} is older than the installed seq {newest}"
            )
        return False

    async def run_golden(self, conn: AsyncConnection, package_id: UUID, runner: str) -> GoldenRunOut:
        """همهٔ آزمون‌های بسته روی همین نسخهٔ موتور؛ نتیجه، چه درست چه نادرست، ثبت می‌شود."""
        package = await self._package(conn, package_id)
        started = (await conn.execute(select(func.clock_timestamp()))).scalar_one()
        tests, table = await self._store.tests(conn, package_id), await self._store.table_for(conn, package)
        report = run_golden_tests(tests, table, self._find)
        run_id = await self._store.record_run(
            conn, package_id, engine=self._engine, runner=runner, report=report, started=started
        )
        if not report.ok:
            log.error(
                "rules_golden_failed",
                package=package["code"], version=package["version"], engine=self._engine, runner=runner,
                failed=report.failed, total=report.total, tests=[f["code"] for f in report.failures[:10]],
            )  # fmt: skip
        return GoldenRunOut(
            run_id, package_id, package["code"], package["version"], self._engine,
            report.total, report.failed, report.failures,
        )  # fmt: skip

    async def activate(self, conn: AsyncConnection, package_id: UUID) -> UUID:
        """بسته را فعال و نسخهٔ پیشین همان کد را کنار می‌گذارد؛ شناسهٔ رویدادی که باید به مستأجرها برسد برمی‌گردد.

        دروازه در پایگاه داده است: بی اجرای طلایی کامل و موفق روی نسخهٔ نصب‌شدهٔ برنامه، تریگر رد می‌کند (INV-RUL-07).
        """
        package = await self._package(conn, package_id)
        await self._store.lock(conn, package["code"])
        package = await self._package(conn, package_id)
        if (ended := _ENDED.get(package["status"])) is not None:
            raise PackageRefusedError(ended, f"{package['code']} {package['version']} is {package['status']}")
        if package["status"] != "active":
            await self._store.set_status(conn, package_id, "active")
        event = await self._store.activation_event(conn, package_id)
        if event is None:
            raise LookupError(f"package {package_id} is active without an activation event")
        return event

    async def withdraw(self, conn: AsyncConnection, package_id: UUID, reason: str) -> None:
        """بستهٔ نادرست را کنار می‌گذارد. تا فعال شدن بستهٔ بعدی، محاسبه‌های وابسته خطای روشن می‌گیرند، نه مقدار کهنه."""
        if len(reason.strip()) < MIN_REASON:
            raise PackageRefusedError(
                PackageRefusal.REASON_REQUIRED, f"the reason needs at least {MIN_REASON} characters"
            )
        await self._store.lock(conn, (await self._package(conn, package_id))["code"])
        package = await self._package(conn, package_id)
        if _ENDED.get(package["status"]) is PackageRefusal.ENDED:
            raise PackageRefusedError(
                PackageRefusal.ENDED, f"{package['code']} {package['version']} is already {package['status']}"
            )
        await self._store.set_status(conn, package_id, "withdrawn", reason.strip())

    # ------------------------------------------------------------ کارهای کامل، هرکدام با تراکنش خودش

    async def apply(self, engine: AsyncEngine, payload: HkrulesPayload) -> AppliedPackage:
        """نصب، آزمون و فعال‌سازی در یک تراکنش. پس از آن `announce()` را صدا بزنید."""
        content = payload.content
        async with engine.begin() as conn:
            package_id = await self.install(conn, payload)
            status = (await self._package(conn, package_id))["status"]
            golden = await self.run_golden(conn, package_id, "install") if status == "installed" else None
            if golden is not None and not golden.ok:
                reason = f"golden run {golden.run_id} failed {golden.failed} of {golden.total} on {self._engine}"
                await self._store.set_status(conn, package_id, "rejected", reason)
                return AppliedPackage(package_id, content.code, content.version, golden, None)
            event = await self.activate(conn, package_id)
        return AppliedPackage(package_id, content.code, content.version, golden, event)

    async def fan_out(self, engine: AsyncEngine, event_id: UUID, *, batch: int = FAN_OUT_BATCH) -> int:
        """یک رویداد `rules.package.activated` برای هر مستأجر زنده، دسته‌دسته و هر دسته در تراکنش خودش (INV-RUL-17)."""
        return await self._in_batches(engine, lambda conn: self._store.fan_out(conn, event_id, batch))

    async def announce(self, engine: AsyncEngine, *, batch: int = FAN_OUT_BATCH) -> int:
        """خبر فعال شدن همهٔ بسته‌های فعال را به هر کسب‌وکاری که هنوز نشنیده می‌رساند.

        پس از هر نصب همه با هم می‌روند، نه فقط بستهٔ همان فرمان: نصبی که پس از فعال‌سازی قطع شد شاید دیگر تکرارپذیر
        نباشد، چون keyring تازه‌تری نصب شده و بستهٔ آن را نمی‌پذیرد. اجرای دوباره خبر دوم نمی‌سازد.
        """
        async with engine.connect() as conn:
            events = await self._store.fresh_activations(conn)
        return sum([await self.fan_out(engine, event_id, batch=batch) for event_id in events])

    @staticmethod
    async def _in_batches(engine: AsyncEngine, copy: Callable[[AsyncConnection], Awaitable[int]]) -> int:
        delivered = 0
        while True:
            async with engine.begin() as conn:
                copied = await copy(conn)
            delivered += copied
            if copied == 0:
                return delivered

    async def withdraw_code(self, engine: AsyncEngine, code: str, reason: str) -> str:
        """بستهٔ فعال یک کد را کنار می‌گذارد و نسخه‌اش را برمی‌گرداند.

        اگر هنگام انتظار برای قفل نسخهٔ دیگری فعال شده باشد، آن را کنار نمی‌گذارد: اپراتور نسخهٔ پیشین را دیده بود.
        """
        async with engine.begin() as conn:
            seen = await self._store.active_of(conn, code)
            await self._store.lock(conn, code)
            active = await self._store.active_of(conn, code)
            if active is None:
                raise PackageRefusedError(PackageRefusal.NOT_INSTALLED, f"{code} has no active package")
            if seen is None or seen["id"] != active["id"]:
                raise PackageRefusedError(
                    PackageRefusal.CONFLICTING,
                    f"{code} {active['version']} became active while this command waited; "
                    "run it again if that version is wrong too",
                )
            await self.withdraw(conn, active["id"], reason)
        return str(active["version"])

    async def golden_active(
        self, engine: AsyncEngine, *, runner: str, code: str | None = None, only_missing: bool = False
    ) -> list[GoldenRunOut]:
        """آزمون طلایی بسته‌های فعال. `only_missing`: فقط بسته‌ای که روی همین نسخه هنوز اجرای موفق ندارد؛ `hk migrate` پس
        از هر ارتقا همین را صدا می‌زند، چون تأیید حقوق و فعال‌سازی به نسخهٔ موتور بسته است (INV-CMP-08).

        شکست به مالکان همهٔ کسب‌وکارهای زنده گفته می‌شود، یک بار برای هر بسته و هر نسخهٔ برنامه.
        """
        async with engine.connect() as conn:
            packages: list[RowMapping] = await self._store.active(conn)
        runs = []
        for package in packages:
            if code is not None and package["code"] != code:
                continue
            async with engine.begin() as conn:
                if only_missing and await self._store.passed_on(conn, package["id"], self._engine):
                    continue
                runs.append(await self.run_golden(conn, package["id"], runner))
        if code is not None and not runs and not only_missing:
            raise PackageRefusedError(PackageRefusal.NOT_INSTALLED, f"{code} has no active package")
        for run_id in [run.run_id for run in runs if not run.ok]:
            await self._in_batches(engine, partial(self._store.fan_out_failure, run_id=run_id, batch=FAN_OUT_BATCH))
        return runs

    async def _package(self, conn: AsyncConnection, package_id: UUID) -> RowMapping:
        package = await self._store.find(conn, package_id)
        if package is None:
            raise PackageRefusedError(PackageRefusal.NOT_INSTALLED, f"package {package_id} is not installed")
        return package
