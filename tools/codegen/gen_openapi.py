"""`backend/openapi/*.v1.json`: قرارداد OpenAPI هر صفحه (۰۱ §۵-۲۲-۴)."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from hesabketab.cli.openapi import openapi_document
from hesabketab.kernel.modules import Plane

OPENAPI_DIR = Path(__file__).resolve().parents[2] / "backend" / "openapi"


def outputs() -> Mapping[Path, str]:
    return {OPENAPI_DIR / f"{plane}-plane.v1.json": openapi_document(plane) for plane in Plane}
