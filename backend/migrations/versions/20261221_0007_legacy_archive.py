"""Add append-only legacy import audit, row archive and ID mapping tables.

Revision ID: 20261221_0007
Revises: 20261220_0006
"""
from alembic import op

revision = "20261221_0007"
down_revision = "20261220_0006"
branch_labels = None
depends_on = None


def upgrade():
    from app import models  # noqa: F401
    from app.database import Base

    table_names = {"legacy_migration_runs", "legacy_record_archive", "legacy_id_mappings"}
    Base.metadata.create_all(
        bind=op.get_bind(),
        tables=[Base.metadata.tables[name] for name in table_names],
        checkfirst=True,
    )


def downgrade():
    raise RuntimeError("Legacy migration archives and ID maps are retained; restore a database backup instead.")
