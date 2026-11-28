"""baseline صفحهٔ داده: فایل‌های SQL طراحی به ترتیب R-ORDER (00, 10, 20, 25, 30, 40, 50, [55], 60, 80, 99).

فایل‌ها در زمان اجرا از docs/design/sql خوانده می‌شوند (ADR 0003). اجرای نخست به نقش bootstrap (ابرکاربر) نیاز
دارد، چون 00_foundation نقش‌ها و افزونه‌ها را می‌سازد؛ revisionهای بعدی با hk_migrator اجرا می‌شوند.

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

hk_meta = MigrationMeta(module="core", phase="expand", online_safe=False, transactional=True)


def upgrade() -> None:
    apply_design_sql(Plane.DATA)


def downgrade() -> None:
    irreversible(revision)  # D-14: baseline برگشت‌پذیر نیست
