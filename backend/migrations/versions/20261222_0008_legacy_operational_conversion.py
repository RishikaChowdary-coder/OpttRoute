"""Add audit tables for explicit promotion from the immutable legacy archive.

Revision ID: 20261222_0008
Revises: 20261221_0007
"""
from alembic import op

revision = "20261222_0008"
down_revision = "20261221_0007"
branch_labels = None
depends_on = None


def upgrade():
    from app import models  # noqa: F401
    from app.database import Base

    names = {"legacy_operational_conversion_runs", "legacy_operational_conversion_records"}
    Base.metadata.create_all(bind=op.get_bind(), tables=[Base.metadata.tables[name] for name in names], checkfirst=True)


def downgrade():
    raise RuntimeError("Operational conversion audit history is retained; restore a staged backup to recover.")
