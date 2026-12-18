"""Idempotent rider delivery outcome events."""
from alembic import op
import sqlalchemy as sa

revision = "0004_rider_stop_events"
down_revision = "0003_planning_and_routes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "rider_stop_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("stop_id", sa.Integer(), sa.ForeignKey("plan_stops.id"), nullable=False),
        sa.Column("order_id", sa.Integer(), sa.ForeignKey("orders.id"), nullable=False),
        sa.Column("rider_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("client_event_id", sa.String(80), nullable=False),
        sa.Column("outcome", sa.String(20), nullable=False),
        sa.Column("note", sa.String(500), nullable=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("client_event_id", name="uq_rider_stop_event_client_id"),
        sa.CheckConstraint("outcome IN ('completed','failed')", name="ck_rider_stop_event_outcome"),
    )
    op.create_index("ix_rider_stop_events_order_id", "rider_stop_events", ["order_id"])


def downgrade() -> None:
    op.drop_index("ix_rider_stop_events_order_id", table_name="rider_stop_events")
    op.drop_table("rider_stop_events")
