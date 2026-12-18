"""Planning jobs, versioned routes, stops, and unassigned diagnostics."""
from alembic import op
import sqlalchemy as sa

revision = "0003_planning_and_routes"
down_revision = "0002_operational_workflows"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table("planning_jobs",
        sa.Column("id", sa.Integer(), primary_key=True), sa.Column("delivery_date", sa.Date(), nullable=False),
        sa.Column("requested_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
        sa.Column("travel_provider", sa.String(80), nullable=False), sa.Column("result_plan_version_id", sa.Integer(), nullable=True),
        sa.Column("error_detail", sa.String(1000), nullable=True), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True), sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('pending','running','succeeded','failed')", name="ck_planning_job_status"))
    op.create_index("ix_planning_jobs_delivery_date", "planning_jobs", ["delivery_date"])
    op.create_table("plan_versions",
        sa.Column("id", sa.Integer(), primary_key=True), sa.Column("planning_job_id", sa.Integer(), sa.ForeignKey("planning_jobs.id"), nullable=False, unique=True),
        sa.Column("delivery_date", sa.Date(), nullable=False), sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="draft"), sa.Column("solver_status", sa.String(60), nullable=False),
        sa.Column("travel_provider", sa.String(80), nullable=False), sa.Column("distance_unit", sa.String(40), nullable=False),
        sa.Column("total_distance_units", sa.Integer(), nullable=False, server_default="0"), sa.Column("total_route_minutes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total_orders", sa.Integer(), nullable=False, server_default="0"), sa.Column("assigned_orders", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("unassigned_orders", sa.Integer(), nullable=False, server_default="0"), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("delivery_date", "version_number", name="uq_plan_date_version"),
        sa.CheckConstraint("status IN ('draft','approved','published','superseded')", name="ck_plan_version_status"))
    op.create_table("plan_routes",
        sa.Column("id", sa.Integer(), primary_key=True), sa.Column("plan_version_id", sa.Integer(), sa.ForeignKey("plan_versions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("warehouse_id", sa.Integer(), sa.ForeignKey("warehouses.id"), nullable=False), sa.Column("slot_id", sa.Integer(), sa.ForeignKey("delivery_slots.id"), nullable=False),
        sa.Column("rider_id", sa.Integer(), sa.ForeignKey("riders.id"), nullable=False), sa.Column("departure_local", sa.DateTime(timezone=True), nullable=False),
        sa.Column("return_local", sa.DateTime(timezone=True), nullable=False), sa.Column("total_distance_units", sa.Integer(), nullable=False),
        sa.Column("route_duration_minutes", sa.Integer(), nullable=False), sa.Column("stop_count", sa.Integer(), nullable=False),
        sa.Column("total_weight_grams", sa.Integer(), nullable=False), sa.Column("total_volume_ml", sa.Integer(), nullable=False),
        sa.UniqueConstraint("plan_version_id", "slot_id", "rider_id", name="uq_plan_route_rider_slot"))
    op.create_table("plan_stops",
        sa.Column("id", sa.Integer(), primary_key=True), sa.Column("plan_version_id", sa.Integer(), sa.ForeignKey("plan_versions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("route_id", sa.Integer(), sa.ForeignKey("plan_routes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("order_id", sa.Integer(), sa.ForeignKey("orders.id"), nullable=False), sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("planned_arrival", sa.DateTime(timezone=True), nullable=False), sa.Column("travel_from_previous_minutes", sa.Integer(), nullable=False),
        sa.Column("distance_from_previous_units", sa.Integer(), nullable=False), sa.Column("weight_grams", sa.Integer(), nullable=False),
        sa.Column("volume_ml", sa.Integer(), nullable=False), sa.UniqueConstraint("plan_version_id", "order_id", name="uq_plan_order_once"),
        sa.UniqueConstraint("route_id", "sequence", name="uq_route_stop_sequence"))
    op.create_table("plan_unassigned",
        sa.Column("id", sa.Integer(), primary_key=True), sa.Column("plan_version_id", sa.Integer(), sa.ForeignKey("plan_versions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("order_id", sa.Integer(), sa.ForeignKey("orders.id"), nullable=False), sa.Column("reason_code", sa.String(80), nullable=False),
        sa.Column("explanation", sa.String(500), nullable=False), sa.Column("details", sa.JSON(), nullable=False),
        sa.UniqueConstraint("plan_version_id", "order_id", name="uq_plan_unassigned_order_once"))


def downgrade() -> None:
    op.drop_table("plan_unassigned")
    op.drop_table("plan_stops")
    op.drop_table("plan_routes")
    op.drop_table("plan_versions")
    op.drop_index("ix_planning_jobs_delivery_date", table_name="planning_jobs")
    op.drop_table("planning_jobs")
