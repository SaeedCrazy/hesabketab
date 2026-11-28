"""${message}

Revision ID: ${up_revision}
Revises: ${down_revision | comma,n}
Create Date: ${create_date}
"""

from alembic import op
import sqlalchemy as sa
${imports if imports else ""}
from hesabketab.kernel.db.meta import MigrationMeta
from hesabketab.kernel.db.migrate import irreversible

revision = ${repr(up_revision)}
down_revision = ${repr(down_revision)}
branch_labels = ${repr(branch_labels)}
depends_on = ${repr(depends_on)}

# ۰۱ §۵-۱۴-۱: module، phase (expand|data|contract)، online_safe، transactional، requires_backfill، contract_floor
hk_meta = MigrationMeta(module="TODO", phase="expand", online_safe=True)


def upgrade() -> None:
    ${upgrades if upgrades else "pass"}


def downgrade() -> None:
    irreversible(revision)  # D-14: فقط رو به جلو
