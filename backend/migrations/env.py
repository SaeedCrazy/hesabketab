"""Alembic صفحهٔ داده (version_table_schema=core). منطق در hesabketab.kernel.db.migrate است."""

from hesabketab.kernel.db.migrate import run_env
from hesabketab.kernel.modules import Plane

run_env(Plane.DATA)
