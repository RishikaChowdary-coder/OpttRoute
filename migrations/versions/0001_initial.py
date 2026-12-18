"""Initial operational and identity schema."""
from alembic import op
import sqlalchemy as sa

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table("users",
        sa.Column("id", sa.Integer(), primary_key=True), sa.Column("email", sa.String(320), nullable=False),
        sa.Column("password_hash", sa.String(255), nullable=False), sa.Column("role", sa.String(24), nullable=False),
        sa.Column("display_name", sa.String(160), nullable=False), sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("email", name="uq_users_email"), sa.CheckConstraint("role IN ('dispatcher','rider','customer')", name="ck_users_role"))
    op.create_table("areas",
        sa.Column("id", sa.Integer(), primary_key=True), sa.Column("name", sa.String(120), nullable=False, unique=True),
        sa.Column("city", sa.String(120), nullable=False), sa.Column("country_code", sa.String(2), nullable=False, server_default="IN"),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.create_table("warehouses",
        sa.Column("id", sa.Integer(), primary_key=True), sa.Column("name", sa.String(160), nullable=False, unique=True),
        sa.Column("address_label", sa.String(300), nullable=False), sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("loading_capacity_orders", sa.Integer(), nullable=True))
    op.create_table("warehouse_areas",
        sa.Column("warehouse_id", sa.Integer(), sa.ForeignKey("warehouses.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("area_id", sa.Integer(), sa.ForeignKey("areas.id", ondelete="CASCADE"), primary_key=True))
    op.create_table("products",
        sa.Column("id", sa.Integer(), primary_key=True), sa.Column("sku", sa.String(80), nullable=False, unique=True),
        sa.Column("name", sa.String(160), nullable=False), sa.Column("unit", sa.String(40), nullable=False),
        sa.Column("weight_grams", sa.Integer(), nullable=False, server_default="0"), sa.Column("volume_ml", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("handling_class", sa.String(60), nullable=False, server_default="standard"), sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.CheckConstraint("weight_grams >= 0 AND volume_ml >= 0", name="ck_products_nonnegative_capacity"))
    op.create_table("inventory_balances",
        sa.Column("id", sa.Integer(), primary_key=True), sa.Column("warehouse_id", sa.Integer(), sa.ForeignKey("warehouses.id"), nullable=False),
        sa.Column("product_id", sa.Integer(), sa.ForeignKey("products.id"), nullable=False), sa.Column("on_hand", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reserved", sa.Integer(), nullable=False, server_default="0"), sa.UniqueConstraint("warehouse_id", "product_id", name="uq_inventory_warehouse_product"),
        sa.CheckConstraint("on_hand >= 0 AND reserved >= 0 AND reserved <= on_hand", name="ck_inventory_valid_quantities"))
    op.create_table("customers",
        sa.Column("id", sa.Integer(), primary_key=True), sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True, unique=True),
        sa.Column("display_name", sa.String(160), nullable=False), sa.Column("phone", sa.String(40), nullable=True))
    op.create_table("addresses",
        sa.Column("id", sa.Integer(), primary_key=True), sa.Column("customer_id", sa.Integer(), sa.ForeignKey("customers.id", ondelete="CASCADE"), nullable=False),
        sa.Column("area_id", sa.Integer(), sa.ForeignKey("areas.id"), nullable=False), sa.Column("label", sa.String(80), nullable=False),
        sa.Column("address_text", sa.String(500), nullable=False), sa.Column("landmark", sa.String(240), nullable=True),
        sa.Column("instructions", sa.String(500), nullable=True), sa.Column("unattended_allowed", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table("delivery_slots",
        sa.Column("id", sa.Integer(), primary_key=True), sa.Column("name", sa.String(80), nullable=False, unique=True),
        sa.Column("start_local", sa.Time(), nullable=False), sa.Column("end_local", sa.Time(), nullable=False),
        sa.CheckConstraint("start_local < end_local", name="ck_slot_positive_duration"))
    op.create_table("subscriptions",
        sa.Column("id", sa.Integer(), primary_key=True), sa.Column("customer_id", sa.Integer(), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("address_id", sa.Integer(), sa.ForeignKey("addresses.id"), nullable=False), sa.Column("slot_id", sa.Integer(), sa.ForeignKey("delivery_slots.id"), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()), sa.Column("start_date", sa.Date(), nullable=False), sa.Column("end_date", sa.Date(), nullable=True))
    op.create_table("subscription_lines",
        sa.Column("id", sa.Integer(), primary_key=True), sa.Column("subscription_id", sa.Integer(), sa.ForeignKey("subscriptions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("product_id", sa.Integer(), sa.ForeignKey("products.id"), nullable=False), sa.Column("quantity", sa.Integer(), nullable=False),
        sa.UniqueConstraint("subscription_id", "product_id", name="uq_subscription_product"), sa.CheckConstraint("quantity > 0", name="ck_subscription_quantity_positive"))
    op.create_table("orders",
        sa.Column("id", sa.Integer(), primary_key=True), sa.Column("customer_id", sa.Integer(), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("address_id", sa.Integer(), sa.ForeignKey("addresses.id"), nullable=False), sa.Column("delivery_date", sa.Date(), nullable=False),
        sa.Column("slot_id", sa.Integer(), sa.ForeignKey("delivery_slots.id"), nullable=False), sa.Column("status", sa.String(24), nullable=False, server_default="draft"),
        sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("status IN ('draft','locked','planned','published','in_delivery','completed','failed','cancelled')", name="ck_order_status"))
    op.create_table("order_lines",
        sa.Column("id", sa.Integer(), primary_key=True), sa.Column("order_id", sa.Integer(), sa.ForeignKey("orders.id", ondelete="CASCADE"), nullable=False),
        sa.Column("product_id", sa.Integer(), sa.ForeignKey("products.id"), nullable=True), sa.Column("product_name_snapshot", sa.String(160), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False), sa.Column("unit_snapshot", sa.String(40), nullable=False),
        sa.CheckConstraint("quantity > 0", name="ck_order_line_quantity_positive"))
    op.create_table("riders",
        sa.Column("id", sa.Integer(), primary_key=True), sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True, unique=True),
        sa.Column("display_name", sa.String(160), nullable=False), sa.Column("max_weight_grams", sa.Integer(), nullable=False),
        sa.Column("max_volume_ml", sa.Integer(), nullable=False), sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.CheckConstraint("max_weight_grams > 0 AND max_volume_ml > 0", name="ck_rider_capacity_positive"))
    op.create_table("rider_availability",
        sa.Column("id", sa.Integer(), primary_key=True), sa.Column("rider_id", sa.Integer(), sa.ForeignKey("riders.id", ondelete="CASCADE"), nullable=False),
        sa.Column("slot_id", sa.Integer(), sa.ForeignKey("delivery_slots.id"), nullable=False), sa.Column("weekday", sa.Integer(), nullable=False),
        sa.Column("available", sa.Boolean(), nullable=False, server_default=sa.true()), sa.UniqueConstraint("rider_id", "slot_id", "weekday", name="uq_rider_slot_weekday"),
        sa.CheckConstraint("weekday BETWEEN 0 AND 6", name="ck_rider_weekday"))


def downgrade() -> None:
    for table in ("rider_availability", "riders", "order_lines", "orders", "subscription_lines", "subscriptions", "delivery_slots", "addresses", "customers", "inventory_balances", "products", "warehouse_areas", "warehouses", "areas", "users"):
        op.drop_table(table)
