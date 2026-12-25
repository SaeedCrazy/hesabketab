"""کدینگ آماده، افزونهٔ صنفی، رونوشت از شرکت دیگر و راه‌اندازی شرکت تازه (INV-LED-46، INV-LED-50)."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from sqlalchemy import text
from tests.support.clock import FrozenClock
from tests.support.concurrency import failures, race
from tests.support.database import Database
from tests.support.ledger import NOWRUZ_1405, RENT, SALES, Books, add_company, fields, open_books, refusal
from tests.support.tenants import SeedTenant, ctx_for

from hesabketab.core.api import CompanyInput, NumberingService, ReadinessService
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.ledger.api.accounts import AccountCreate, AccountService, AccountUpdate
from hesabketab.ledger.api.company import CoaLevelsIn, CoaLevelsOut, CompanyConfigPatch, CompanyConfigService
from hesabketab.ledger.api.dimensions import DimensionService, DimensionValueCreate
from hesabketab.ledger.api.mapping import MappingService, PostingRuleIn
from hesabketab.ledger.jobs.setup import provision_company

pytestmark = pytest.mark.db
ACCOUNTS = AccountService()
DIMENSIONS = DimensionService()
MAPPING = MappingService()
TEMPLATE = "SELECT count(*) AS n FROM ledger.coa_template_account WHERE template_code = %s AND template_version = 1"
KEYS = "SELECT count(*) AS n FROM ledger.posting_key"


def counted(books: Books, sql: str, *params: object) -> int:
    n: int = books.rows(sql, *params)[0]["n"]
    return n


def other(books: Books) -> Books:
    return Books(books.db, books.tenant, add_company(books.db, books.tenant))


def levels_in(levels: CoaLevelsOut) -> CoaLevelsIn:
    return CoaLevelsIn(code_mode=levels.code_mode, levels=levels.levels)


# ---------------------------------------------------------------- شرکت تازه


@pytest.mark.inv("INV-LED-46")
@pytest.mark.inv("INV-LED-50")
async def test_inv_led_46_a_new_company_starts_ready(books: Books) -> None:
    """همهٔ حساب‌ها و کلیدهای کاتالوگ، سال شمسی جاری با دوازده دوره، سری سند و فهرست خالی کارهای مانده."""
    accounts = counted(books, "SELECT count(*) AS n FROM ledger.account WHERE company_id = %s", books.company_id)
    assert accounts == counted(books, TEMPLATE, "ir.general") > 100
    mapped = (
        "SELECT count(DISTINCT posting_key) AS n FROM ledger.posting_rule WHERE company_id = %s AND conditions = '{}'"
    )
    assert counted(books, mapped, books.company_id) == counted(books, KEYS) > 90
    [year] = books.years()
    assert (year["code"], year["name"]) == ("1405", "سال مالی ۱۴۰۵")
    assert (year["start_date"], year["end_date"]) == (NOWRUZ_1405, date(2027, 3, 20))
    assert (year["status"], year["opening_state"], year["base_currency"]) == ("open", "pending", "IRR")
    assert [p["name"] for p in books.periods()][:2] == ["فروردین", "اردیبهشت"]
    assert {p["status"] for p in books.periods()} == {"open"}
    [series] = books.rows("SELECT * FROM core.number_series WHERE company_id = %s", books.company_id)
    assert (series["doc_type"], series["reset_policy"], series["is_default"]) == ("ledger.journal", "fiscal_year", True)
    async with books.read() as uow:
        assert await ReadinessService().setup_tasks(uow, books.company_id) == []
        assert await MAPPING.readiness(uow, books.company_id) == []
    # و نخستین سند همان لحظه ثبت می‌شود
    books.post(NOWRUZ_1405, [(books.account(RENT), 100, 0), (books.account(SALES), 0, 100)])


async def test_running_the_company_hook_again_changes_nothing(books: Books) -> None:
    before = (len(books.audited()), books.years(), books.rows("SELECT * FROM core.number_series ORDER BY id"))
    async with books.write() as uow:
        await provision_company(uow, CompanyInput(company_id=books.company_id, code="main", name="شرکت"))
    assert (len(books.audited()), books.years(), books.rows("SELECT * FROM core.number_series ORDER BY id")) == before


@pytest.mark.parametrize(
    ("moment", "code", "first", "last", "days"),
    [
        # ۲۰:۲۹ و ۲۰:۳۱ UTC روز ۲۰ مارس ۲۰۲۵: نیمه‌شب تهران میان این دو است؛ ۳۰ اسفند ۱۴۰۳ کبیسه و اول فروردین ۱۴۰۴
        (datetime(2025, 3, 20, 20, 29, tzinfo=UTC), "1403", date(2024, 3, 20), date(2025, 3, 20), 366),
        (datetime(2025, 3, 20, 20, 31, tzinfo=UTC), "1404", date(2025, 3, 21), date(2026, 3, 20), 365),
        (datetime(2030, 3, 20, 20, 29, tzinfo=UTC), "1408", date(2029, 3, 20), date(2030, 3, 20), 366),
        (datetime(2030, 3, 20, 20, 31, tzinfo=UTC), "1409", date(2030, 3, 21), date(2031, 3, 20), 365),
    ],
)
async def test_the_first_year_is_the_year_in_tehran(
    modules: None, db: Database, db_router: DbRouter, tenant_b: SeedTenant, monkeypatch: pytest.MonkeyPatch,
    moment: datetime, code: str, first: date, last: date, days: int,
) -> None:  # fmt: skip
    books = await open_books(db, tenant_b, FrozenClock(moment), monkeypatch)
    [year] = books.years()
    assert (year["code"], year["start_date"], year["end_date"]) == (code, first, last)
    periods = books.periods()
    assert len(periods) == 12
    assert (periods[0]["start_date"], periods[-1]["end_date"]) == (first, last)
    assert (last - first).days + 1 == days


async def test_the_trade_of_the_business_adds_its_accounts(
    modules: None, db: Database, db_router: DbRouter, tenant_b: SeedTenant, frozen_clock: FrozenClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    books = await open_books(db, tenant_b, frozen_clock, monkeypatch, packs=("cafe", "unknown_trade"))
    applied = books.rows(
        "SELECT template_code FROM ledger.coa_extension_applied WHERE company_id = %s", books.company_id
    )
    assert [row["template_code"] for row in applied] == ["ir.cafe"]
    accounts = counted(books, "SELECT count(*) AS n FROM ledger.account WHERE company_id = %s", books.company_id)
    assert accounts == counted(books, TEMPLATE, "ir.general") + counted(books, TEMPLATE, "ir.cafe")


# ---------------------------------------------------------------- قالب و افزونه


@pytest.mark.inv("INV-LED-46")
async def test_inv_led_46_an_extension_applies_once_and_only_on_its_base(books: Books) -> None:
    size = counted(books, TEMPLATE, "ir.cafe")
    async with books.write() as uow:
        assert await ACCOUNTS.apply_extension(uow, books.company_id, "ir.cafe", 1) == size > 0
        assert await ACCOUNTS.apply_extension(uow, books.company_id, "ir.cafe", 1) == 0  # بار دوم بی‌اثر
    assert len(books.audits("ledger.coa.extension_applied")) == 1
    empty = other(books)
    cases = [
        (books, "ir.general", "template_is_base"),
        (books, "ir.nothing", "template_not_found"),
        (empty, "ir.cafe", "other_base_template"),
    ]
    async with books.write() as uow:
        for target, code, reason in cases:
            refused = await refusal(uow, ACCOUNTS.apply_extension(uow, target.company_id, code, 1))
            assert refused is not None
            assert (refused.code, refused.params) == (ErrorCode.LEDGER_COA_TEMPLATE_NOT_APPLICABLE, {"reason": reason})


@pytest.mark.inv("INV-LED-46")
async def test_inv_led_46_a_template_needs_an_empty_company(books: Books) -> None:
    async with books.write() as uow:
        for code, reason in [
            ("ir.general", "chart_not_empty"), ("ir.cafe", "template_is_extension"), ("ir.x", "template_not_found"),
        ]:  # fmt: skip
            refused = await refusal(uow, ACCOUNTS.apply_template(uow, books.company_id, code, 1))
            assert refused is not None
            assert refused.params == {"reason": reason}
    assert len(books.audits("ledger.coa.template_applied")) == 1


@pytest.mark.inv("INV-LED-46")
async def test_inv_led_46_two_people_apply_the_template_at_once(books: Books) -> None:
    empty = other(books)

    async def apply(_index: int) -> int:
        async with empty.write() as uow:
            return await ACCOUNTS.apply_template(uow, empty.company_id, "ir.general", 1)

    results = await race(4, apply)
    size = counted(books, TEMPLATE, "ir.general")
    assert [r for r in results if not isinstance(r, Exception)] == [size]
    assert all(
        isinstance(e, ProblemError) and e.code is ErrorCode.LEDGER_COA_TEMPLATE_NOT_APPLICABLE
        for e in failures(results)
    )
    assert counted(books, "SELECT count(*) AS n FROM ledger.account WHERE company_id = %s", empty.company_id) == size


@pytest.mark.inv("INV-LED-46")
async def test_inv_led_46_only_the_modules_in_use_must_be_mapped(books: Books) -> None:
    """قالبی که کلید یکی از ماژول‌های خواسته را ندارد هیچ حسابی نمی‌سازد و نام کلیدها را می‌گوید."""
    empty = other(books)
    with books.db.admin() as conn:  # قالب ناقص آزمون؛ قالب محصول همهٔ کلیدها را دارد
        conn.execute("SET LOCAL session_replication_role = replica")
        for table in ("coa_template", "coa_template_account", "coa_template_posting_rule"):
            names = conn.execute(
                "SELECT string_agg(quote_ident(column_name), ', ' ORDER BY ordinal_position)"
                " FROM information_schema.columns WHERE table_schema = 'ledger' AND table_name = %s"
                " AND column_name NOT IN ('code', 'template_code') OR table_schema = 'ledger' AND table_name = %s"
                " AND table_name <> 'coa_template' AND column_name = 'code'",
                (table, table),
            ).fetchone()
            assert names is not None
            key = "code" if table == "coa_template" else "template_code"
            where = " AND posting_key <> 'sales.discount'" if table == "coa_template_posting_rule" else ""
            conn.execute(
                f"INSERT INTO ledger.{table} ({key}, {names[0]}) SELECT 'ir.partial', {names[0]} FROM ledger.{table}"
                f" WHERE {key} = 'ir.general' {where} ON CONFLICT DO NOTHING"
            )
    async with books.write() as uow:
        refused = await refusal(uow, ACCOUNTS.apply_template(uow, empty.company_id, "ir.partial", 1))
        assert refused is not None
        assert refused.code is ErrorCode.LEDGER_COA_TEMPLATE_COVERAGE
        assert refused.params == {"keys": ["sales.discount"]}
        coverage = await MAPPING.check_template(uow, "ir.partial", 1, ["sales", "tax"])
        assert coverage.missing_keys == ["sales.discount"]
        assert await ACCOUNTS.apply_template(uow, empty.company_id, "ir.partial", 1, modules=["treasury"]) > 100
    async with books.write() as uow:  # روشن کردن فروش تا نگاشت آن کامل نشود رد می‌شود
        refused = await refusal(uow, MAPPING.enable_module(uow, empty.company_id, "sales"))
        assert refused is not None
        assert (refused.code, refused.params["keys"]) == (ErrorCode.LEDGER_MAPPING_SETUP_REQUIRED, ["sales.discount"])
        [task] = await MAPPING.readiness(uow, empty.company_id, modules=["sales"])
        assert refused.params["tasks"] == [task.model_dump(mode="json")]  # همان پیشنهاد و علت، بی درخواست دوم
        assert (task.posting_key, task.problem) == ("sales.discount", "unmapped")
        rule = PostingRuleIn(posting_key="sales.discount", account_id=empty.account("6104"))
        await MAPPING.create_rule(uow, empty.company_id, rule)
        await MAPPING.enable_module(uow, empty.company_id, "sales")
        await MAPPING.enable_module(uow, empty.company_id, "sales")  # دوباره بی‌اثر
    assert len(books.audits("ledger.mapping.module_enabled")) == 1


async def test_an_unknown_module_is_refused(books: Books) -> None:
    empty = other(books)
    async with books.write() as uow:
        refused = await refusal(
            uow, ACCOUNTS.apply_template(uow, empty.company_id, "ir.general", 1, modules=["saless"])
        )
        assert refused is not None
        assert fields(refused)[0].pointer == "/modules/0"
        for call in (
            MAPPING.readiness(uow, books.company_id, modules=["saless"]),
            MAPPING.readiness(uow, books.company_id, keys=["sales.revenu"]),
        ):
            assert await refusal(uow, call) is not None


# ---------------------------------------------------------------- جایگزینی و رونوشت


async def test_an_unused_chart_can_be_replaced(books: Books) -> None:
    async with books.write() as uow:
        size = await ACCOUNTS.apply_template(uow, books.company_id, "ir.general", 1, replace_unused=True)
    assert size == counted(books, TEMPLATE, "ir.general")
    books.post(NOWRUZ_1405, [(books.account(RENT), 100, 0), (books.account(SALES), 0, 100)])
    async with books.write() as uow:
        refused = await refusal(
            uow, ACCOUNTS.apply_template(uow, books.company_id, "ir.general", 1, replace_unused=True)
        )
        assert refused is not None
        assert refused.params == {"reason": "chart_in_use"}


async def test_a_copied_chart_leaves_what_belongs_to_the_source(books: Books) -> None:
    """حساب خود کاربر، قاعدهٔ بُعد و نگاشتش می‌آیند؛ قاعدهٔ شعبهٔ مبدأ نمی‌آید."""
    target = other(books)
    async with books.write() as uow:
        own = await ACCOUNTS.create(
            uow, AccountCreate(company_id=books.company_id, parent_id=books.account("72"), code="7240", name="پذیرایی")
        )
        await ACCOUNTS.set_dimension_rules(uow, own.id, {"cost_center": "required"})
        await MAPPING.create_rule(
            uow, books.company_id,
            PostingRuleIn(posting_key="purchase.expense", account_id=own.id, conditions={"attr:kind": "food"}),
        )  # fmt: skip
        await MAPPING.create_rule(
            uow, books.company_id,
            PostingRuleIn(
                posting_key="purchase.expense", account_id=own.id, conditions={"branch": str(books.tenant.branch_id)}
            ),
        )  # fmt: skip
    async with books.write() as uow:
        done = await ACCOUNTS.copy_chart(uow, books.company_id, target.company_id)
    assert done.accounts_added == counted(books, TEMPLATE, "ir.general") + 1
    assert (done.rules_skipped, done.dimension_defaults_dropped) == (1, 0)
    [event] = [e["payload"] for e in books.events("ledger.coa.changed") if e["company_id"] == target.company_id]
    assert event == {"company_id": str(target.company_id), "change": "copied"}
    copied = target.account("7240")
    assert copied != own.id
    async with books.read() as uow:
        assert (await ACCOUNTS.dimension_rules(uow, copied)).rules == {"cost_center": "required"}
        found = await MAPPING.resolve(uow, target.company_id, "purchase.expense", NOWRUZ_1405, {"attr:kind": "food"})
        assert found.account_id == copied
        assert await MAPPING.readiness(uow, target.company_id) == []
    branch_rules = "SELECT count(*) AS n FROM ledger.posting_rule WHERE company_id = %s AND conditions ? 'branch'"
    assert counted(books, branch_rules, books.company_id) == 1
    assert counted(books, branch_rules, target.company_id) == 0
    crossed = (
        "SELECT count(*) AS n FROM ledger.account a JOIN ledger.account p ON p.id = a.parent_id"
        " WHERE a.company_id <> p.company_id"
    )
    assert counted(books, crossed) == 0


@pytest.mark.inv("INV-LED-46")
async def test_inv_led_46_a_copy_keeps_the_trade_and_drops_private_defaults(books: Books) -> None:
    """افزونهٔ مبدأ در مقصد هم اعمال‌شده است؛ تفصیلی پیش‌فرضی که مال یک شرکت است نمی‌آید و شمرده می‌شود."""
    target, cost_center = other(books), books.dimension_type("cost_center")
    async with books.write() as uow:
        await ACCOUNTS.apply_extension(uow, books.company_id, "ir.cafe", 1)
        shared, private = [
            await DIMENSIONS.create_value(
                uow, DimensionValueCreate(type_id=cost_center, code=code, name=code, company_id=company)
            )
            for code, company in (("shared", None), ("private", books.company_id))
        ]
        for kind, value in (("shared", shared), ("private", private)):
            await MAPPING.create_rule(
                uow, books.company_id,
                PostingRuleIn(
                    posting_key="purchase.expense", account_id=books.account(RENT),
                    conditions={"attr:kind": kind}, dimension_defaults={"cost_center": value},
                ),
            )  # fmt: skip
    async with books.write() as uow:
        done = await ACCOUNTS.copy_chart(uow, books.company_id, target.company_id)
    assert (done.rules_skipped, done.dimension_defaults_dropped) == (0, 1)
    [audit] = books.audits("ledger.coa.copied")
    assert (audit["details"]["rules_added"], audit["details"]["dimension_defaults_dropped"]) == (done.rules_added, 1)
    kept = books.rows(
        "SELECT conditions ->> 'attr:kind' AS kind, dimension_defaults FROM ledger.posting_rule"
        " WHERE company_id = %s AND posting_key = 'purchase.expense' AND conditions ? 'attr:kind' ORDER BY 1",
        target.company_id,
    )
    assert [(row["kind"], row["dimension_defaults"]) for row in kept] == [
        ("private", {}), ("shared", {"cost_center": str(shared)}),
    ]  # fmt: skip
    async with books.write() as uow:  # همان افزونه بار دوم بی‌اثر است، نه «حساب هم‌کد»
        [extension] = (await CompanyConfigService().get(uow, target.company_id)).extensions
        assert (extension.template_code, extension.accounts_added) == ("ir.cafe", counted(books, TEMPLATE, "ir.cafe"))
        assert await ACCOUNTS.apply_extension(uow, target.company_id, "ir.cafe", 1) == 0
        assert await MAPPING.readiness(uow, target.company_id) == []


@pytest.mark.inv("INV-LED-46")
@pytest.mark.parametrize("what", ["the account", "its parent"])
async def test_inv_led_46_an_extension_never_uses_an_inactive_account(books: Books, what: str) -> None:
    """کاربر حساب «۷۱۰۴» خودش را ساخته و خاموش کرده است: افزونهٔ کافه نگاشت «بهای منو» را به آن نمی‌بندد."""
    async with books.write() as uow:
        command = AccountCreate(
            company_id=books.company_id, parent_id=books.account("71"), code="7104", name="بهای منو"
        )
        own = await ACCOUNTS.create(uow, command)
        own = await ACCOUNTS.update(uow, own.id, AccountUpdate(is_active=what != "the account"), own.row_version)
    if what == "its parent":  # هیچ راه برنامه گروه دارای زیرمجموعهٔ فعال را خاموش نمی‌کند؛ دادهٔ قدیمی
        with books.db.admin() as conn:
            conn.execute("SET LOCAL session_replication_role = replica")
            conn.execute("DELETE FROM ledger.account WHERE id = %s", (own.id,))
            conn.execute("UPDATE ledger.account SET is_active = false WHERE id = %s", (books.account("71"),))
    async with books.write() as uow:
        refused = await refusal(uow, ACCOUNTS.apply_extension(uow, books.company_id, "ir.cafe", 1))
        assert refused is not None
        assert refused.code is ErrorCode.LEDGER_COA_TEMPLATE_NOT_APPLICABLE
        blocking = "7104" if what == "the account" else "71"
        assert refused.params == {"reason": "conflicting_accounts", "accounts": [blocking]}
        if what == "the account":
            await ACCOUNTS.update(uow, own.id, AccountUpdate(is_active=True), own.row_version)
            added = await ACCOUNTS.apply_extension(uow, books.company_id, "ir.cafe", 1)
            assert added == counted(books, TEMPLATE, "ir.cafe") - 1
    applied = "SELECT count(*) AS n FROM ledger.coa_extension_applied WHERE company_id = %s"
    assert counted(books, applied, books.company_id) == (1 if what == "the account" else 0)


async def test_a_refused_extension_names_every_account_in_its_way(books: Books) -> None:
    """کاربر باید بداند کدام حساب را درست کند: حساب هم‌کد با شکل دیگر، و حسابی که همان کلید به آن بسته است."""
    [rule] = books.rows("SELECT * FROM ledger.coa_template_posting_rule WHERE template_code = 'ir.cafe'")
    async with books.write() as uow:
        group = AccountCreate(
            company_id=books.company_id, parent_id=books.account("71"), code="7104", name="بهای منو", kind="group"
        )
        await ACCOUNTS.create(uow, group)
        own = PostingRuleIn(
            posting_key=rule["posting_key"], account_id=books.account(RENT),
            priority=rule["priority"], conditions=rule["conditions"],
        )  # fmt: skip
        await MAPPING.create_rule(uow, books.company_id, own)
    async with books.write() as uow:
        refused = await refusal(uow, ACCOUNTS.apply_extension(uow, books.company_id, "ir.cafe", 1))
    assert refused is not None
    assert refused.params == {"reason": "conflicting_accounts", "accounts": sorted(["7104", RENT])}


async def test_a_whole_chart_is_told_once(books: Books) -> None:
    """کش کدینگ و نگاشت با یک رویداد کهنه می‌شود، نه با هیچ و نه با صدها رویداد."""
    async with books.write() as uow:
        await ACCOUNTS.apply_extension(uow, books.company_id, "ir.cafe", 1)
        await ACCOUNTS.apply_extension(uow, books.company_id, "ir.cafe", 1)
    told = [e for e in books.events("ledger.coa.changed") if e["company_id"] == books.company_id]
    assert [e["payload"]["change"] for e in told] == ["template_applied", "extension_applied"]
    assert {e["aggregate_type"] for e in told} == {"ledger.company_config"}
    assert books.events("ledger.account.changed") == []


async def test_copies_that_make_no_sense_are_refused(books: Books) -> None:
    empty = other(books)
    async with books.write() as uow:
        for source, target, reason in [
            (books.company_id, books.company_id, "same_company"),
            (empty.company_id, books.company_id, "source_has_no_chart"),
        ]:
            refused = await refusal(uow, ACCOUNTS.copy_chart(uow, source, target))
            assert refused is not None
            assert refused.params == {"reason": reason}


async def test_a_chart_brought_from_another_program_has_free_codes(books: Books) -> None:
    """انتقال: فقط سطح و پیکربندی، و کد آزاد. تا نگاشت کلیدهای لازم نیاید شرکت آماده نیست و عملیات حساب پیدا نمی‌کند."""
    empty = other(books)
    async with books.write() as uow:
        added = await ACCOUNTS.apply_template(uow, empty.company_id, "ir.general", 1, keep_legacy=True, modules=[])
        assert added == 0
        assert (await CompanyConfigService().get(uow, empty.company_id)).code_mode == "free"
        root = await ACCOUNTS.create(
            uow, AccountCreate(company_id=empty.company_id, code="A-7", name="گروه قدیمی", kind="group",
                               account_type="equity", legacy_code="7/1", legacy_system="old_soft"),
        )  # fmt: skip
        assert root.legacy_code == "7/1"
    async with books.read() as uow:
        required = {row["key"] for row in books.rows("SELECT key FROM ledger.posting_key WHERE is_required")}
        assert {task.posting_key for task in await MAPPING.readiness(uow, empty.company_id)} == required
        assert [task.code for task in await ReadinessService().setup_tasks(uow, empty.company_id)] == [
            "ledger.fiscal_year", "ledger.mapping",
        ]  # fmt: skip
        with pytest.raises(ProblemError) as caught:
            await MAPPING.resolve(uow, empty.company_id, "ledger.rounding", NOWRUZ_1405, {})
    assert caught.value.code is ErrorCode.LEDGER_MAPPING_MISSING


# ---------------------------------------------------------------- پیکربندی شرکت


async def test_levels_change_only_while_codes_fit(books: Books) -> None:
    service = CompanyConfigService()
    async with books.write() as uow:
        now = await service.levels(uow, books.company_id)
        longer = now.model_copy(
            update={"levels": [*now.levels[:-1], now.levels[-1].model_copy(update={"segment_length": 3})]}
        )
        refused = await refusal(uow, service.set_levels(uow, books.company_id, levels_in(longer), now.row_version))
        assert refused is not None
        assert refused.code is ErrorCode.LEDGER_COA_LEVELS_IN_USE
        extra = now.levels[-1].model_copy(update={"level_no": 4, "name_fa": "تفصیلی ثابت", "segment_length": 3})
        deeper = now.model_copy(update={"levels": [*now.levels, extra]})
        changed = await service.set_levels(uow, books.company_id, levels_in(deeper), now.row_version)
        assert [level.level_no for level in changed.levels] == [1, 2, 3, 4]
        await uow.session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))


async def test_the_configuration_of_a_company(books: Books) -> None:
    service = CompanyConfigService()
    async with books.write() as uow:
        now = await service.get(uow, books.company_id)
        assert (now.coa_template_code, now.fx_rounding_mode) == ("ir.general", "half_up")
        patch = CompanyConfigPatch(fx_rounding_mode="half_even")
        assert (await service.update(uow, books.company_id, patch, now.row_version)).fx_rounding_mode == "half_even"
        late = CompanyConfigPatch(fx_rounding_mode="truncate")  # نسخه‌ای که خوانده بود دیگر نیست
        refused = await refusal(uow, service.update(uow, books.company_id, late, now.row_version))
        assert refused is not None
        assert refused.code is ErrorCode.CONCURRENCY_STALE
    [row] = books.audits("ledger.company_config.updated")
    assert row["details"]["changes"]["fx_rounding_mode"] == ["half_up", "half_even"]


async def test_the_number_series_follows_the_fiscal_year(books: Books, frozen_clock: FrozenClock) -> None:
    async with unit_of_work(ctx_for(books.tenant.owner), TxMode.WRITE) as uow:
        number = await NumberingService().allocate(
            uow, company_id=books.company_id, doc_type="ledger.journal", doc_id=books.company_id, doc_date=NOWRUZ_1405
        )
    assert (number.value, number.period_key) == (1, f"fy:{books.years()[0]['id']}")
