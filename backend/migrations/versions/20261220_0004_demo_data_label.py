"""Mark synthetic demo customers so generated orders retain their demo identity.

Revision ID: 20261220_0004
Revises: 20261220_0003
"""
from alembic import op
import sqlalchemy as sa

revision = "20261220_0004"
down_revision = "20261220_0003"
branch_labels = None
depends_on = None


def upgrade():
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("customers")}
    if "is_demo_data" not in columns:
        op.add_column("customers", sa.Column("is_demo_data", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    raise RuntimeError("This additive data migration is intentionally irreversible; restore a backup to downgrade.")
