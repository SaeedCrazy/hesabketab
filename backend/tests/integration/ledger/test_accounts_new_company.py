"""شرکت تازه از راه واقعی محصول: فرمان ساخت کسب‌وکار و مسیر HTTP ساخت شرکت (INV-LED-46، INV-LED-50)."""

from __future__ import annotations

from datetime import date
from typing import Any
from uuid import UUID

import pytest
from tests.support.clock import FrozenClock
from tests.support.concurrency import failures, race
from tests.support.database import Database
from tests.support.http import EdgeUnderTest
from tests.support.ledger import Books, at_tehran, once
from tests.support.runtime import rows
from tests.support.tenancy import ControlDesk
from tests.support.tenants import SeedTenant

from hesabketab.app import modules_for
from hesabketab.core.api.tenancy_state import TenantProvisioningService
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.installed import InstalledModules
from hesabketab.kernel.modules import Plane, Role
from hesabketab.registry import resolve_ref

pytestmark = pytest.mark.db


def state_of(db: Database, company_id: UUID) -> dict[str, Any]:
    """آنچه دفتر کل در شرکت ساخته است، شمرده از خود جدول‌ها."""
    counts = {
        "accounts": "SELECT count(*) AS n FROM ledger.account WHERE company_id = %s",
        "keys": "SELECT count(DISTINCT posting_key) AS n FROM ledger.posting_rule WHERE company_id = %s",
        "years": "SELECT count(*) AS n FROM ledger.fiscal_year WHERE company_id = %s",
        "periods": "SELECT count(*) AS n FROM ledger.fiscal_period WHERE company_id = %s",
        "series": "SELECT count(*) AS n FROM core.number_series WHERE company_id = %s AND doc_type = 'ledger.journal'",
        "gaps": "SELECT count(*) AS n FROM ledger.mapping_gaps(%s, '2026-11-22')",
    }
    return {name: rows(db, sql, company_id)[0]["n"] for name, sql in counts.items()}


def expected(db: Database, *templates: str) -> dict[str, Any]:
    accounts = "SELECT count(*) AS n FROM ledger.coa_template_account WHERE template_code = ANY (%s)"
    return {
        "accounts": rows(db, accounts, list(templates))[0]["n"],
        "keys": rows(db, "SELECT count(*) AS n FROM ledger.posting_key")[0]["n"],
        "years": 1, "periods": 12, "series": 1, "gaps": 0,
    }  # fmt: skip


