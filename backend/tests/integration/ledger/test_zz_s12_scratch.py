import json, time
import pytest
from datetime import date
from tests.support.golden_cafe import GoldenCafe, golden_cafe
from tests.support.ledger import open_books
from tests.support.vouchers import finalize
from tests.support.http import serving

@pytest.mark.db
async def test_smoke(modules, db, db_router, tenant_a, frozen_clock, monkeypatch, app_settings):
    data = golden_cafe()
    books = await open_books(db, tenant_a, frozen_clock, monkeypatch, packs=tuple(data["industry_packs"]))
    await GoldenCafe(books, data).post()
    finalize(books, date(2026, 6, 21))
    async with serving(app_settings) as edge:
        api = await edge.client(books.tenant.owner)
        async def get(path, **params):
            t = time.perf_counter()
            r = await api.get("/api/v1/ledger" + path, params=params)
            print("\n==", path, params, r.status_code, round((time.perf_counter()-t)*1000), "ms", r.headers.get("x-hk-data-as-of"))
            return r.json()
        c = str(books.company_id)
        r = await get("/reports/trial-balance", company_id=c, columns=8, to="2027-03-20"); 
        if "rows" not in r: print(r)
        else:
            print(json.dumps(r["basis"], ensure_ascii=False, indent=1)); print(json.dumps(r["rows"][0], ensure_ascii=False)); print(r["totals"], r["memo_totals"], r["row_count"])
        for bd in ("branch", "currency"):
            r = await get("/reports/trial-balance", company_id=c, columns=6, to="2027-03-20", breakdown=bd, level=2); print(json.dumps(r, ensure_ascii=False)[:600])
        r = await get("/reports/trial-balance", company_id=c, columns=4, breakdown="dimension", dimension_type_id=str(books.dimension_type("party")), **{"from":"2026-05-03","to":"2026-10-07"}); print(json.dumps(r, ensure_ascii=False)[:900])
        acc = str(books.account("1201"))
        r = await get("/reports/account-ledger", company_id=c, account_id=acc, limit=3, to="2027-03-20"); print(json.dumps(r, ensure_ascii=False)[:3500])
        n = r.get("page", {}).get("next_cursor")
        if n:
            r2 = await get("/reports/account-ledger", company_id=c, account_id=acc, limit=3, to="2027-03-20", cursor=n); print(json.dumps(r2["rows"][0], ensure_ascii=False), r2["page"], r2["carried"])
        r = await get("/reports/account-ledger", company_id=c, account_id=acc, limit=3, to="2027-03-20", from_end=True); print(json.dumps(r, ensure_ascii=False)[-1500:])
        for k in ("legal","operational"):
            r = await get("/reports/journal-book", company_id=c, limit=2, to="2027-03-20", kind=k); print(json.dumps(r, ensure_ascii=False)[:2500])
        r = await get("/reports/general-ledger-book", company_id=c, limit=3, to="2027-03-20"); print(json.dumps(r, ensure_ascii=False)[:2500])
        r = await get("/reports/statements"); print(json.dumps(r, ensure_ascii=False)[:900])
        for code in ("ir.bs","ir.pl","ir.cf"):
            r = await get(f"/reports/statements/{code}", company_id=c, to="2027-03-20"); print(json.dumps(r, ensure_ascii=False)[:1500]); print(r.get("checks"), r.get("unplaced"))
        r = await get("/reports/control-reconciliation", company_id=c, to="2027-03-20"); print(json.dumps(r, ensure_ascii=False)[:2500])
        r = await get("/reports/abnormal-balances", company_id=c, to="2027-03-20"); print(json.dumps(r, ensure_ascii=False)[:1500])
        r = await get(f"/companies/{c}/report-account-map", template_code="ir.bs"); print(json.dumps(r, ensure_ascii=False)[:1500])
