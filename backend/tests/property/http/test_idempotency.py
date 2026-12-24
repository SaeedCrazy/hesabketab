"""INV-IDEM-02 با دنباله‌های تصادفی درخواست، در برابر یک مدل ساده؛ و hash درخواست با JSON تصادفی."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from tests.support import tenants
from tests.support.database import Database
from tests.support.http import serving
from tests.support.http_sample import DEPOSITS, PERMISSION, Sample, effects, sample_router
from tests.support.tenants import SeedTenant

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.idempotency import request_digest
from hesabketab.kernel.http.settings import HttpSettings
from hesabketab.kernel.ratelimit import RateClass
from hesabketab.kernel.settings import Settings

AMOUNTS = ("1", "2.5", "300")


@dataclass(frozen=True)
class Step:
    caller: int
    key: int
    amount: str
    fails: bool  # کار پس از نوشتن شکست می‌خورد


steps = st.lists(
    st.builds(Step, st.integers(0, 1), st.integers(0, 2), st.sampled_from(AMOUNTS), st.booleans()), max_size=12
)


class World:
    """یک برنامهٔ روشن برای همهٔ مثال‌ها؛ هر مثال کلیدهای تازه دارد."""

    def __init__(self, runner: asyncio.Runner, callers: list[httpx.AsyncClient], sample: Sample) -> None:
        self.runner = runner
        self.callers = callers
        self.sample = sample
        self.round = 0

    def send(self, step: Step) -> httpx.Response:
        async def fail(uow: UnitOfWork) -> None:
            raise RuntimeError("planned")

        self.sample.before_reply = fail if step.fails else Sample().before_reply
        headers = {"Idempotency-Key": f"round-{self.round:06d}-key-{step.key}"}
        return self.runner.run(self.callers[step.caller].post(DEPOSITS, json={"amount": step.amount}, headers=headers))


@pytest.fixture
def world(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, allow_permissions: Callable[..., Any]
) -> Iterator[World]:
    allow_permissions({PERMISSION})
    sample = Sample()
    colleague = tenants.add_member(db, tenant_a, "colleague")
    unlimited = HttpSettings(rate_limits={RateClass.WRITE: ((1_000_000, 1),)})
    app = serving(app_settings, sample_router(sample), http=unlimited)
    with asyncio.Runner() as runner:
        edge = runner.run(app.__aenter__())
        try:
            yield World(runner, [runner.run(edge.client(m)) for m in (tenant_a.owner, colleague)], sample)
        finally:
            runner.run(app.__aexit__(None, None, None))


@pytest.mark.db
@pytest.mark.inv("INV-IDEM-02", "INV-API-02", "INV-API-03")
@settings(suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow])
@given(plan=steps)
def test_every_history_matches_the_model(world: World, db: Database, tenant_a: SeedTenant, plan: list[Step]) -> None:
    """مدل: (صاحب، کلید) ← (بدنه، پاسخ). فقط کار موفق کلید را می‌گیرد و فقط یک بار اثر دارد."""
    world.round += 1
    before = effects(db, tenant_a)
    model: dict[tuple[int, int], tuple[str, Any]] = {}
    for step in plan:
        response = world.send(step)
        known = model.get((step.caller, step.key))
        if known is None and step.fails:
            assert response.status_code == 500
        elif known is None:
            assert (response.status_code, "idempotent-replayed" in response.headers) == (201, False)
            model[step.caller, step.key] = step.amount, response.json()
        elif known[0] != step.amount:
            assert (response.status_code, response.json()["code"]) == (422, "core.idempotency.key_reused")
        else:
            assert (response.status_code, response.headers["idempotent-replayed"]) == (201, "true")
            assert response.json() == known[1]
    assert effects(db, tenant_a) - before == len(model)


json_values = st.recursive(
    st.none() | st.booleans() | st.integers(-(2**53) + 1, 2**53 - 1) | st.text(max_size=8),
    lambda inner: st.lists(inner, max_size=4) | st.dictionaries(st.text(max_size=5), inner, max_size=4),
    max_leaves=12,
)


def digest(body: bytes) -> bytes:
    return request_digest(b"s" * 32, method="POST", route="/r", path={}, query=[], body=body, is_json=True)


def _shuffled(value: Any, rng: Any) -> Any:
    if isinstance(value, dict):
        items = [(k, _shuffled(v, rng)) for k, v in value.items()]
        rng.shuffle(items)
        return dict(items)
    return [_shuffled(v, rng) for v in value] if isinstance(value, list) else value


@pytest.mark.inv("INV-IDEM-02")
@given(value=json_values, rng=st.randoms(use_true_random=False), indent=st.sampled_from([None, 0, 3]))
def test_the_digest_ignores_only_the_formatting(value: Any, rng: Any, indent: int | None) -> None:
    plain = json.dumps(value).encode()
    other = json.dumps(_shuffled(value, rng), ensure_ascii=rng.random() < 0.5, indent=indent).encode()
    assert digest(plain) == digest(other)


@pytest.mark.inv("INV-IDEM-02")
@given(one=json_values, two=json_values)
def test_different_bodies_have_different_digests(one: Any, two: Any) -> None:
    same = json.dumps(one, sort_keys=True) == json.dumps(two, sort_keys=True)  # True و 1 در JSON یکی نیستند
    assert (digest(json.dumps(one).encode()) == digest(json.dumps(two).encode())) == same