@pytest.mark.inv("INV-LED-46")
async def test_inv_led_46_a_new_business_can_post_its_first_journal(
    modules: None, db: Database, db_router: DbRouter, frozen_clock: FrozenClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """فرمان امضاشدهٔ ساخت با همهٔ ماژول‌های واقعی؛ تحویل دوبارهٔ همان فرمان چیزی نمی‌افزاید."""
    at_tehran(frozen_clock, monkeypatch)
    service = TenantProvisioningService(InstalledModules.of(modules_for(Plane.DATA, Role.WORKER), resolve_ref))
    command = ControlDesk.command(industry_packs=("cafe",))
    ack = await service.handle(command)
    await service.handle(command)
    assert state_of(db, ack.company_id) == expected(db, "ir.general", "ir.cafe")
    types = rows(db, "SELECT code FROM ledger.dimension_type WHERE tenant_id = %s ORDER BY code", command.tenant_id)
    assert {"party", "cost_center", "project"} <= {row["code"] for row in types}
    rates = rows(db, "SELECT code FROM ledger.rate_type WHERE tenant_id = %s AND is_default", command.tenant_id)
    assert [row["code"] for row in rates] == ["official"]


@pytest.mark.inv("INV-LED-46")
@pytest.mark.inv("INV-LED-50")
async def test_inv_led_46_a_company_added_from_the_page(books: Books, edge: EdgeUnderTest) -> None:
    """شرکت دوم از صفحهٔ شرکت‌ها: دفترش همان لحظه آماده است و فهرست کارهای مانده خالی."""
    owner = await edge.client(books.tenant.owner)
    body, key = {"code": "second", "name": "شرکت دوم"}, once()
    made = await owner.post("/api/v1/core/companies", json=body, headers=key)
    assert made.status_code == 201, made.text
    again = await owner.post("/api/v1/core/companies", json=body, headers=key)
    assert again.json() == made.json()
    company = UUID(made.json()["id"])
    assert state_of(books.db, company) == expected(books.db, "ir.general")
    tasks = await owner.get("/api/v1/core/setup-tasks", params={"company_id": str(company)})
    assert (tasks.status_code, tasks.json()["tasks"]) == (200, [])
    second = Books(books.db, books.tenant, company)
    second.post(second.years()[0]["start_date"], [(second.account("7202"), 1, 0), (second.account("6101"), 0, 1)])


@pytest.mark.inv("INV-LED-18", "INV-LED-46")
async def test_inv_led_46_a_company_whose_year_does_not_start_in_farvardin(books: Books, edge: EdgeUnderTest) -> None:
    """سال مالی پس از ساخت نه حذف می‌شود و نه عوض؛ پس سازندهٔ شرکت همان اول بازه‌اش را می‌گوید."""
    owner = await edge.client(books.tenant.owner)

    async def make(code: str, start: str, end: str) -> tuple[int, dict[str, Any]]:
        body = {"code": code, "name": "شرکت", "first_fiscal_year": {"start_date": start, "end_date": end}}
        answer = await owner.post("/api/v1/core/companies", json=body, headers=once())
        return answer.status_code, answer.json()

    status, school = await make("school", "2026-09-23", "2027-09-22")  # اول مهر ۱۴۰۵ تا ۳۱ شهریور ۱۴۰۶
    assert (status, "first_fiscal_year" in school) == (201, False)
    company = Books(books.db, books.tenant, UUID(school["id"]))
    [year], periods = company.years(), company.periods()
    assert (year["code"], year["name"]) == ("1405-1406", "سال مالی ۱۴۰۵-۱۴۰۶")
    assert (year["start_date"], year["end_date"]) == (date(2026, 9, 23), date(2027, 9, 22))
    assert (len(periods), periods[0]["name"], periods[-1]["name"]) == (12, "مهر ۱۴۰۵", "شهریور ۱۴۰۶")
    status, young = await make("young", "2026-11-01", "2027-03-20")  # ثبت‌شده در ۱۰ آبان؛ سال اول کوتاه است
    assert status == 201
    company = Books(books.db, books.tenant, UUID(young["id"]))
    assert [y["code"] for y in company.years()] == ["1405"]
    assert [p["name"] for p in company.periods()] == ["آبان", "آذر", "دی", "بهمن", "اسفند"]

    for wrong in [("2027-09-22", "2026-09-23"), ("1405-07-01", "1406-06-31"), ("2026-09-23", "2028-09-21")]:
        status, problem = await make("wrong", *wrong)
        assert (status, problem["code"]) == (422, "core.validation.failed"), wrong
        assert problem["errors"][0]["pointer"].startswith("/first_fiscal_year"), wrong
    made = rows(books.db, "SELECT code FROM core.company WHERE tenant_id = %s", books.tenant.id)
    assert "wrong" not in {row["code"] for row in made}


async def test_a_business_older_than_the_ledger(edge: EdgeUnderTest, db: Database, tenant_b: SeedTenant) -> None:
    """کسب‌وکاری که پیش از نصب دفتر کل ساخته شده نوع تفصیلی ندارد؛ شرکت تازه‌اش همان‌ها را هم می‌سازد."""
    assert rows(db, "SELECT 1 FROM ledger.dimension_type WHERE tenant_id = %s", tenant_b.id) == []
    owner = await edge.client(tenant_b.owner)
    answer = await owner.post("/api/v1/core/companies", json={"code": "late", "name": "شرکت"}, headers=once())
    assert answer.status_code == 201, answer.text
    assert state_of(db, UUID(answer.json()["id"])) == expected(db, "ir.general")


async def test_companies_made_at_once_do_not_share_a_chart(books: Books, edge: EdgeUnderTest) -> None:
    owner = await edge.client(books.tenant.owner)

    async def make(index: int) -> UUID:
        body = {"code": f"c{index}", "name": f"شرکت {index}"}
        answer = await owner.post("/api/v1/core/companies", json=body, headers=once())
        assert answer.status_code == 201, answer.text
        return UUID(answer.json()["id"])

    results = await race(3, make)
    assert not failures(results)
    wanted = expected(books.db, "ir.general")
    assert [state_of(books.db, company) for company in results if isinstance(company, UUID)] == [wanted] * 3
