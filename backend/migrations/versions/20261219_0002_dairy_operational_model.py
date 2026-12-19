"""Add dairy hierarchy, immutable order snapshots and versioned delivery plans.

Revision ID: 20261219_0002
Revises: 20261218_0001
"""
from alembic import op
import sqlalchemy as sa
from uuid import uuid4

revision = "20261219_0002"
down_revision = "20261218_0001"
branch_labels = None
depends_on = None

V2_NEW_TABLES = {
    "operational_setting_revisions", "order_finalization_batches", "daily_order_snapshots",
    "distribution_facilities", "permanent_routes", "route_polygon_versions",
    "customer_route_assignments", "subscriptions", "subscription_revisions",
    "subscription_revision_items", "delivery_tasks", "distribution_reports",
    "distribution_report_lines", "distribution_movements", "delivery_runs",
    "delivery_plan_versions", "daily_plan_heads", "delivery_plan_activation_events",
    "delivery_plan_stops", "plan_rider_assignments", "packet_manifests",
    "packet_manifest_lines", "delivery_event_items", "delivery_proof_records",
}


def _add_missing_columns(table, columns, deferred_foreign_keys=None):
    inspector = sa.inspect(op.get_bind())
    present = {column["name"] for column in inspector.get_columns(table)}
    for name, column in columns.items():
        if name not in present:
            col_args = list(column)
            foreign_keys = [arg for arg in col_args if isinstance(arg, sa.ForeignKey)]
            col_args = [arg for arg in col_args if not isinstance(arg, sa.ForeignKey)]
            if foreign_keys:
                deferred_foreign_keys.append((table, name, foreign_keys[0]))
            op.add_column(table, sa.Column(name, *col_args))


