"""Alembic صفحهٔ کنترل (پایگاه جدای platform؛ version_table_schema=platform).

منطق در hesabketab.kernel.db.migrate است.
"""

from hesabketab.kernel.db.migrate import run_env
from hesabketab.kernel.modules import Plane

run_env(Plane.CONTROL)
