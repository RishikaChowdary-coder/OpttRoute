"""Preserve fractional dairy quantities alongside the legacy integer quantity.

Revision ID: 20261220_0003
Revises: 20261219_0002
"""
from alembic import op
import sqlalchemy as sa

revision = "20261220_0003"
down_revision = "20261219_0002"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("order_items")}
    if "quantity_amount" not in columns:
        op.add_column("order_items", sa.Column("quantity_amount", sa.Numeric(12, 3), nullable=True))
    bind.execute(sa.text("UPDATE order_items SET quantity_amount = quantity WHERE quantity_amount IS NULL"))
    if bind.dialect.name == "sqlite":
        op.execute("""CREATE TRIGGER IF NOT EXISTS trg_order_item_quantity_amount_insert
          BEFORE INSERT ON order_items WHEN NEW.quantity_amount IS NOT NULL AND NEW.quantity_amount <= 0
          BEGIN SELECT RAISE(ABORT, 'quantity_amount must be positive'); END""")
        op.execute("""CREATE TRIGGER IF NOT EXISTS trg_order_item_quantity_amount_update
          BEFORE UPDATE OF quantity_amount ON order_items WHEN NEW.quantity_amount IS NOT NULL AND NEW.quantity_amount <= 0
          BEGIN SELECT RAISE(ABORT, 'quantity_amount must be positive'); END""")
    elif bind.dialect.name == "postgresql":
        op.create_check_constraint("ck_order_items_positive_quantity_amount", "order_items",
            "quantity_amount IS NULL OR quantity_amount > 0")


def downgrade():
    raise RuntimeError("This additive data migration is intentionally irreversible; restore a backup to downgrade.")