def upgrade():
    bind = op.get_bind()
    # Refuse an ambiguous identity migration rather than silently discard or merge orders.
    duplicate = bind.execute(sa.text("""
        SELECT customer_id, delivery_date, COUNT(*) AS n FROM orders
        GROUP BY customer_id, delivery_date HAVING COUNT(*) > 1 LIMIT 1
    """)).first()
    if duplicate:
        raise RuntimeError(
            "Cannot enforce one daily order per customer: duplicate customer_id and delivery_date "
            f"found ({duplicate[0]}, {duplicate[1]}). Resolve duplicates explicitly, then retry."
        )

    deferred = []
    _add_missing_columns("order_items", {
        "daily_order_snapshot_id": (sa.String(36),),
        "line_number": (sa.Integer(),),
        "product_name_snapshot": (sa.String(160),),
        "quantity_unit_snapshot": (sa.String(32),),
        "packet_count": (sa.Integer(),),
    })
    _add_missing_columns("gps_positions", {
        "delivery_run_id": (sa.String(36), sa.ForeignKey("delivery_runs.id", ondelete="RESTRICT")),
        "device_id": (sa.String(100),),
        "device_event_id": (sa.String(160),),
        "source_system": (sa.String(80),),
    }, deferred)
    _add_missing_columns("delivery_events", {
        "delivery_task_id": (sa.String(36), sa.ForeignKey("delivery_tasks.id", ondelete="RESTRICT")),
        "delivery_plan_version_id": (sa.String(36), sa.ForeignKey("delivery_plan_versions.id", ondelete="RESTRICT")),
        "delivery_plan_stop_id": (sa.String(36), sa.ForeignKey("delivery_plan_stops.id", ondelete="RESTRICT")),
        "source_system": (sa.String(80),),
        "idempotency_key": (sa.String(160),),
    }, deferred)
    _add_missing_columns("proof_of_delivery", {
        "delivery_task_id": (sa.String(36), sa.ForeignKey("delivery_tasks.id", ondelete="RESTRICT")),
    }, deferred)
    _add_missing_columns("exceptions", {
        "delivery_task_id": (sa.String(36), sa.ForeignKey("delivery_tasks.id", ondelete="RESTRICT")),
        "delivery_run_id": (sa.String(36), sa.ForeignKey("delivery_runs.id", ondelete="RESTRICT")),
    }, deferred)

    # Create referenced model tables first, delaying children that reference legacy tables
    # which need SQLite batch alteration below.
    from app.database import Base
    from app import models  # noqa: F401
    delayed_children = {"delivery_event_items", "delivery_proof_records"}
    Base.metadata.create_all(
        bind=bind,
        tables=[table for table in Base.metadata.sorted_tables
                if table.name in V2_NEW_TABLES and table.name not in delayed_children],
        checkfirst=True,
    )
    for table, column_name, foreign_key in deferred:
        target_table, target_column = foreign_key.target_fullname.split(".")
        with op.batch_alter_table(table) as batch:
            batch.create_foreign_key(
                f"fk_{table}_{column_name}_{target_table}",
                target_table, [column_name], [target_column], ondelete=foreign_key.ondelete,
            )
    order_item_fks = {fk.get("name") for fk in sa.inspect(bind).get_foreign_keys("order_items")}
    if "fk_order_items_snapshot_order" not in order_item_fks:
        with op.batch_alter_table("order_items") as batch:
            batch.create_foreign_key(
                "fk_order_items_snapshot_order", "daily_order_snapshots",
                ["daily_order_snapshot_id", "order_id"], ["id", "order_id"],
            )

    # Backfill stable task identity and preserve all legacy events/POD rows in place.
    existing_tasks = set(bind.execute(sa.text("SELECT order_id FROM delivery_tasks")).scalars())
    for order_id, status, created_at in bind.execute(sa.text("SELECT id, status, created_at FROM orders")):
        if order_id not in existing_tasks:
            state = {"delivered": "completed", "cancelled": "cancelled", "exception": "exception"}.get(status, "pending")
            bind.execute(sa.text("INSERT INTO delivery_tasks (id, order_id, state, created_at) VALUES (:id,:order_id,:state,:created_at)"),
                         {"id": str(uuid4()), "order_id": order_id, "state": state, "created_at": created_at})
    bind.execute(sa.text("""
        UPDATE delivery_events SET delivery_task_id = (
            SELECT t.id FROM delivery_tasks t WHERE t.order_id = delivery_events.order_id
        ) WHERE delivery_task_id IS NULL
    """))
    bind.execute(sa.text("""
        UPDATE proof_of_delivery SET delivery_task_id = (
            SELECT t.id FROM delivery_tasks t JOIN route_stops s ON s.order_id = t.order_id
            WHERE s.id = proof_of_delivery.route_stop_id LIMIT 1
        ) WHERE delivery_task_id IS NULL
    """))

    for name, table, cols, unique in [
        ("uq_orders_customer_delivery_date", "orders", ["customer_id", "delivery_date"], True),
        ("uq_order_items_id_order", "order_items", ["id", "order_id"], True),
        ("ix_gps_positions_delivery_run_id", "gps_positions", ["delivery_run_id"], False),
        ("uq_gps_positions_device_event", "gps_positions", ["rider_id", "device_id", "device_event_id"], True),
        ("ix_delivery_events_delivery_task_id", "delivery_events", ["delivery_task_id"], False),
        ("uq_delivery_events_context", "delivery_events", ["id", "delivery_task_id", "delivery_plan_version_id", "delivery_plan_stop_id"], True),
        ("uq_delivery_events_id_order", "delivery_events", ["id", "order_id"], True),
        ("uq_delivery_events_task_completion", "delivery_events", ["delivery_task_id"], True),
        ("uq_delivery_events_idempotency", "delivery_events", ["source_system", "idempotency_key"], True),
        ("ix_proof_of_delivery_delivery_task_id", "proof_of_delivery", ["delivery_task_id"], False),
        ("ix_exceptions_delivery_task_id", "exceptions", ["delivery_task_id"], False),
        ("ix_exceptions_delivery_run_id", "exceptions", ["delivery_run_id"], False),
    ]:
        existing = {idx["name"] for idx in sa.inspect(bind).get_indexes(table)}
        if name not in existing:
            # Partial uniqueness permits legacy records without operational idempotency tokens.
            if name == "uq_gps_positions_device_event":
                op.create_index(name, table, cols, unique=True,
                    sqlite_where=sa.text("device_event_id IS NOT NULL"),
                    postgresql_where=sa.text("device_event_id IS NOT NULL"))
            elif name == "uq_delivery_events_idempotency":
                op.create_index(name, table, cols, unique=True,
                    sqlite_where=sa.text("idempotency_key IS NOT NULL"),
                    postgresql_where=sa.text("idempotency_key IS NOT NULL"))
            elif name == "uq_delivery_events_task_completion":
                op.create_index(name, table, cols, unique=True,
                    sqlite_where=sa.text("delivery_plan_stop_id IS NOT NULL AND event_type = 'delivered'"),
                    postgresql_where=sa.text("delivery_plan_stop_id IS NOT NULL AND event_type = 'delivered'"))
            else:
                op.create_index(name, table, cols, unique=unique)

    # Add children only after the SQLite batch operations have installed their foreign keys.
    Base.metadata.create_all(
        bind=bind,
        tables=[Base.metadata.tables[name] for name in delayed_children & V2_NEW_TABLES],
        checkfirst=True,
    )

    _create_guards(bind.dialect.name)


