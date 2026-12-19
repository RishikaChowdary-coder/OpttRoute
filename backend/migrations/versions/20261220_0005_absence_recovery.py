"""Persist rider absence proposals, evaluated alternatives and dispatcher decisions.

Revision ID: 20261220_0005
Revises: 20261220_0004
"""
from alembic import op

revision = "20261220_0005"
down_revision = "20261220_0004"
branch_labels = None
depends_on = None

RECOVERY_TABLES = {
    "delivery_recovery_proposals", "delivery_recovery_alternatives",
    "delivery_recovery_allocations", "delivery_recovery_decisions",
}


def upgrade():
    from app import models  # noqa: F401
    from app.database import Base
    Base.metadata.create_all(bind=op.get_bind(),
        tables=[Base.metadata.tables[name] for name in RECOVERY_TABLES], checkfirst=True)


def downgrade():
    raise RuntimeError("Recovery decisions and history are append-only; restore a backup to downgrade.")
