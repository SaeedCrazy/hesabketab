"""بردارهای مشترک پایتون، TypeScript و SQL در `testdata/` ریشهٔ مخزن (برنامهٔ فاز ۱ §۱.۶)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from hesabketab.kernel.db.sqlfiles import backend_root

TESTDATA = Path(backend_root()).parent / "testdata"


def vectors(name: str) -> dict[str, Any]:
    document: dict[str, Any] = json.loads((TESTDATA / name).read_text(encoding="utf-8"))
    assert document["format"] == "hk-test-vectors/1"
    return document