def _create_guards(dialect):
    if dialect == "sqlite":
        statements = [
            """CREATE TRIGGER IF NOT EXISTS trg_facility_hierarchy_insert BEFORE INSERT ON distribution_facilities
            WHEN NOT ((NEW.facility_type='plant' AND NEW.parent_facility_id IS NULL) OR
              (NEW.facility_type='distribution_centre' AND NEW.parent_facility_id IS NOT NULL AND
               (SELECT facility_type FROM distribution_facilities WHERE id=NEW.parent_facility_id)='plant') OR
              (NEW.facility_type='dark_store' AND NEW.parent_facility_id IS NOT NULL AND
               (SELECT facility_type FROM distribution_facilities WHERE id=NEW.parent_facility_id)='distribution_centre'))
            BEGIN SELECT RAISE(ABORT, 'invalid facility hierarchy'); END""",
            """CREATE TRIGGER IF NOT EXISTS trg_facility_hierarchy_update BEFORE UPDATE OF facility_type,parent_facility_id ON distribution_facilities
            WHEN NOT ((NEW.facility_type='plant' AND NEW.parent_facility_id IS NULL) OR
              (NEW.facility_type='distribution_centre' AND NEW.parent_facility_id IS NOT NULL AND
               (SELECT facility_type FROM distribution_facilities WHERE id=NEW.parent_facility_id)='plant') OR
              (NEW.facility_type='dark_store' AND NEW.parent_facility_id IS NOT NULL AND
               (SELECT facility_type FROM distribution_facilities WHERE id=NEW.parent_facility_id)='distribution_centre'))
            BEGIN SELECT RAISE(ABORT, 'invalid facility hierarchy'); END""",
            """CREATE TRIGGER IF NOT EXISTS trg_facility_type_immutable BEFORE UPDATE OF facility_type ON distribution_facilities
            WHEN NEW.facility_type <> OLD.facility_type
            BEGIN SELECT RAISE(ABORT, 'facility type is immutable'); END""",
            """CREATE TRIGGER IF NOT EXISTS trg_permanent_route_dark_store_insert BEFORE INSERT ON permanent_routes
            WHEN NOT EXISTS (SELECT 1 FROM distribution_facilities WHERE id=NEW.dark_store_id AND facility_type='dark_store')
            BEGIN SELECT RAISE(ABORT, 'permanent route must belong to a dark store'); END""",
            """CREATE TRIGGER IF NOT EXISTS trg_permanent_route_dark_store_update BEFORE UPDATE OF dark_store_id ON permanent_routes
            WHEN NOT EXISTS (SELECT 1 FROM distribution_facilities WHERE id=NEW.dark_store_id AND facility_type='dark_store')
            BEGIN SELECT RAISE(ABORT, 'permanent route must belong to a dark store'); END""",
            """CREATE TRIGGER IF NOT EXISTS trg_customer_route_polygon_insert BEFORE INSERT ON customer_route_assignments
            WHEN NOT EXISTS (SELECT 1 FROM route_polygon_versions p WHERE p.id=NEW.polygon_version_id AND p.route_id=NEW.route_id)
            BEGIN SELECT RAISE(ABORT, 'route assignment polygon must belong to its route'); END""",
            """CREATE TRIGGER IF NOT EXISTS trg_customer_route_polygon_update BEFORE UPDATE OF route_id,polygon_version_id ON customer_route_assignments
            WHEN NOT EXISTS (SELECT 1 FROM route_polygon_versions p WHERE p.id=NEW.polygon_version_id AND p.route_id=NEW.route_id)
            BEGIN SELECT RAISE(ABORT, 'route assignment polygon must belong to its route'); END""",
            """CREATE TRIGGER IF NOT EXISTS trg_finalized_batch_immutable BEFORE UPDATE ON order_finalization_batches
            WHEN OLD.status='finalized' BEGIN SELECT RAISE(ABORT, 'finalized batch is immutable'); END""",
            """CREATE TRIGGER IF NOT EXISTS trg_finalized_batch_delete BEFORE DELETE ON order_finalization_batches
            WHEN OLD.status='finalized' BEGIN SELECT RAISE(ABORT, 'finalized batch is immutable'); END""",
            """CREATE TRIGGER IF NOT EXISTS trg_finalized_snapshot_insert BEFORE INSERT ON daily_order_snapshots
            WHEN (SELECT status FROM order_finalization_batches WHERE id=NEW.finalization_batch_id)='finalized'
            BEGIN SELECT RAISE(ABORT, 'finalized snapshots are immutable'); END""",
            """CREATE TRIGGER IF NOT EXISTS trg_finalized_snapshot_update BEFORE UPDATE ON daily_order_snapshots
            WHEN (SELECT status FROM order_finalization_batches WHERE id=OLD.finalization_batch_id)='finalized'
            BEGIN SELECT RAISE(ABORT, 'finalized snapshots are immutable'); END""",
            """CREATE TRIGGER IF NOT EXISTS trg_finalized_snapshot_delete BEFORE DELETE ON daily_order_snapshots
            WHEN (SELECT status FROM order_finalization_batches WHERE id=OLD.finalization_batch_id)='finalized'
            BEGIN SELECT RAISE(ABORT, 'finalized snapshots are immutable'); END""",
            """CREATE TRIGGER IF NOT EXISTS trg_finalized_order_item_insert BEFORE INSERT ON order_items
            WHEN NEW.daily_order_snapshot_id IS NOT NULL AND (SELECT b.status FROM daily_order_snapshots s JOIN order_finalization_batches b ON b.id=s.finalization_batch_id WHERE s.id=NEW.daily_order_snapshot_id)='finalized'
            BEGIN SELECT RAISE(ABORT, 'finalized snapshot lines are immutable'); END""",
            """CREATE TRIGGER IF NOT EXISTS trg_finalized_order_item_update BEFORE UPDATE ON order_items
            WHEN OLD.daily_order_snapshot_id IS NOT NULL AND (SELECT b.status FROM daily_order_snapshots s JOIN order_finalization_batches b ON b.id=s.finalization_batch_id WHERE s.id=OLD.daily_order_snapshot_id)='finalized'
            BEGIN SELECT RAISE(ABORT, 'finalized snapshot lines are immutable'); END""",
            """CREATE TRIGGER IF NOT EXISTS trg_finalized_order_item_delete BEFORE DELETE ON order_items
            WHEN OLD.daily_order_snapshot_id IS NOT NULL AND (SELECT b.status FROM daily_order_snapshots s JOIN order_finalization_batches b ON b.id=s.finalization_batch_id WHERE s.id=OLD.daily_order_snapshot_id)='finalized'
            BEGIN SELECT RAISE(ABORT, 'finalized snapshot lines are immutable'); END""",
            """CREATE TRIGGER IF NOT EXISTS trg_order_item_snapshot_order_insert BEFORE INSERT ON order_items
            WHEN NEW.daily_order_snapshot_id IS NOT NULL AND NOT EXISTS (
              SELECT 1 FROM daily_order_snapshots s WHERE s.id=NEW.daily_order_snapshot_id AND s.order_id=NEW.order_id)
            BEGIN SELECT RAISE(ABORT, 'snapshot order does not match order item'); END""",
            """CREATE TRIGGER IF NOT EXISTS trg_order_item_snapshot_order_update BEFORE UPDATE OF daily_order_snapshot_id,order_id ON order_items
            WHEN NEW.daily_order_snapshot_id IS NOT NULL AND NOT EXISTS (
              SELECT 1 FROM daily_order_snapshots s WHERE s.id=NEW.daily_order_snapshot_id AND s.order_id=NEW.order_id)
            BEGIN SELECT RAISE(ABORT, 'snapshot order does not match order item'); END""",
            """CREATE TRIGGER IF NOT EXISTS trg_delivery_task_no_uncomplete BEFORE UPDATE OF state ON delivery_tasks
            WHEN OLD.state='completed' AND NEW.state <> 'completed'
            BEGIN SELECT RAISE(ABORT, 'completed delivery task cannot be reopened'); END""",
            """CREATE TRIGGER IF NOT EXISTS trg_delivery_event_context_insert BEFORE INSERT ON delivery_events
            WHEN NEW.delivery_plan_stop_id IS NOT NULL AND NOT EXISTS (
              SELECT 1 FROM delivery_plan_stops s WHERE s.id=NEW.delivery_plan_stop_id
              AND s.delivery_task_id=NEW.delivery_task_id AND s.plan_version_id=NEW.delivery_plan_version_id)
            BEGIN SELECT RAISE(ABORT, 'delivery event plan context mismatch'); END""",
            """CREATE TRIGGER IF NOT EXISTS trg_delivery_event_task_order_insert BEFORE INSERT ON delivery_events
            WHEN NEW.delivery_task_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM delivery_tasks t WHERE t.id=NEW.delivery_task_id AND t.order_id=NEW.order_id)
            BEGIN SELECT RAISE(ABORT, 'delivery event task does not match order'); END""",
        ]
        for statement in statements:
            op.execute(statement)
    elif dialect == "postgresql":
        op.execute("""CREATE OR REPLACE FUNCTION validate_facility_hierarchy() RETURNS trigger AS $$ BEGIN
          IF (NEW.facility_type='plant' AND NEW.parent_facility_id IS NOT NULL) OR
             (NEW.facility_type='distribution_centre' AND NOT EXISTS (SELECT 1 FROM distribution_facilities WHERE id=NEW.parent_facility_id AND facility_type='plant')) OR
             (NEW.facility_type='dark_store' AND NOT EXISTS (SELECT 1 FROM distribution_facilities WHERE id=NEW.parent_facility_id AND facility_type='distribution_centre'))
          THEN RAISE EXCEPTION 'invalid facility hierarchy'; END IF; RETURN NEW; END; $$ LANGUAGE plpgsql""")
        op.execute("CREATE TRIGGER trg_facility_hierarchy BEFORE INSERT OR UPDATE OF facility_type,parent_facility_id ON distribution_facilities FOR EACH ROW EXECUTE FUNCTION validate_facility_hierarchy()")
        op.execute("""CREATE OR REPLACE FUNCTION validate_route_dark_store() RETURNS trigger AS $$ BEGIN
          IF NOT EXISTS (SELECT 1 FROM distribution_facilities WHERE id=NEW.dark_store_id AND facility_type='dark_store')
          THEN RAISE EXCEPTION 'permanent route must belong to a dark store'; END IF; RETURN NEW; END; $$ LANGUAGE plpgsql""")
        op.execute("CREATE TRIGGER trg_route_dark_store BEFORE INSERT OR UPDATE OF dark_store_id ON permanent_routes FOR EACH ROW EXECUTE FUNCTION validate_route_dark_store()")
        op.execute("""CREATE OR REPLACE FUNCTION prevent_finalized_mutation() RETURNS trigger AS $$ DECLARE batch_status text; snapshot_id text; BEGIN
          IF TG_TABLE_NAME='order_finalization_batches' THEN
            IF TG_OP <> 'INSERT' AND OLD.status='finalized' THEN RAISE EXCEPTION 'finalized operational snapshot is immutable'; END IF;
          ELSIF TG_TABLE_NAME='daily_order_snapshots' THEN
            IF TG_OP='INSERT' THEN SELECT status INTO batch_status FROM order_finalization_batches WHERE id=NEW.finalization_batch_id;
            ELSE SELECT status INTO batch_status FROM order_finalization_batches WHERE id=OLD.finalization_batch_id; END IF;
            IF batch_status='finalized' THEN RAISE EXCEPTION 'finalized operational snapshot is immutable'; END IF;
          ELSE
            IF TG_OP='INSERT' THEN snapshot_id := NEW.daily_order_snapshot_id; ELSE snapshot_id := OLD.daily_order_snapshot_id; END IF;
            SELECT b.status INTO batch_status FROM daily_order_snapshots s JOIN order_finalization_batches b ON b.id=s.finalization_batch_id WHERE s.id=snapshot_id;
            IF batch_status='finalized' THEN RAISE EXCEPTION 'finalized operational snapshot is immutable'; END IF;
          END IF;
          IF TG_OP='DELETE' THEN RETURN OLD; ELSE RETURN NEW; END IF; END; $$ LANGUAGE plpgsql""")
        for table in ("order_finalization_batches", "daily_order_snapshots", "order_items"):
            op.execute(f"CREATE TRIGGER trg_immutable_{table} BEFORE INSERT OR UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION prevent_finalized_mutation()")


def downgrade():
    # Deliberately fail closed: this revision may contain production history and cannot be
    # safely reversed by dropping its tables. Restore a backup to return to Phase 1.
    raise RuntimeError("This data-model migration is non-destructive and intentionally irreversible; restore a database backup instead.")
