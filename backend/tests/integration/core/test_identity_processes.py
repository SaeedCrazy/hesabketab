"""ورود روی دو فرایند واقعی `hk serve` با یک پایگاه داده: هر درخواست به فرایندی می‌رسد که قبلی را ندیده است."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest
from tests.support.authz import assign, new_role
from tests.support.database import Database
from tests.support.identity import PASSWORD, WIDE, Browser, Person, enter, person
from tests.support.problems import without_ids
from tests.support.tenants import SeedTenant

from hesabketab.core.infra.identity_cache import CACHE_TTL_S
from hesabketab.integrations.api.sms import DEV_SMS_LOG
from hesabketab.kernel.ratelimit.model import RateClass

pytestmark = pytest.mark.db

NEW_PASSWORD = "کوه و کتاب و دریا ۷۷"
LIMITS = {name: WIDE for name in RateClass if name.fail_closed}


def spawn(db: Database, folder: Path, port: int, **environment: str) -> subprocess.Popen[bytes]:
    base = {
        "HK_DEPLOYMENT": "dev",
        "HK_HTTP__TRUSTED_PROXIES": "[]",
        "HK_HTTP__RATE_LIMITS": json.dumps(LIMITS),
        "HK_OBJECT_STORE__FS_ROOT": str(folder / "data" / "objects"),
        "HK_DB__URL_PRIMARY": "env://HK_T_APP_DSN",
        "HK_DB__URL_DISPATCHER": "env://HK_T_DISPATCHER_DSN",
        "HK_T_APP_DSN": db.dsn("hk_app"),
        "HK_T_DISPATCHER_DSN": db.dsn("hk_dispatcher"),
    }
    inherited = {k: v for k, v in os.environ.items() if not k.startswith("HK_")}
    with (folder / f"{port}.log").open("wb") as log:
        return subprocess.Popen(  # noqa: S603 — همین برنامه با آرگومان‌های آزمون
            [sys.executable, "-m", "hesabketab.cli", "serve", "--host", "127.0.0.1", "--port", str(port)],
            cwd=Path(__file__).parents[3],
            env=inherited | base | environment,
            stdout=log,
            stderr=subprocess.STDOUT,
        )


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@pytest.fixture
def ports(db: Database, tmp_path: Path) -> Iterator[tuple[int, int]]:
    first, second = free_port(), free_port()
    processes = {port: spawn(db, tmp_path, port) for port in (first, second)}
    try:
        for port, process in processes.items():
            for _ in range(300):
                assert process.poll() is None, (tmp_path / f"{port}.log").read_text()[-4000:]
                with socket.socket() as attempt:
                    if attempt.connect_ex(("127.0.0.1", port)) == 0:
                        break
                time.sleep(0.1)
            else:
                pytest.fail((tmp_path / f"{port}.log").read_text()[-4000:])
        yield first, second
    finally:
        for process in processes.values():
            process.kill()
            process.wait()


class TwoServers:
    """یک مرورگر با یک ظرف کوکی که درخواست‌هایش میان دو فرایند پخش می‌شود."""

    def __init__(self, first: httpx.AsyncClient, second: httpx.AsyncClient, sms_log: Path) -> None:
        self.clients = (first, second)
        self._sms_log = sms_log

    def browser(self, tenant: SeedTenant, at: int = 0) -> Browser:
        return Browser(self.clients[at], f"{tenant.ref.slug}.localhost")

    def at(self, browser: Browser, index: int) -> Browser:
        browser.http = self.clients[index]
        return browser

    def copy(self, browser: Browser, index: int) -> Browser:
        other = Browser(self.clients[index], browser.host)
        other.cookies = dict(browser.cookies)
        return other

    async def code_for(self, who: Person) -> str:
        """آخرین کد پیامک‌شده به این شماره؛ ارسال پس از پاسخ در پس‌زمینه است."""
        for _ in range(100):
            with contextlib.suppress(FileNotFoundError):
                lines = [json.loads(line) for line in self._sms_log.read_text().splitlines()]
                codes = [str(line["params"]["code"]) for line in lines if line["to"] == who.phone]
                if codes:
                    return codes[-1]
            await asyncio.sleep(0.05)
        pytest.fail("no SMS was sent")


@pytest.fixture
async def servers(ports: tuple[int, int], tmp_path: Path) -> AsyncIterator[TwoServers]:
    first, second = (
        httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=30) for port in ports
    )
    async with first, second:
        yield TwoServers(first, second, tmp_path / "data" / DEV_SMS_LOG)


async def status_of(browser: Browser) -> int:
    return (await browser.get("/me")).status_code


async def known(browser: Browser) -> bool:
    """آیا این فرایند نشست را می‌شناسد؟ `/me` همیشه ردیف تازه می‌خواند؛ این مسیر برای کسی که نقشی دارد فقط به کش نشست تکیه
    می‌کند. کسی که هیچ نقشی ندارد هنگام رد شدن هم نشستش از نو خوانده می‌شود."""
    status = (await browser.get("/core/members")).status_code
    assert status in {200, 401}
    return status == 200


async def test_login_and_handoff_cross_the_processes(
    servers: TwoServers, db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    who = person(db, tenant_a)
    enter(db, tenant_b, who.user_id)
    browser = servers.browser(tenant_a)
    asked = await browser.post("/auth/otp/request", {"purpose": "login", "phone": who.phone})
    assert asked.status_code == 202, asked.text
    code = await servers.code_for(who)
    entered = await servers.at(browser, 1).post(
        "/auth/otp/verify", {"challenge": asked.json()["challenge"], "code": code}
    )
    assert (entered.status_code, entered.json()["status"]) == (200, "ok"), entered.text
    assert code not in without_ids(json.dumps(asked.json()))
    assert (await servers.at(browser, 0).get("/me")).json()["tenant"]["id"] == str(tenant_a.id)

    switched = await browser.post("/auth/switch-tenant", {"tenant_id": str(tenant_b.id)})
    assert switched.json()["status"] == "handoff", switched.text
    claim = {"handoff_token": switched.json()["handoff_token"]}
    there = servers.browser(tenant_b, at=1)
    assert there.host != browser.host
    assert (await there.post("/auth/session-handoff", claim)).status_code == 200
    assert (await servers.browser(tenant_b).post("/auth/session-handoff", claim)).status_code == 401  # یک‌بار
    for index in (0, 1):
        assert (await servers.at(there, index).get("/me")).json()["tenant"]["id"] == str(tenant_b.id)
        assert (await servers.at(browser, index).get("/me")).json()["tenant"]["id"] == str(tenant_a.id)
        assert await status_of(servers.copy(browser, index)) == 200
    crossed = servers.copy(browser, 1)  # کوکی یک میزبان روی میزبان دیگر راهی به داده‌اش نیست
    crossed.host = there.host
    assert (await crossed.get("/core/members")).status_code in {401, 403, 404}


@pytest.mark.serial
@pytest.mark.inv("INV-IAM-16")
async def test_inv_iam_16_logout_everywhere_reaches_a_process_that_cached_the_session(
    servers: TwoServers, db: Database, tenant_a: SeedTenant
) -> None:
    """فرایند دوم نشست را در کش دارد: تا ۳۰ ثانیه می‌شناسدش، ولی کار حساس و `/me` همان لحظه رد می‌شود و سپس همه‌چیز."""
    who = person(db, tenant_a)
    assign(db, tenant_a, who.membership_id, new_role(db, tenant_a, "core.member.read"))
    here, office, phone = (servers.browser(tenant_a) for _ in range(3))
    for browser in (here, office, phone):
        assert (await browser.login(who)).json()["status"] == "ok"
    for browser in (office, phone):
        assert await known(servers.at(browser, 1))  # اکنون در کش فرایند دوم

    assert (await here.post("/auth/logout-all")).status_code == 204
    started = time.monotonic()
    assert here.token is None
    assert not await known(servers.copy(office, 0))  # فرایندی که کار را انجام داد هیچ درنگی ندارد
    assert await known(office)  # همین پاسخ نشان می‌دهد کش در کار است
    assert await status_of(office) == 401
    change = {"old_password": PASSWORD, "new_password": NEW_PASSWORD}
    assert (await office.post("/auth/password/change", change)).status_code == 401
    while await known(phone):
        assert time.monotonic() - started < CACHE_TTL_S + 1
        await asyncio.sleep(0.5)
    assert not await known(office)
    assert (await servers.at(here, 1).login(who)).status_code == 200  # رمز دست نخورده و ورود تازه آزاد است


@pytest.mark.parametrize("deployment", ["onprem", "edge"])
def test_a_real_installation_does_not_start_with_the_fake_sms_sender(
    db: Database, tmp_path: Path, deployment: str
) -> None:
    """نصب ابری همین نگهبان را دارد (tests/unit/core/test_identity_sms.py)؛ این‌جا TLS پایگاه داده می‌خواست."""
    references = {}
    for role in ("hk_app", "hk_dispatcher"):
        (tmp_path / role).write_text(db.dsn(role))
        (tmp_path / role).chmod(0o600)
        references[role] = f"file://{tmp_path / role}"
    process = spawn(
        db,
        tmp_path,
        port := free_port(),
        HK_DEPLOYMENT=deployment,
        HK_DB__URL_PRIMARY=references["hk_app"],
        HK_DB__URL_DISPATCHER=references["hk_dispatcher"],
    )
    try:
        assert process.wait(timeout=60) != 0
    finally:
        process.kill()
        process.wait()
    said = (tmp_path / f"{port}.log").read_text()
    assert f"the fake sender never runs with deployment={deployment}" in said
