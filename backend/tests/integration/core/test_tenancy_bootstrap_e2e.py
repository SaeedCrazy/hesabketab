"""نخستین کسب‌وکار یک نصب، از پایگاه دادهٔ خالی تا کار با آن: همهٔ گام‌ها با همان فرمان‌های `hk` که اپراتور می‌زند."""

from __future__ import annotations

import asyncio
import contextlib
import json
import socket
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from tests.support.identity import Browser, away_from_the_step_edge, totp_secret
from tests.support.machine import Machine, new_machine
from tests.support.tenants import fake_mobile

from hesabketab.core.domain.identity_secrets import totp_code
from hesabketab.integrations.api.sms import DEV_SMS_LOG

pytestmark = [
    pytest.mark.db,
    pytest.mark.serial,
    pytest.mark.inv("INV-TEN-07"),
    pytest.mark.inv("INV-ARCH-14"),
    pytest.mark.inv("INV-ARCH-11"),
]
PASSWORD = "کوه و دریا و کتاب ۷۷"


@pytest.fixture
def machine(make_database: Callable[[str], tuple[str, str]], tmp_path: Path) -> Machine:
    return new_machine(make_database, tmp_path)


@contextmanager
def server(machine: Machine) -> Iterator[int]:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])
    log = machine.data / "server.log"
    with log.open("wb") as out:
        process = subprocess.Popen(  # noqa: S603 — همین برنامه
            [sys.executable, "-m", "hesabketab.cli", "serve", "--host", "127.0.0.1", "--port", str(port)],
            env=machine.environment(),
            stdout=out,
            stderr=subprocess.STDOUT,
        )
    try:
        for _ in range(300):
            assert process.poll() is None, log.read_text()[-4000:]
            with socket.socket() as attempt:
                if attempt.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.1)
        yield port
    finally:
        process.terminate()
        process.wait(timeout=30)


@asynccontextmanager
async def browser(port: int, host: str) -> AsyncIterator[Browser]:
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=30) as http:
        yield Browser(http, host)


async def code_for(machine: Machine, mobile: str, seen: int = 0) -> str:
    log = machine.data / DEV_SMS_LOG
    for _ in range(200):
        with contextlib.suppress(FileNotFoundError):
            lines = [json.loads(line) for line in log.read_text().splitlines()]
            codes = [str(line["params"]["code"]) for line in lines if line["to"] == mobile and "code" in line["params"]]
            if len(codes) > seen:
                return codes[-1]
        await asyncio.sleep(0.05)
    pytest.fail("no SMS was sent")


def an_older_routing_needs_the_operator(it: Machine, *, older: Path, current: Path) -> None:
    assert "routing version 2 was already installed" in it.hk("tenant", "apply-state", str(older))
    assert "--yes" in it.hk("tenant", "forget-routing", ok=False)
    assert "forgotten" in it.hk("tenant", "forget-routing", "--yes")
    assert "routing version 1 installed" in it.hk("tenant", "apply-state", str(older))
    assert "routing version 2 installed" in it.hk("tenant", "apply-state", str(current))


