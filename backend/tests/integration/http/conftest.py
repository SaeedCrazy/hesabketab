"""برنامهٔ واقعی روی PostgreSQL واقعی، با مسیرهای نمونه (`tests/support/http_sample.py`)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import pytest
from tests.support.http import EdgeUnderTest, fresh_loggers, serving
from tests.support.http_sample import PERMISSION, Sample, sample_router
from tests.support.tenants import SeedTenant

from hesabketab.kernel.settings import Settings


@pytest.fixture
def sample() -> Sample:
    return Sample()


@pytest.fixture(autouse=True)
def _permissions(allow_permissions: Callable[..., Any]) -> None:
    allow_permissions({PERMISSION})


@pytest.fixture(autouse=True)
def _loggers(monkeypatch: pytest.MonkeyPatch) -> None:
    fresh_loggers(monkeypatch)


@pytest.fixture
async def edge(app_settings: Settings, sample: Sample) -> AsyncIterator[EdgeUnderTest]:
    async with serving(app_settings, sample_router(sample)) as served:
        yield served


@pytest.fixture
async def api(edge: EdgeUnderTest, tenant_a: SeedTenant) -> httpx.AsyncClient:
    """مالک `tenant_a` با توکن Bearer روی میزبان خودش."""
    return await edge.client(tenant_a.owner)
