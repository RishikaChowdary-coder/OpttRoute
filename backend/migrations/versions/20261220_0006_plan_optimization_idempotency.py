"""Persist idempotency identity for route optimization requests.

Revision ID: 20261220_0006
Revises: 20261220_0005
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "20261220_0006"
down_revision = "20261220_0005"
branch_labels = None
depends_on = None


def upgrade():
    # Earlier additive revisions call metadata.create_all for their allowlisted
    # tables. On a fresh database that can materialize these nullable columns
    # from the current model before this revision runs, so make this revision
    # safe for both fresh installs and databases upgraded through older heads.
    bind = op.get_bind()
    columns = {column["name"] for column in inspect(bind).get_columns("delivery_plan_versions")}
    for name, type_ in (
        ("optimization_source_system", sa.String(length=80)),
        ("optimization_idempotency_key", sa.String(length=160)),
        ("optimization_request_hash", sa.String(length=64)),
    ):
        if name not in columns:
            op.add_column("delivery_plan_versions", sa.Column(name, type_, nullable=True))
    indexes = {index["name"] for index in inspect(bind).get_indexes("delivery_plan_versions")}
    if "uq_delivery_plan_versions_optimization_idempotency" not in indexes:
        op.create_index(
            "uq_delivery_plan_versions_optimization_idempotency",
            "delivery_plan_versions",
            ["optimization_source_system", "optimization_idempotency_key"],
            unique=True,
        )


def downgrade():
    raise RuntimeError("Route plan idempotency history is retained; restore a database backup to downgrade.")
