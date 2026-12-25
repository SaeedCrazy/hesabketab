"""حل سطرهای یک سند پیش از ثبت: شعبه، تفصیلی، حساب و نگاشت، ارز و نرخ، مبلغ پایه، و قاعدهٔ حساب (۰۳ §۵-۴ گام ۴ تا ۷).

همهٔ ایرادها با جای خودشان گرد می‌آیند، نه فقط نخستین. قاعده‌ها همان `ledger.journal_line_guard` است تا کاربر به‌جای خطای
پایگاه داده، سطر و ستون نادرست را ببیند؛ سد نهایی همان تریگر می‌ماند. هر چیز برای همهٔ سطرها یک‌جا خوانده می‌شود.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, Final, Literal
from uuid import UUID

from sqlalchemy import RowMapping

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.money import RoundingMode
from hesabketab.kernel.ports import DimensionLabel, dimension_label_provider
from hesabketab.ledger.api.dimensions import DimensionService
from hesabketab.ledger.api.journal_access import Problems
from hesabketab.ledger.api.mapping import MappingService
from hesabketab.ledger.domain.posting import DimensionRef, PostingLine, VoucherLine, base_of, fits_amount, has_precision
from hesabketab.ledger.infra.company import minor_units_of
from hesabketab.ledger.infra.mapping import MappingRepository, ResolvedAccount
from hesabketab.ledger.infra.posting import EntityKey, PostingRepository
from hesabketab.ledger.infra.rates import RateRepository

__all__ = ()

_ZERO: Final = Decimal(0)
_ONE: Final = Decimal(1)
_SLOTS: Final = 6
_LEDGER: Final = "ledger"

type Attributes = tuple[tuple[str, str], ...]
type Row = Mapping[Any, Any]


@dataclass(frozen=True, slots=True)
class VoucherContext:
    """آنچه همهٔ سطرهای یک سند در آن شریک‌اند."""

    company_id: UUID
    on: date
    kind: Row  # ردیف ledger.journal_type
    source_module: str
    base_currency: str
    minor_unit: int
    rounding_mode: RoundingMode
    default_rate_type_id: UUID | None
    branch_id: UUID | None
    attributes: Mapping[str, str]
    dry_run: bool  # فقط سنجش: نه قفل می‌گیرد و نه مقدار بُعد می‌سازد


@dataclass(slots=True)
class _Work:
    """یک سطر در میانهٔ راه. `pointer` جای آن در بدنهٔ درخواست است."""

    pointer: str
    source: int | None
    line: PostingLine
    dims: dict[UUID, tuple[Row, str]] = field(default_factory=dict)  # نوع بُعد ← (مقدار، جای آن)
    asked: tuple[str, Attributes] | None = None  # کلید نگاشت و ویژگی‌هایی که در نتیجه اثر دارند
    mapped: ResolvedAccount | None = None
    failed: bool = False


@dataclass(frozen=True, slots=True)
class _Rate:
    value: Decimal
    type_id: UUID | None


@dataclass(frozen=True, slots=True)
class _Money:
    currency: str
    rate: _Rate
    txn: Decimal
    base: Decimal


class DimensionResolver:
    """مقدار مؤثر ارجاع‌های تفصیلی: مقدار ادغام‌شده با برنده‌اش می‌آید و رکورد ماژول دیگر مقدارش را می‌یابد یا می‌سازد.

    مقدار شرکت دیگر با مقداری که نیست یک پاسخ دارد، پیش از هر سنجش دیگری روی آن.
    """

    def __init__(self, uow: UnitOfWork, company_id: UUID, *, dry_run: bool) -> None:
        self._uow = uow
        self._company_id = company_id
        self._dry_run = dry_run
        self._posting = PostingRepository()
        self.types: dict[str, RowMapping] = {}  # کد نوع بُعد ← ردیفش

    async def resolve(self, refs: Sequence[DimensionRef]) -> list[Row | str]:
        """برای هر ارجاع، ردیف مقدار یا نام فیلدی که به چیزی نمی‌رسد."""
        if not refs:
            return []
        codes = {ref.type_code for ref in refs} - self.types.keys()
        if codes:
            self.types |= await self._posting.dimension_types(self._uow, codes)
        named = {ref.value_id for ref in refs if ref.value_id is not None}
        values = await self._posting.dimension_values(self._uow, named) if named else {}
        owned = await self._entity_values(
            {
                (self.types[ref.type_code]["id"], ref.entity_id)
                for ref in refs
                if ref.entity_id is not None and ref.type_code in self.types
            }
        )
        return [self._found(ref, values, owned) for ref in refs]

    def _found(self, ref: DimensionRef, values: Mapping[UUID, Row], owned: Mapping[EntityKey, Row]) -> Row | str:
        kind = self.types.get(ref.type_code)
        if kind is None:
            return "type_code"
        if ref.value_id is not None:
            value, name = values.get(ref.value_id), "value_id"
        else:
            value, name = owned.get((kind["id"], ref.entity_id)) if ref.entity_id is not None else None, "entity_id"
        if value is None or value["type_id"] != kind["id"] or value["company_id"] not in {None, self._company_id}:
            return name
        return value

    async def _entity_values(self, keys: Collection[EntityKey]) -> dict[EntityKey, Row]:
        """مقدار رکوردهای ماژول‌های دیگر. رکوردی که هنوز مقدار ندارد همین‌جا از برچسب ماژول صاحبش ساخته می‌شود (04:CR-04).

        ساخت به ترتیب ثابت است تا دو سند با همان رکوردهای تازه بن‌بست نسازند.
        """
        if not keys:
            return {}
        found: dict[EntityKey, Row] = dict(await self._posting.entity_values(self._uow, keys))
        types = {row["id"]: row for row in self.types.values()}
        missing = sorted(set(keys) - found.keys())
        for type_id, entity_id in missing:
            kind = types[type_id]
            label = await self._label(kind["owner_module"], entity_id)
            if label is None:
                continue
            if self._dry_run:
                found[type_id, entity_id] = _future_value(kind, entity_id)
                continue
            await DimensionService().ensure_value(
                self._uow,
                type_code=kind["code"],
                source_module=kind["owner_module"],
                entity_id=entity_id,
                code=label.code,
                name=label.name,
            )
        if missing and not self._dry_run:
            found |= await self._posting.entity_values(self._uow, missing)
        return found

    async def _label(self, module: str, entity_id: UUID) -> DimensionLabel | None:
        """ماژولی که در این فرایند نیست (شخص تا پیش از فاز ۲) برچسبی ندارد و کاربر خطای همان فیلد را می‌گیرد، نه ۵۰۰."""
        provider = dimension_label_provider.bound(module)
        return None if provider is None else await provider.label(self._uow, entity_id)


class LineResolver:
    """سازندهٔ `VoucherLine`های یک سند. برای هر سند یک نمونه ساخته می‌شود و کش آن با همان سند تمام می‌شود."""

    def __init__(self, uow: UnitOfWork, context: VoucherContext, problems: Problems) -> None:
        self._uow = uow
        self._context = context
        self._problems = problems
        self._posting = PostingRepository()
        self._mapping = MappingRepository()
        self._rate_rows = RateRepository()
        self._dimensions = DimensionResolver(uow, context.company_id, dry_run=context.dry_run)
        self._resolved: dict[tuple[str, Attributes], ResolvedAccount | ProblemError] = {}
        self._defaults: dict[UUID, RowMapping] = {}
        self._accounts: dict[UUID, RowMapping] = {}
        self._rules: dict[UUID, dict[UUID, tuple[str, str]]] = {}
        self._minor_units: dict[str, int | None] = {context.base_currency: context.minor_unit}
        self._rate_types: dict[str | None, RowMapping | None] = {}
        self._rates: dict[tuple[str | None, str], _Rate | ProblemError] = {}

    async def resolve(self, lines: Iterable[PostingLine]) -> list[VoucherLine]:
        """سطرهای بی‌ایراد؛ ایراد بقیه در `problems` است."""
        return await self._run([_Work(f"/lines/{i}", i, line) for i, line in enumerate(lines)], "normal")

    async def rounding(self, line: PostingLine) -> list[VoucherLine]:
        """سطر گرد کردن از همان راه می‌گذرد: حسابی که تفصیلی اجباری دارد یا کنترلی است برای آن پذیرفته نمی‌شود."""
        return await self._run([_Work("/rounding", None, line)], "rounding")

    async def _run(self, works: list[_Work], kind: Literal["normal", "rounding"]) -> list[VoucherLine]:
        await self._check_branches(works)
        await self._load_dimensions(works)
        await self._map_accounts(works)
        await self._load_accounts(works)
        await self._load_money(works)
        lines = []
        for work in works:
            if self._problems.full:
                break
            line = self._voucher_line(work, kind)
            if line is not None:
                lines.append(line)
        return lines

    def _fail(self, work: _Work, suffix: str, code: ErrorCode, **params: Any) -> None:
        work.failed = True
        self._problems.add(work.pointer + suffix, code, **params)

    # ------------------------------------------------------------ شعبه

    async def _check_branches(self, works: Sequence[_Work]) -> None:
        named = {work.line.branch_id for work in works} | {self._context.branch_id}
        named.discard(None)
        if not named:
            return
        known = await self._mapping.branches(self._uow, self._context.company_id, [b for b in named if b is not None])
        if self._context.branch_id is not None and self._context.branch_id not in known:
            self._problems.add("/branch_id", ErrorCode.REFERENCE_NOT_FOUND)
        for work in works:
            if work.line.branch_id is not None and work.line.branch_id not in known:
                self._fail(work, "/branch_id", ErrorCode.REFERENCE_NOT_FOUND)

    def _branch_of(self, work: _Work) -> UUID | None:
        return work.line.branch_id or self._context.branch_id

    # ------------------------------------------------------------ تفصیلی

    async def _load_dimensions(self, works: Sequence[_Work]) -> None:
        refs = [(work, j, ref) for work in works for j, ref in enumerate(work.line.dimensions)]
        found = await self._dimensions.resolve([ref for _, _, ref in refs])
        for (work, j, _), value in zip(refs, found, strict=True):
            suffix = f"/dimensions/{j}"
            if isinstance(value, str):
                self._fail(work, f"{suffix}/{value}", ErrorCode.REFERENCE_NOT_FOUND)
            elif any(other["slot"] == value["slot"] for other, _ in work.dims.values()):
                self._fail(work, suffix, ErrorCode.LEDGER_DIMENSION_INVALID, slot=value["slot"], reason="slot_taken")
            else:
                work.dims[value["type_id"]] = (value, suffix)

    # ------------------------------------------------------------ نگاشت

    async def _map_accounts(self, works: Sequence[_Work]) -> None:
        """کلیدهای نگاشت همهٔ سطرها در یک دستور حل می‌شوند؛ دو سطر با همان ویژگی‌های مؤثر یک بار."""
        keyed = [work for work in works if work.line.account.posting_key is not None]
        if not keyed:
            return
        keys = {work.line.account.posting_key or "" for work in keyed}
        names = await self._posting.condition_names(self._uow, self._context.company_id, keys, self._context.on)
        for work in keyed:
            key = work.line.account.posting_key or ""
            facts = self._facts(work)
            work.asked = (key, tuple(sorted((n, facts[n]) for n in names[key] if n in facts)))
        asked = sorted({work.asked for work in keyed if work.asked is not None} - self._resolved.keys())
        await self._resolve_keys(asked)
        await self._load_defaults()
        for work in keyed:
            found = self._resolved[work.asked] if work.asked is not None else None
            if isinstance(found, ResolvedAccount):
                work.mapped = found
                self._apply_defaults(work, found)
            elif found is not None:
                work.failed = True
                self._problems.copy(f"{work.pointer}/account/posting_key", found)

    def _facts(self, work: _Work) -> dict[str, str]:
        """ویژگی‌های نگاشت: ویژگی درخواست، سپس سطر، سپس آنچه خود سطر می‌گوید (شعبه، ارز، تفصیلی)."""
        facts = dict(self._context.attributes) | work.line.attributes
        branch = self._branch_of(work)
        if branch is not None:
            facts["branch"] = str(branch)
        facts["currency"] = work.line.currency or self._context.base_currency
        codes = {row["id"]: code for code, row in self._dimensions.types.items()}
        return facts | {f"dim:{codes[type_id]}": str(value["id"]) for type_id, (value, _) in work.dims.items()}

    async def _resolve_keys(self, asked: Sequence[tuple[str, Attributes]]) -> None:
        """نخست همه در یک دستور؛ اگر یکی نگاشت ندارد، تک‌تک، تا جای هر ایراد معلوم باشد."""
        if not asked:
            return
        company_id, on = self._context.company_id, self._context.on
        try:
            async with self._uow.savepoint():
                found = await self._posting.resolve_many(
                    self._uow, company_id, on, [(key, dict(attributes)) for key, attributes in asked]
                )
            self._resolved |= dict(zip(asked, found, strict=True))
        except ProblemError as exc:
            if exc.code not in {ErrorCode.LEDGER_MAPPING_MISSING, ErrorCode.LEDGER_MAPPING_AMBIGUOUS}:
                raise
            for key, attributes in asked:
                try:
                    self._resolved[key, attributes] = await MappingService().resolve(
                        self._uow, company_id, key, on, dict(attributes)
                    )
                except ProblemError as failure:
                    self._resolved[key, attributes] = failure

    async def _load_defaults(self) -> None:
        named = {
            UUID(str(value))
            for found in self._resolved.values()
            if isinstance(found, ResolvedAccount)
            for value in found.dimension_defaults.values()
        }
        if named - self._defaults.keys():
            self._defaults |= await self._posting.dimension_values(self._uow, named - self._defaults.keys())

    def _apply_defaults(self, work: _Work, found: ResolvedAccount) -> None:
        """پیش‌فرض قاعده فقط جای خالی را پر می‌کند؛ جایگاهی که سطر با تفصیلی دیگری گرفته دست نمی‌خورد."""
        for raw in found.dimension_defaults.values():
            value = self._defaults[UUID(str(raw))]
            taken = {other["slot"] for other, _ in work.dims.values()}
            if value["slot"] not in taken:
                work.dims[value["type_id"]] = (value, "/account/posting_key")

    # ------------------------------------------------------------ حساب

    async def _load_accounts(self, works: Sequence[_Work]) -> None:
        wanted = {
            account_id
            for work in works
            if (account_id := work.mapped.account_id if work.mapped else work.line.account.account_id) is not None
        } - self._accounts.keys()
        if wanted:
            self._accounts |= await self._posting.accounts(
                self._uow, self._context.company_id, wanted, lock=not self._context.dry_run
            )
            # پس از قفل حساب، تا قاعده‌ای که همین حالا عوض شد دیده شود
            self._rules |= await self._posting.dimension_rules(self._uow, wanted)

    def _check_account(self, work: _Work, account: RowMapping, currency: str) -> None:
        kind, code = self._context.kind, account["code"]
        if account["kind"] != "posting":
            self._fail(work, "/account", ErrorCode.LEDGER_ACCOUNT_NOT_POSTABLE, account=code)
            return
        if kind["skip_line_rules"]:
            return
        if not account["is_active"]:
            self._fail(work, "/account", ErrorCode.LEDGER_ACCOUNT_NOT_POSTABLE, account=code)
        policy = account["posting_policy"]
        controlled = policy == "subledger_only" and self._context.source_module not in account["allowed_source_modules"]
        if not kind["bypass_posting_policy"] and (
            controlled or (policy == "system_only" and kind["origin"] in {"manual", "import"})
        ):
            self._fail(work, "/account", ErrorCode.LEDGER_ACCOUNT_CONTROL_ONLY, account=code)
        allowed = {"base_only": self._context.base_currency, "fixed": account["fixed_currency"]}
        if allowed.get(account["currency_policy"], currency) != currency:
            self._fail(
                work, "/currency", ErrorCode.LEDGER_ACCOUNT_CURRENCY_NOT_ALLOWED, account=code, currency=currency
            )

    def _line_branch(self, work: _Work, account: RowMapping) -> UUID | None:
        """شعبهٔ سطر: خودش، وگرنه شعبهٔ سرسند، مگر حساب شعبه نپذیرد."""
        rule = "optional" if self._context.kind["skip_line_rules"] else account["branch_rule"]
        if rule == "forbidden":
            if work.line.branch_id is not None:
                self._fail(work, "/branch_id", ErrorCode.LEDGER_DIMENSION_INVALID, rule=rule, reason="branch")
            return None
        branch = self._branch_of(work)
        if rule == "required" and branch is None:
            self._fail(work, "/branch_id", ErrorCode.LEDGER_DIMENSION_INVALID, rule=rule, reason="branch")
        return branch

    def _line_dims(self, work: _Work, account: RowMapping) -> tuple[UUID | None, ...]:
        slots: list[UUID | None] = [None] * _SLOTS
        rules = self._rules.get(account["id"], {})
        checked = not self._context.kind["skip_line_rules"]
        for type_id, (value, suffix) in work.dims.items():
            slot = value["slot"]
            slots[slot - 1] = value["id"]
            requirement = rules.get(type_id, ("", "forbidden"))[1]
            reason = self._refusal(work, value) if checked else None
            if reason is not None:
                self._fail(work, suffix, ErrorCode.LEDGER_DIMENSION_INVALID, slot=slot, reason=reason)
            elif checked and requirement == "forbidden":
                self._fail(work, suffix, ErrorCode.LEDGER_DIMENSION_INVALID, slot=slot, rule=requirement, reason="rule")
        if checked:
            for type_id, (code, requirement) in rules.items():
                if requirement == "required" and type_id not in work.dims:
                    self._fail(work, "/dimensions", ErrorCode.LEDGER_DIMENSION_INVALID, rule=requirement, reason=code)
        return tuple(slots)

    def _refusal(self, work: _Work, value: Row) -> str | None:
        if value["is_group"]:
            return "group"
        # سطر تعدیل تسعیر گردش تازه نیست: ماندهٔ ارزی همان تفصیلی را می‌رساند، هرچند پروژه یا شخص دیگر غیرفعال باشد
        if not value["is_active"] and work.line.line_kind != "base_adjustment":
            return "inactive"
        if value["company_id"] not in {None, self._context.company_id}:  # فقط پیش‌فرض قاعدهٔ نگاشت به این‌جا می‌رسد
            return "company"
        return None

    # ------------------------------------------------------------ ارز، نرخ و مبلغ

    async def _load_money(self, works: Sequence[_Work]) -> None:
        """رقم اعشار ارزها، نوع نرخ‌ها و نرخ روز؛ هر کدام یک پرسش، هرچند ارز و نوع نرخ در سند باشد."""
        named = {work.line.currency for work in works if work.line.currency}
        self._minor_units |= await minor_units_of(self._uow, named - self._minor_units.keys())
        foreign = [work.line for work in works if work.line.currency not in {None, self._context.base_currency}]
        codes = {line.rate_type for line in foreign if line.rate_type} - self._rate_types.keys()
        types = await self._rate_rows.types_by_code(self._uow, codes)
        self._rate_types |= {code: types.get(code) for code in codes}
        wanted = {
            (line.rate_type, line.currency)
            for line in foreign
            if line.exchange_rate is None and line.currency and self._minor_units[line.currency] is not None
        } - self._rates.keys()
        if any(code is None for code, _ in wanted) and None not in self._rate_types:
            self._rate_types[None] = await self._default_rate_type()
        await self._load_rates(wanted)

    async def _default_rate_type(self) -> RowMapping | None:
        own = self._context.default_rate_type_id
        if own is not None:
            return await self._rate_rows.type(self._uow, own)
        return await self._rate_rows.default_type(self._uow)

    async def _load_rates(self, wanted: Collection[tuple[str | None, str]]) -> None:
        """نرخ روز با همان ترتیب `FxRateService.convert`: نوع خواسته، پیش‌فرض شرکت، پیش‌فرض کسب‌وکار."""
        active = {code: kind for code, kind in self._rate_types.items() if kind is not None and kind["is_active"]}
        asked = {(active[code]["id"], currency) for code, currency in wanted if code in active}
        base, on = self._context.base_currency, self._context.on
        points = await self._rate_rows.latest_many(self._uow, asked, base, on)
        for code, currency in wanted:
            kind = active.get(code)
            point = None if kind is None else points.get((kind["id"], currency))
            if kind is None or point is None or not point.is_fresh(on, kind["max_staleness_days"]):
                params = {"currency": currency, "last_rate_date": None if point is None else point.rate_date}
                self._rates[code, currency] = ProblemError(ErrorCode.LEDGER_FX_RATE_MISSING, params=params)
            else:
                self._rates[code, currency] = _Rate(point.rate, kind["id"])

    def _money(self, work: _Work) -> _Money | None:
        line, context = work.line, self._context
        currency = line.currency or context.base_currency
        minor = self._minor_units[currency]
        if minor is None:
            self._fail(work, "/currency", ErrorCode.REFERENCE_NOT_FOUND)
            return None
        rate = self._rate_of(work, currency)
        if rate is None:
            return None
        if line.line_kind == "base_adjustment":
            base = line.amount_base or _ZERO
        else:
            base = base_of(line.amount, rate.value, context.minor_unit, context.rounding_mode)
        fault = self._fault(line, currency, minor, base)
        if fault is not None:
            self._bad_amount(work, *fault)
            return None
        return _Money(currency, rate, line.amount, base)

    def _fault(self, line: PostingLine, currency: str, minor: int, base: Decimal) -> tuple[str, str] | None:
        """نخستین ایراد مبلغ: جای آن و دلیل."""
        given, context = line.amount_base, self._context
        checks = [
            (not has_precision(line.amount, minor), "/amount", "precision"),
            (given is not None and not has_precision(given, context.minor_unit), "/amount_base", "precision"),
        ]
        if line.line_kind == "base_adjustment":  # فقط مبلغ پایه دارد (تسعیر)
            allowed = currency != context.base_currency and context.kind["allows_base_only_lines"]
            checks += [
                (not allowed, "/line_kind", "base_only"),
                (bool(line.amount), "/amount", "base_only"),
                (not base, "/amount_base", "zero"),
            ]
        else:
            checks += [
                (not line.amount, "/amount", "zero"),
                (not fits_amount(base), "/amount", "too_large"),
                (given is not None and given != base, "/amount_base", "base_mismatch"),
            ]
        return next(((suffix, reason) for bad, suffix, reason in checks if bad), None)

    def _rate_of(self, work: _Work, currency: str) -> _Rate | None:
        line = work.line
        if currency == self._context.base_currency:
            if line.exchange_rate not in {None, _ONE}:
                self._bad_amount(work, "/exchange_rate", "base_rate")
                return None
            return _Rate(_ONE, None)
        named = self._rate_types.get(line.rate_type) if line.rate_type is not None else None
        if line.rate_type is not None and (named is None or not named["is_active"]):
            self._fail(work, "/rate_type", ErrorCode.REFERENCE_NOT_FOUND)
            return None
        if line.exchange_rate is not None:
            return _Rate(line.exchange_rate, None if named is None else named["id"])
        found = self._rates[line.rate_type, currency]
        if isinstance(found, ProblemError):
            work.failed = True
            self._problems.copy(f"{work.pointer}/currency", found)
            return None
        return found

    def _bad_amount(self, work: _Work, suffix: str, reason: str) -> None:
        number = 0 if work.source is None else work.source + 1
        self._fail(work, suffix, ErrorCode.LEDGER_JOURNAL_LINE_AMOUNT_INVALID, line=number, reason=reason)

    # ------------------------------------------------------------ نتیجه

    def _voucher_line(self, work: _Work, kind: Literal["normal", "rounding"]) -> VoucherLine | None:
        line = work.line
        money = self._money(work)
        account_id = work.mapped.account_id if work.mapped else line.account.account_id
        account = None if account_id is None else self._accounts.get(account_id)
        if account is None:
            if account_id is not None:  # حساب شرکت یا کسب‌وکار دیگر هم همین پاسخ را دارد
                self._fail(work, "/account/account_id", ErrorCode.LEDGER_ACCOUNT_NOT_POSTABLE)
            return None
        self._check_account(work, account, line.currency or self._context.base_currency)
        branch = self._line_branch(work, account)
        dims = self._line_dims(work, account)
        if work.failed or money is None:
            return None
        return VoucherLine(
            source=work.source,
            account_id=account["id"],
            side=line.side,
            currency=money.currency,
            rate=money.rate.value,
            txn=money.txn,
            base=money.base,
            kind="rounding" if kind == "rounding" else line.line_kind,
            is_memo=account["account_type"] == "memo",
            branch_id=branch,
            dims=dims,
            rate_type_id=money.rate.type_id,
            quantity=line.quantity,
            description=line.description,
            posting_key=line.account.posting_key,
            posting_rule_id=None if work.mapped is None else work.mapped.rule_id,
            source_line_ref=line.source_line_ref,
        )


def _future_value(kind: Row, entity_id: UUID) -> dict[Any, Any]:
    """مقداری که ثبت واقعی خواهد ساخت؛ در سنجش بی‌نوشتن به‌جای آن می‌نشیند."""
    return {
        "id": entity_id,
        "type_id": kind["id"],
        "slot": kind["slot"],
        "company_id": None,
        "is_active": True,
        "is_group": False,
    }
