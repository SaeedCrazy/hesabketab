from __future__ import annotations

import pytest
from tests.support.http import fresh_loggers


@pytest.fixture(autouse=True)
def _loggers(monkeypatch: pytest.MonkeyPatch) -> None:
    fresh_loggers(monkeypatch)
