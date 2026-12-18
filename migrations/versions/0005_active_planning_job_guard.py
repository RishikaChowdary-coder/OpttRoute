"""Prevent concurrent planning jobs for the same delivery date."""
from alembic import op
import sqlalchemy as sa

revision = "0005_active_planning_job_guard"
down_revision = "0004_rider_stop_events"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "uq_planning_job_active_delivery_date", "planning_jobs", ["delivery_date"], unique=True,
        postgresql_where=sa.text("status IN ('pending','running')"),
        sqlite_where=sa.text("status IN ('pending','running')"),
    )


def downgrade() -> None:
    op.drop_index("uq_planning_job_active_delivery_date", table_name="planning_jobs")
