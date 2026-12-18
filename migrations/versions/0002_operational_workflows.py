"""Operational order snapshots and warehouse stock reservations."""
from alembic import op
import sqlalchemy as sa

revision = "0002_operational_workflows"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("subscriptions", sa.Column("weekdays", sa.JSON(), nullable=False,
                                                  server_default=sa.text("'[0,1,2,3,4,5,6]'")))
    op.add_column("orders", sa.Column("source_subscription_id", sa.Integer(), nullable=True))
    op.create_foreign_key("fk_orders_source_subscription", "orders", "subscriptions", ["source_subscription_id"], ["id"])
    op.create_unique_constraint("uq_order_subscription_delivery_date", "orders", ["source_subscription_id", "delivery_date"])
    op.add_column("orders", sa.Column("assigned_warehouse_id", sa.Integer(), nullable=True))
    op.create_foreign_key("fk_orders_assigned_warehouse", "orders", "warehouses", ["assigned_warehouse_id"], ["id"])
    op.add_column("orders", sa.Column("snapshot_area_id", sa.Integer(), nullable=True))
    op.create_foreign_key("fk_orders_snapshot_area", "orders", "areas", ["snapshot_area_id"], ["id"])
    op.add_column("orders", sa.Column("snapshot_area_name", sa.String(120), nullable=True))
    op.add_column("orders", sa.Column("snapshot_address_text", sa.String(500), nullable=True))
    op.add_column("orders", sa.Column("snapshot_landmark", sa.String(240), nullable=True))
    op.add_column("orders", sa.Column("snapshot_instructions", sa.String(500), nullable=True))
    op.add_column("orders", sa.Column("snapshot_unattended_allowed", sa.Boolean(), nullable=True))
    op.create_table("inventory_reservations",
        sa.Column("id", sa.Integer(), primary_key=True), sa.Column("order_id", sa.Integer(), sa.ForeignKey("orders.id", ondelete="CASCADE"), nullable=False),
        sa.Column("warehouse_id", sa.Integer(), sa.ForeignKey("warehouses.id"), nullable=False), sa.Column("product_id", sa.Integer(), sa.ForeignKey("products.id"), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False), sa.Column("status", sa.String(16), nullable=False, server_default="reserved"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("order_id", "product_id", name="uq_reservation_order_product"),
        sa.CheckConstraint("quantity > 0", name="ck_reservation_positive_quantity"),
        sa.CheckConstraint("status IN ('reserved','released')", name="ck_reservation_status"))
    op.create_table("audit_events",
        sa.Column("id", sa.Integer(), primary_key=True), sa.Column("actor_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("action", sa.String(100), nullable=False), sa.Column("object_type", sa.String(60), nullable=False),
        sa.Column("object_id", sa.String(80), nullable=False), sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))


def downgrade() -> None:
    op.drop_column("subscriptions", "weekdays")
    op.drop_table("audit_events")
    op.drop_table("inventory_reservations")
    op.drop_constraint("fk_orders_assigned_warehouse", "orders", type_="foreignkey")
    op.drop_column("orders", "assigned_warehouse_id")
    op.drop_constraint("fk_orders_snapshot_area", "orders", type_="foreignkey")
    for col in ("snapshot_unattended_allowed", "snapshot_instructions", "snapshot_landmark", "snapshot_address_text", "snapshot_area_name", "snapshot_area_id"):
        op.drop_column("orders", col)
    op.drop_constraint("uq_order_subscription_delivery_date", "orders", type_="unique")
    op.drop_constraint("fk_orders_source_subscription", "orders", type_="foreignkey")
    op.drop_column("orders", "source_subscription_id")
