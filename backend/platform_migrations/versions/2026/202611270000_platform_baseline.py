"""baseline صفحهٔ کنترل: 70_platform.sql روی پایگاه جدای platform (بدون 00_foundation).

فایل در زمان اجرا از docs/design/sql خوانده می‌شود (ADR 0003).

Revision ID: 202611270000
Revises:
Create Date: 2026-11-27
"""

from hesabketab.kernel.db.meta import MigrationMeta
from hesabketab.kernel.db.migrate import apply_design_sql, irreversible
from hesabketab.kernel.modules import Plane

revision = "202611270000"
down_revision = None
branch_labels = None
depends_on = None

hk_meta = MigrationMeta(module="platform", phase="expand", online_safe=False, transactional=True)


def upgrade() -> None:
    apply_design_sql(Plane.CONTROL)


def downgrade() -> None:
    irreversible(revision)  # D-14: baseline برگشت‌پذیر نیست