async def test_from_an_empty_database_to_the_first_business_page(machine: Machine) -> None:
    it, mobile = machine, fake_mobile()
    keys, folder = it.office / "keys", it.office / "control"
    signing = ("--out", str(folder), "--key", str(keys / "dev-control-1.key"))

    it.hk("control", "keygen", "--dev", "--out", str(keys), office=True)
    (it.data / "roots.json").write_bytes((keys / "roots.json").read_bytes())  # نسخهٔ منتشرشده ریشه‌ها را درون خود دارد
    it.hk("keys", "init-master")
    assert "revision" in it.hk("migrate")
    order = it.hk(
        "control", "provision", "new", "alborz", *signing, "--owner-mobile", mobile, "--owner-name", "مالک نمونه",
        "--company-name", "شرکت البرز", office=True,
    ).splitlines()[0]  # fmt: skip
    first_routing = it.office / "routing-1.json"
    first_routing.write_bytes((folder / "routing.json").read_bytes())
    state = it.hk("control", "state", "new", "alborz", *signing, "--entitlement", "core.companies=3", office=True)
    # فقط سندهای امضاشده و keyring به سلول می‌روند
    documents = ("--command", order, "--state", state.splitlines()[0], "--keyring", str(keys / "keyring.json"))
    said = it.hk("tenant", "bootstrap", *documents)
    assert "alborz: created" in said
    assert "state version 1 applied" in said
    again = it.hk("tenant", "bootstrap", *documents)
    assert "alborz: already complete" in again
    assert "state version 1 ignored" in again
    assert "routing version 2 installed" in it.hk("tenant", "apply-state", str(folder / "routing.json"))
    an_older_routing_needs_the_operator(it, older=first_routing, current=folder / "routing.json")
    assert it.hk("tenant", "status").split() == ["alborz", "active", "state", "1", "provisioning", "completed"]

    with server(it) as port:
        async with browser(port, "alborz.localhost") as owner, browser(port, "unknown.localhost") as stranger:
            assert (await owner.get("/system/health/ready")).json()["routing_version"] == 2
            assert (await stranger.get("/me")).status_code == 404
            asked = await owner.post("/auth/otp/request", {"purpose": "login", "phone": mobile})
            assert asked.status_code == 202, asked.text
            body = {"challenge": asked.json()["challenge"], "code": await code_for(it, mobile)}
            entered = await owner.post("/auth/otp/verify", body)
            assert entered.status_code == 200, entered.text
            assert entered.json()["status"] == "ok", entered.text
            closed = await owner.get("/core/onboarding")  # مالک تا ثبت عامل دوم هیچ صفحهٔ کسب‌وکار را نمی‌بیند
            assert (closed.status_code, closed.json()["code"]) == (403, "core.auth.mfa_required")
            started = await owner.post("/auth/totp", {})
            assert started.status_code == 200, started.text
            raw = totp_secret(started)
            await away_from_the_step_edge()
            step = int(time.time()) // 30
            confirmed = await owner.post("/auth/totp/confirm", {"code": totp_code(raw, step - 1)})
            assert confirmed.status_code == 200, confirmed.text
            page = await owner.get("/core/onboarding")
            assert page.status_code == 200, page.text
            assert {s["code"] for s in page.json()["steps"]} >= {"core.company_identity", "core.people"}
            # کار بحرانی با همان عامل دوم: شرکت دوم
            made = await owner.post(
                "/core/companies", {"code": "second", "name": "شرکت دوم"}, headers={"Idempotency-Key": uuid4().hex}
            )
            assert made.status_code == 201, made.text
            companies = await owner.get("/core/companies")
            assert [c["name"] for c in companies.json()["data"]] == ["شرکت البرز", "شرکت دوم"]


def test_documents_of_strangers_are_refused_and_keys_stay_home(machine: Machine) -> None:
    """پیش از پایگاه داده: امضا، نوع سند و نصب بی keyring."""
    it = machine
    keys, other, folder = it.office / "keys", it.office / "other", it.office / "control"
    it.hk("control", "keygen", "--dev", "--out", str(keys), office=True)
    it.hk("control", "keygen", "--dev", "--out", str(other), office=True)
    order = it.hk(
        "control", "provision", "new", "alborz", "--out", str(folder), "--key", str(other / "dev-control-1.key"),
        "--owner-mobile", fake_mobile(), "--owner-name", "مالک", "--company-name", "شرکت", office=True,
    ).splitlines()[0]  # fmt: skip
    state = it.hk("control", "state", "new", "alborz", "--out", str(folder), "--key", str(other / "dev-control-1.key"),
                  office=True).splitlines()[0]  # fmt: skip
    (it.data / "roots.json").write_bytes((keys / "roots.json").read_bytes())
    documents = ("tenant", "bootstrap", "--command", order, "--state", state)
    assert "refused (unknown_key)" in it.hk(*documents, ok=False)
    assert "refused (too_few_roots)" in it.hk(*documents, "--keyring", str(other / "keyring.json"), ok=False)
    assert "refused (bad_signature)" in it.hk(*documents, "--keyring", str(keys / "keyring.json"), ok=False)
    swapped = ("tenant", "bootstrap", "--command", state, "--state", order)
    assert "refused (wrong_kind)" in it.hk(*swapped, ok=False)
    # هیچ کلید خصوصی در پوشهٔ سندها یا دادهٔ سلول نیست
    secrets = [json.loads(p.read_text())["seed"] for p in (*keys.glob("*.key"), *other.glob("*.key"))]
    assert secrets
    for path in (*folder.rglob("*"), *it.data.rglob("*")):
        if path.is_file():
            assert not any(secret in path.read_text(errors="ignore") for secret in secrets), path
