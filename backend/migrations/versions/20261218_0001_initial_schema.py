"""Initial operational and identity schema.

Revision ID: 20261218_0001
Revises:
Create Date: 2026-12-18
"""
from alembic import op
import sqlalchemy as sa

revision = "20261218_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("full_name", sa.String(160), nullable=False),
        sa.Column("password_hash", sa.String(256), nullable=False),
        sa.Column("role", sa.String(32), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("role IN ('dispatcher','hub_inspector','rider','customer')", name="ck_users_role"),
    )
    op.create_index("ix_users_email", "users", ["email"], unique=True)
    op.create_table(
        "operational_settings",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("key", sa.String(100), nullable=False),
        sa.Column("value_json", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("updated_by_user_id", sa.String(36), sa.ForeignKey("users.id")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_operational_settings_key", "operational_settings", ["key"], unique=True)
    op.create_table(
        "customers",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="SET NULL"), unique=True),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("phone", sa.String(32)),
        sa.Column("address", sa.Text(), nullable=False),
        sa.Column("latitude", sa.Double()),
        sa.Column("longitude", sa.Double()),
        sa.Column("delivery_instructions", sa.Text()),
        sa.CheckConstraint("latitude IS NULL OR latitude BETWEEN -90 AND 90", name="ck_customers_latitude_range"),
        sa.CheckConstraint("longitude IS NULL OR longitude BETWEEN -180 AND 180", name="ck_customers_longitude_range"),
    )
    op.create_table(
        "products",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("sku", sa.String(64), nullable=False),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("quantity_unit", sa.String(32), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
    )
    op.create_index("ix_products_sku", "products", ["sku"], unique=True)
    op.create_table(
        "riders",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id"), nullable=False, unique=True),
        sa.Column("availability", sa.String(32), nullable=False),
        sa.Column("capacity_config", sa.Text(), nullable=False),
    )
    op.create_table(
        "gps_positions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("rider_id", sa.String(36), sa.ForeignKey("riders.id", ondelete="CASCADE"), nullable=False),
        sa.Column("latitude", sa.Double(), nullable=False),
        sa.Column("longitude", sa.Double(), nullable=False),
        sa.Column("accuracy_meters", sa.Double()),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("latitude BETWEEN -90 AND 90", name="ck_gps_positions_latitude_range"),
        sa.CheckConstraint("longitude BETWEEN -180 AND 180", name="ck_gps_positions_longitude_range"),
    )
    op.create_index("ix_gps_positions_rider_id", "gps_positions", ["rider_id"])
    op.create_table(
        "vehicles",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("label", sa.String(80), nullable=False, unique=True),
        sa.Column("capacity_config", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
    )
    op.create_table(
        "orders",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("customer_id", sa.String(36), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("delivery_date", sa.String(10), nullable=False),
        sa.Column("window_start", sa.String(5)),
        sa.Column("window_end", sa.String(5)),
        sa.Column("address_snapshot", sa.Text(), nullable=False),
        sa.Column("is_demo_data", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('received','planned','out_for_delivery','delivered','exception','cancelled')", name="ck_orders_status"),
    )
    for col in ("customer_id", "status", "delivery_date"):
        op.create_index(f"ix_orders_{col}", "orders", [col])
    op.create_table(
        "order_items",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("order_id", sa.String(36), sa.ForeignKey("orders.id", ondelete="CASCADE"), nullable=False),
        sa.Column("product_id", sa.String(36), sa.ForeignKey("products.id"), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.CheckConstraint("quantity > 0", name="ck_order_items_positive_quantity"),
    )
    op.create_index("ix_order_items_order_id", "order_items", ["order_id"])
    op.create_table(
        "routes",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("delivery_date", sa.String(10), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("constraints_snapshot", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_routes_delivery_date", "routes", ["delivery_date"])
    op.create_table(
        "route_versions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("route_id", sa.String(36), sa.ForeignKey("routes.id"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("route_snapshot", sa.Text(), nullable=False),
        sa.Column("change_reason", sa.Text()),
        sa.Column("changed_by_user_id", sa.String(36), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("version > 0", name="ck_route_versions_positive_version"),
        sa.UniqueConstraint("route_id", "version", name="uq_route_versions_route_version"),
    )
    op.create_index("ix_route_versions_route_id", "route_versions", ["route_id"])
    op.create_table(
        "route_assignment_history",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("route_id", sa.String(36), sa.ForeignKey("routes.id"), nullable=False),
        sa.Column("rider_id", sa.String(36), sa.ForeignKey("riders.id")),
        sa.Column("vehicle_id", sa.String(36), sa.ForeignKey("vehicles.id")),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("changed_by_user_id", sa.String(36), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("reason", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_route_assignment_history_route_id", "route_assignment_history", ["route_id"])
    op.create_table(
        "route_stops",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("route_id", sa.String(36), sa.ForeignKey("routes.id"), nullable=False),
        sa.Column("order_id", sa.String(36), sa.ForeignKey("orders.id"), nullable=False),
        sa.Column("sequence_number", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("sequence_number > 0", name="ck_route_stops_positive_sequence"),
    )
    op.create_index("ix_route_stops_route_id", "route_stops", ["route_id"])
    op.create_table(
        "route_reassignment_proposals",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("route_id", sa.String(36), sa.ForeignKey("routes.id"), nullable=False),
        sa.Column("proposed_rider_id", sa.String(36), sa.ForeignKey("riders.id")),
        sa.Column("proposal_snapshot", sa.Text(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("reviewed_by_user_id", sa.String(36), sa.ForeignKey("users.id")),
        sa.Column("review_reason", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reviewed_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_route_reassignment_proposals_route_id", "route_reassignment_proposals", ["route_id"])
    op.create_index("ix_route_reassignment_proposals_status", "route_reassignment_proposals", ["status"])
    op.create_table(
        "delivery_events",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("order_id", sa.String(36), sa.ForeignKey("orders.id"), nullable=False),
        sa.Column("route_stop_id", sa.String(36), sa.ForeignKey("route_stops.id")),
        sa.Column("actor_user_id", sa.String(36), sa.ForeignKey("users.id")),
        sa.Column("event_type", sa.String(48), nullable=False),
        sa.Column("details", sa.Text(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_delivery_events_order_id", "delivery_events", ["order_id"])
    op.create_table(
        "proof_of_delivery",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("route_stop_id", sa.String(36), sa.ForeignKey("route_stops.id"), nullable=False),
        sa.Column("captured_by_user_id", sa.String(36), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("proof_type", sa.String(32), nullable=False),
        sa.Column("storage_reference", sa.Text()),
        sa.Column("details", sa.Text(), nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_proof_of_delivery_route_stop_id", "proof_of_delivery", ["route_stop_id"])
    op.create_table(
        "exceptions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("route_id", sa.String(36), sa.ForeignKey("routes.id")),
        sa.Column("order_id", sa.String(36), sa.ForeignKey("orders.id")),
        sa.Column("rider_id", sa.String(36), sa.ForeignKey("riders.id")),
        sa.Column("exception_type", sa.String(48), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("resolution", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True)),
    )
    for col in ("route_id", "order_id", "status"):
        op.create_index(f"ix_exceptions_{col}", "exceptions", [col])
    op.create_table(
        "audit_events",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("actor_user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("action", sa.String(100), nullable=False),
        sa.Column("entity_type", sa.String(80), nullable=False),
        sa.Column("entity_id", sa.String(36)),
        sa.Column("details", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("audit_events")
    for index_name in ("ix_exceptions_status", "ix_exceptions_order_id", "ix_exceptions_route_id"):
        op.drop_index(index_name, table_name="exceptions")
    op.drop_table("exceptions")
    op.drop_index("ix_proof_of_delivery_route_stop_id", table_name="proof_of_delivery")
    op.drop_table("proof_of_delivery")
    op.drop_index("ix_delivery_events_order_id", table_name="delivery_events")
    op.drop_table("delivery_events")
    for index_name in ("ix_route_reassignment_proposals_status", "ix_route_reassignment_proposals_route_id"):
        op.drop_index(index_name, table_name="route_reassignment_proposals")
    op.drop_table("route_reassignment_proposals")
    op.drop_index("ix_route_stops_route_id", table_name="route_stops")
    op.drop_table("route_stops")
    op.drop_index("ix_route_assignment_history_route_id", table_name="route_assignment_history")
    op.drop_table("route_assignment_history")
    op.drop_index("ix_route_versions_route_id", table_name="route_versions")
    op.drop_table("route_versions")
    op.drop_index("ix_routes_delivery_date", table_name="routes")
    op.drop_table("routes")
    op.drop_index("ix_order_items_order_id", table_name="order_items")
    op.drop_table("order_items")
    for index_name in ("ix_orders_delivery_date", "ix_orders_status", "ix_orders_customer_id"):
        op.drop_index(index_name, table_name="orders")
    op.drop_table("orders")
    op.drop_index("ix_products_sku", table_name="products")
    op.drop_table("products")
    op.drop_table("vehicles")
    op.drop_index("ix_gps_positions_rider_id", table_name="gps_positions")
    op.drop_table("gps_positions")
    op.drop_table("riders")
    op.drop_table("customers")
    op.drop_index("ix_operational_settings_key", table_name="operational_settings")
    op.drop_table("operational_settings")
    op.drop_index("ix_users_email", table_name="users")
    op.drop_table("users")

