import json
import uuid
from datetime import date, datetime, time, timezone

import pytest
from sqlalchemy import Boolean, CheckConstraint, Column, Date, DateTime, ForeignKey, Index, Integer, JSON, MetaData, Table, Text, Time, UniqueConstraint, create_engine, insert, text
from sqlalchemy.orm import Session

from app.database import Base
from app.legacy_migration import LegacyMigrationError, migrate_legacy_archive
from app.legacy_schema import LEGACY_COLUMNS, LEGACY_FOREIGN_KEYS, LEGACY_REVISION
from app.models import LegacyIdMapping, LegacyMigrationRun, LegacyRecordArchive, User
from app.security import verify_password


def make_source(path, users):
    path_text = str(path)
    engine = create_engine(path_text if "://" in path_text else f"sqlite:///{path_text}")
    metadata = MetaData()
    tables = {}
    foreign_keys_by_column = {}
    for child, local, parent, remote in LEGACY_FOREIGN_KEYS:
        foreign_keys_by_column.setdefault((child, local), ForeignKey(f"{parent}.{remote}"))
    for name, names in LEGACY_COLUMNS.items():
        columns = []
        for column_name in sorted(names):
            col_type = Integer
            if column_name in {"email", "password_hash", "role", "display_name", "name", "city", "country_code", "address_label", "sku", "unit", "handling_class", "phone", "label", "address_text", "landmark", "instructions", "status", "action", "object_type", "object_id", "travel_provider", "solver_status", "distance_unit", "error_detail", "reason_code", "explanation", "client_event_id", "note", "product_name_snapshot", "unit_snapshot"}:
                col_type = Text
            elif column_name in {"active", "available", "unattended_allowed"}:
                col_type = Boolean
            elif column_name in {"weekdays", "details"}:
                col_type = JSON
            elif column_name in {"start_date", "end_date", "delivery_date"}:
                col_type = Date
            elif column_name in {"start_local", "end_local"}:
                col_type = Time
            elif column_name.endswith("_at") or column_name in {"departure_local", "return_local"}:
                col_type = DateTime(timezone=True)
            if name == "users" and column_name == "id":
                columns.append(Column(column_name, Integer, primary_key=True))
            elif column_name == "id":
                columns.append(Column(column_name, col_type, primary_key=True))
            elif (name, column_name) in foreign_keys_by_column:
                columns.append(Column(column_name, Integer, foreign_keys_by_column[(name, column_name)]))
            else:
                columns.append(Column(column_name, col_type, nullable=True))
        if name == "warehouse_areas":
            columns.extend([])
            columns = [
                Column("warehouse_id", Integer, foreign_keys_by_column[(name, "warehouse_id")], primary_key=True),
                Column("area_id", Integer, foreign_keys_by_column[(name, "area_id")], primary_key=True),
            ]
        constraints = []
        if name == "users":
            constraints += [UniqueConstraint("email", name="uq_users_email"), CheckConstraint("role IN ('dispatcher','rider','customer')", name="ck_users_role")]
        elif name == "areas":
            constraints += [UniqueConstraint("name", name="uq_areas_name")]
        elif name == "warehouses":
            constraints += [UniqueConstraint("name", name="uq_warehouses_name")]
        elif name == "products":
            constraints += [UniqueConstraint("sku", name="uq_products_sku"), CheckConstraint("weight_grams >= 0 AND volume_ml >= 0", name="ck_products_nonnegative_capacity")]
        elif name == "inventory_balances":
            constraints += [UniqueConstraint("warehouse_id", "product_id", name="uq_inventory_warehouse_product"), CheckConstraint("on_hand >= 0 AND reserved >= 0 AND reserved <= on_hand", name="ck_inventory_valid_quantities")]
        elif name == "customers":
            constraints += [UniqueConstraint("user_id", name="uq_customers_user_id")]
        elif name == "delivery_slots":
            constraints += [UniqueConstraint("name", name="uq_delivery_slots_name"), CheckConstraint("start_local < end_local", name="ck_slot_positive_duration")]
        elif name == "subscription_lines":
            constraints += [UniqueConstraint("subscription_id", "product_id", name="uq_subscription_product"), CheckConstraint("quantity > 0", name="ck_subscription_quantity_positive")]
        elif name == "orders":
            constraints += [UniqueConstraint("source_subscription_id", "delivery_date", name="uq_order_subscription_delivery_date"), CheckConstraint("status IN ('draft','locked','planned','published','in_delivery','completed','failed','cancelled')", name="ck_order_status")]
        elif name == "order_lines":
            constraints += [CheckConstraint("quantity > 0", name="ck_order_line_quantity_positive")]
        elif name == "riders":
            constraints += [UniqueConstraint("user_id", name="uq_riders_user_id"), CheckConstraint("max_weight_grams > 0 AND max_volume_ml > 0", name="ck_rider_capacity_positive")]
        elif name == "rider_availability":
            constraints += [UniqueConstraint("rider_id", "slot_id", "weekday", name="uq_rider_slot_weekday"), CheckConstraint("weekday BETWEEN 0 AND 6", name="ck_rider_weekday")]
        elif name == "inventory_reservations":
            constraints += [UniqueConstraint("order_id", "product_id", name="uq_reservation_order_product"), CheckConstraint("quantity > 0", name="ck_reservation_positive_quantity"), CheckConstraint("status IN ('reserved','released')", name="ck_reservation_status")]
        elif name == "planning_jobs":
            constraints += [CheckConstraint("status IN ('pending','running','succeeded','failed')", name="ck_planning_job_status")]
        elif name == "plan_versions":
            constraints += [UniqueConstraint("delivery_date", "version_number", name="uq_plan_date_version"), UniqueConstraint("planning_job_id", name="uq_plan_versions_planning_job"), CheckConstraint("status IN ('draft','approved','published','superseded')", name="ck_plan_version_status")]
        elif name == "plan_routes":
            constraints += [UniqueConstraint("plan_version_id", "slot_id", "rider_id", name="uq_plan_route_rider_slot")]
        elif name == "plan_stops":
            constraints += [UniqueConstraint("plan_version_id", "order_id", name="uq_plan_order_once"), UniqueConstraint("route_id", "sequence", name="uq_route_stop_sequence")]
        elif name == "rider_stop_events":
            constraints += [UniqueConstraint("client_event_id", name="uq_rider_stop_event_client_id")]
        elif name == "plan_unassigned":
            constraints += [UniqueConstraint("plan_version_id", "order_id", name="uq_plan_unassigned_order_once")]
        tables[name] = Table(name, metadata, *columns, *constraints)
        if name == "planning_jobs":
            Index("uq_planning_job_active_delivery_date", tables[name].c.delivery_date, unique=True,
                  sqlite_where=text("status IN ('pending','running')"),
                  postgresql_where=text("status IN ('pending','running')"))
    version = Table("alembic_version", metadata, Column("version_num", Text, primary_key=True))
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(insert(version).values(version_num=LEGACY_REVISION))
        connection.execute(insert(tables["users"]), users)
        dispatcher_user = next((user for user in users if user["role"] == "dispatcher"), None)
        customer_user = next((user for user in users if user["role"] == "customer"), None)
        user_id = customer_user["id"] if customer_user else None
        rider_user = next((user for user in users if user["role"] == "rider"), None)
        connection.execute(insert(tables["areas"]).values(id=3, name="North", city="Hyderabad", country_code="IN", active=True))
        connection.execute(insert(tables["warehouses"]).values(id=5, name="Warehouse A", address_label="Legacy depot", active=True))
        connection.execute(insert(tables["warehouse_areas"]).values(warehouse_id=5, area_id=3))
        connection.execute(insert(tables["products"]).values(id=7, sku="MILK-1", name="Milk", unit="bottle", weight_grams=1000, volume_ml=1000, handling_class="cold", active=True))
        connection.execute(insert(tables["inventory_balances"]).values(id=8, warehouse_id=5, product_id=7, on_hand=20, reserved=2))
        connection.execute(insert(tables["customers"]).values(id=31, user_id=user_id, display_name="Legacy Customer", phone="555"))
        connection.execute(insert(tables["addresses"]).values(id=32, customer_id=31, area_id=3, label="Home", address_text="Legacy address", unattended_allowed=False))
        connection.execute(insert(tables["delivery_slots"]).values(id=33, name="Early", start_local=time(5, 0), end_local=time(6, 0)))
        connection.execute(insert(tables["subscriptions"]).values(id=34, customer_id=31, address_id=32, slot_id=33, active=True,
            weekdays=[0, 1, 2, 3, 4, 5, 6], start_date=date(2026, 1, 1)))
        connection.execute(insert(tables["subscription_lines"]).values(id=35, subscription_id=34, product_id=7, quantity=1))
        connection.execute(insert(tables["orders"]).values(id=41, source_subscription_id=34, customer_id=31, address_id=32,
            delivery_date=date(2026, 1, 2), slot_id=33, assigned_warehouse_id=5, status="completed", snapshot_area_id=3,
            snapshot_area_name="North", snapshot_address_text="Legacy address", created_at=datetime(2026, 1, 1, tzinfo=timezone.utc)))
        connection.execute(insert(tables["order_lines"]).values(id=42, order_id=41, product_id=7,
            product_name_snapshot="Milk", quantity=1, unit_snapshot="bottle"))
        connection.execute(insert(tables["inventory_reservations"]).values(id=43, order_id=41, warehouse_id=5,
            product_id=7, quantity=1, status="reserved", created_at=datetime(2026, 1, 1, tzinfo=timezone.utc)))
        connection.execute(insert(tables["audit_events"]).values(id=44, actor_user_id=dispatcher_user["id"] if dispatcher_user else None, action="order.completed",
            object_type="order", object_id="41", details={"legacy": True}, created_at=datetime(2026, 1, 2, tzinfo=timezone.utc)))
        if rider_user:
            connection.execute(insert(tables["riders"]).values(id=45, user_id=rider_user["id"], display_name="Legacy Rider",
                max_weight_grams=10000, max_volume_ml=20000, active=True))
            connection.execute(insert(tables["rider_availability"]).values(id=46, rider_id=45, slot_id=33, weekday=4, available=True))
            connection.execute(insert(tables["planning_jobs"]).values(id=50, delivery_date=date(2026, 1, 2),
                requested_by_user_id=user_id, status="succeeded", travel_provider="legacy-provider", created_at=datetime(2026, 1, 1, tzinfo=timezone.utc)))
            connection.execute(insert(tables["plan_versions"]).values(id=60, planning_job_id=50,
                delivery_date=date(2026, 1, 2), version_number=1, status="published", solver_status="ok",
                travel_provider="legacy-provider", distance_unit="meters", total_distance_units=1200,
                total_route_minutes=30, total_orders=1, assigned_orders=1, unassigned_orders=0,
                created_at=datetime(2026, 1, 1, tzinfo=timezone.utc)))
            connection.execute(insert(tables["plan_routes"]).values(id=70, plan_version_id=60, warehouse_id=5,
                slot_id=33, rider_id=45, departure_local=datetime(2026, 1, 2, 5, 0), return_local=datetime(2026, 1, 2, 5, 30),
                total_distance_units=1200, route_duration_minutes=30, stop_count=1, total_weight_grams=1000, total_volume_ml=1000))
            connection.execute(insert(tables["plan_stops"]).values(id=80, plan_version_id=60, route_id=70,
                order_id=41, sequence=1, planned_arrival=datetime(2026, 1, 2, 5, 15), travel_from_previous_minutes=15,
                distance_from_previous_units=1200, weight_grams=1000, volume_ml=1000))
            connection.execute(insert(tables["rider_stop_events"]).values(id=90, stop_id=80, order_id=41,
                rider_user_id=rider_user["id"], client_event_id="legacy-event-90", outcome="completed",
                occurred_at=datetime(2026, 1, 2, 5, 17, tzinfo=timezone.utc), created_at=datetime(2026, 1, 2, 5, 17, tzinfo=timezone.utc)))
    return engine


def make_target(path):
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)"))
        connection.execute(text("INSERT INTO alembic_version(version_num) VALUES ('20261222_0008')"))
    return engine


def test_archive_import_preserves_users_hashes_ids_relationship_rows_and_is_idempotent(tmp_path):
    from pwdlib import PasswordHash

    legacy_hash = PasswordHash.recommended().hash("existing-legacy-password")
    rider_hash = PasswordHash.recommended().hash("existing-rider-password")
    source = make_source(tmp_path / "legacy.db", [{
        "id": 17, "email": "Dispatcher@Example.com", "password_hash": legacy_hash,
        "role": "dispatcher", "display_name": "Existing Dispatcher", "active": True,
        "created_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
    }, {
        "id": 18, "email": "rider@example.com", "password_hash": rider_hash,
        "role": "rider", "display_name": "Existing Rider", "active": True,
        "created_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
    }, {
        "id": 19, "email": "customer@example.com", "password_hash": PasswordHash.recommended().hash("existing-customer-password"),
        "role": "customer", "display_name": "Existing Customer", "active": True,
        "created_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
    }])
    with source.begin() as connection:
        connection.execute(text(
            "INSERT INTO areas(id, name) VALUES (:id, :name)"
        ), [{"id": number + 1000, "name": f"bulk-{number}"} for number in range(1, 511)])
    target = make_target(tmp_path / "optroute_migration_test.db")
    migration_id = str(uuid.uuid4())

    result = migrate_legacy_archive(source, target, migration_id)
    assert result["status"] == "completed"
    assert result["total_rows"] == sum(result["row_counts"].values())

    with Session(target) as db:
        user = db.get(User, "17")
        assert user.email == "Dispatcher@Example.com"
        assert user.full_name == "Existing Dispatcher"
        assert user.role == "dispatcher"
        assert user.is_active is True
        assert user.password_hash == legacy_hash
        assert verify_password("existing-legacy-password", user.password_hash)
        assert db.query(User).count() == 3
        rider = db.get(User, "18")
        assert rider.role == "rider"
        assert rider.password_hash == rider_hash
        assert db.get(User, "19").role == "customer"
        assert db.query(LegacyRecordArchive).filter_by(migration_run_id=migration_id).count() == result["total_rows"]
        archived_order = db.query(LegacyRecordArchive).filter_by(migration_run_id=migration_id, source_table="orders").one()
        assert json.loads(archived_order.row_json)["customer_id"] == 31
        archived_customer = db.query(LegacyRecordArchive).filter_by(migration_run_id=migration_id, source_table="customers").one()
        assert json.loads(archived_customer.row_json)["user_id"] == 19
        archived_plan = db.query(LegacyRecordArchive).filter_by(migration_run_id=migration_id, source_table="plan_routes").one()
        assert json.loads(archived_plan.row_json)["rider_id"] == 45
        archived_event = db.query(LegacyRecordArchive).filter_by(migration_run_id=migration_id, source_table="rider_stop_events").one()
        assert json.loads(archived_event.row_json)["stop_id"] == 80
        user_map = db.query(LegacyIdMapping).filter_by(migration_run_id=migration_id, source_table="users", target_table="users").one()
        assert user_map.target_pk == "17"
        assert db.get(LegacyMigrationRun, migration_id).status == "completed"
        from app.main import login
        from app.schemas import LoginRequest
        login_result = login(LoginRequest(email="dispatcher@example.com", password="existing-legacy-password"), db)
        db.refresh(user)
        assert login_result.access_token
        assert user.password_hash.startswith("pbkdf2_sha256$")
        assert verify_password("existing-legacy-password", user.password_hash)

    replay = migrate_legacy_archive(source, target, migration_id)
    assert replay["status"] == "already_completed"
    assert replay["total_rows"] == result["total_rows"]
    source.dispose()
    target.dispose()


def test_operational_conversion_promotes_safe_orders_and_preserves_archive_and_event_history(tmp_path):
    from app.legacy_conversion import convert_archived_operational_data
    from app.models import Customer, DailyOrderSnapshot, DeliveryEvent, DeliveryTask, Order, OrderItem, Product, Rider

    source = make_source(tmp_path / "legacy.db", [{
        "id": 19, "email": "customer@example.com", "password_hash": "legacy-hash",
        "role": "customer", "display_name": "Legacy Customer", "active": True,
        "created_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
    }, {
        "id": 18, "email": "rider@example.com", "password_hash": "legacy-rider-hash",
        "role": "rider", "display_name": "Legacy Rider", "active": True,
        "created_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
    }])
    target = make_target(tmp_path / "optroute_migration_test.db")
    migration_id = str(uuid.uuid4())
    migrate_legacy_archive(source, target, migration_id)

    result = convert_archived_operational_data(target, migration_id)
    assert result["status"] == "completed"
    assert result["by_source_table"]["orders"] == {"converted": 1, "blocked": 0}
    assert result["by_source_table"]["subscriptions"]["blocked"] == 1
    with Session(target) as db:
        assert db.get(Customer, "31").address == "Legacy address"
        assert db.get(Customer, "31").latitude is None
        assert db.get(Product, "7").sku == "MILK-1"
        assert db.get(Rider, "45").availability == "unknown"
        order = db.get(Order, "41")
        assert order.status == "delivered"
        task = db.query(DeliveryTask).filter_by(order_id="41").one()
        assert task.state == "completed"
        snapshot = db.query(DailyOrderSnapshot).filter_by(order_id="41").one()
        assert snapshot.permanent_route_id is None
        line = db.query(OrderItem).filter_by(order_id="41").one()
        assert line.quantity == 1 and line.packet_count is None
        event = db.query(DeliveryEvent).filter_by(order_id="41").one()
        assert event.delivery_task_id == task.id
        assert json.loads(event.details)["legacy_stop_id"] == 80
        archived = db.query(LegacyRecordArchive).filter_by(migration_run_id=migration_id, source_table="orders").one()
        assert json.loads(archived.row_json)["status"] == "completed"
        archive_count = db.query(LegacyRecordArchive).filter_by(migration_run_id=migration_id).count()

    replay = convert_archived_operational_data(target, migration_id)
    assert replay == result
    with Session(target) as db:
        assert db.query(Order).count() == 1
        assert db.query(LegacyRecordArchive).filter_by(migration_run_id=migration_id).count() == archive_count
    source.dispose()
    target.dispose()


def test_operational_conversion_blocks_all_duplicate_customer_date_orders(tmp_path):
    from app.legacy_conversion import convert_archived_operational_data
    from app.models import LegacyOperationalConversionRecord, Order

    source = make_source(tmp_path / "legacy.db", [])
    with source.begin() as connection:
        connection.execute(text("""
            INSERT INTO orders (id, customer_id, address_id, delivery_date, slot_id,
                assigned_warehouse_id, status, snapshot_address_text)
            VALUES (99, 31, 32, '2026-01-02', 33, 5, 'planned', 'Legacy address')
        """))
        connection.execute(text("""
            INSERT INTO order_lines (id, order_id, product_id, product_name_snapshot, quantity, unit_snapshot)
            VALUES (100, 99, 7, 'Milk', 1, 'bottle')
        """))
    target = make_target(tmp_path / "optroute_migration_test.db")
    migration_id = str(uuid.uuid4())
    archive = migrate_legacy_archive(source, target, migration_id)
    result = convert_archived_operational_data(target, migration_id)
    assert result["by_source_table"]["orders"] == {"converted": 0, "blocked": 2}
    with Session(target) as db:
        assert db.query(Order).count() == 0
        blocked_orders = db.query(LegacyOperationalConversionRecord).filter_by(
            conversion_run_id=result["conversion_run_id"], source_table="orders", conversion_status="blocked").count()
        assert blocked_orders == 2
        assert db.query(LegacyRecordArchive).filter_by(migration_run_id=migration_id).count() == archive["total_rows"]
    source.dispose()
    target.dispose()


def test_operational_conversion_conflict_rolls_back_without_touching_archive(tmp_path):
    from app.legacy_conversion import LegacyConversionError, convert_archived_operational_data
    from app.models import Customer, LegacyOperationalConversionRun, Product

    source = make_source(tmp_path / "legacy.db", [])
    target = make_target(tmp_path / "optroute_migration_test.db")
    migration_id = str(uuid.uuid4())
    archive = migrate_legacy_archive(source, target, migration_id)
    with Session(target) as db:
        db.add(Product(id="existing-product", sku="MILK-1", name="Conflict", quantity_unit="bottle"))
        db.commit()
    with pytest.raises(LegacyConversionError, match="Product ID or SKU conflicts"):
        convert_archived_operational_data(target, migration_id)
    with Session(target) as db:
        assert db.query(Customer).count() == 0
        assert db.query(LegacyOperationalConversionRun).count() == 0
        assert db.query(LegacyRecordArchive).filter_by(migration_run_id=migration_id).count() == archive["total_rows"]
    source.dispose()
    target.dispose()


def test_duplicate_casefold_emails_roll_back_all_imported_rows(tmp_path):
    base = {"password_hash": "unchanged-hash", "role": "dispatcher", "display_name": "User",
            "active": True, "created_at": datetime(2026, 1, 1, tzinfo=timezone.utc)}
    source = make_source(tmp_path / "legacy.db", [
        {**base, "id": 1, "email": "person@example.com"},
        {**base, "id": 2, "email": "PERSON@example.com"},
    ])
    target = make_target(tmp_path / "optroute_migration_test.db")
    migration_id = str(uuid.uuid4())
    with pytest.raises(LegacyMigrationError, match="duplicate case-insensitive"):
        migrate_legacy_archive(source, target, migration_id)
    with Session(target) as db:
        assert db.query(User).count() == 0
        assert db.query(LegacyRecordArchive).count() == 0
        assert db.get(LegacyMigrationRun, migration_id).status == "failed"
    source.dispose()
    target.dispose()


def test_unknown_role_aborts_and_changed_source_cannot_reuse_run_id(tmp_path):
    source = make_source(tmp_path / "legacy.db", [{
        "id": 4, "email": "person@example.com", "password_hash": "legacy-hash",
        "role": "superadmin", "display_name": "User", "active": True,
        "created_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
    }])
    with source.begin() as connection:
        connection.execute(text(
            "INSERT INTO areas(id, name) VALUES (:id, :name)"
        ), [{"id": number + 1000, "name": f"bulk-{number}"} for number in range(1, 511)])
    target = make_target(tmp_path / "optroute_migration_test.db")
    migration_id = str(uuid.uuid4())
    with pytest.raises(LegacyMigrationError, match="no approved role mapping"):
        migrate_legacy_archive(source, target, migration_id)
    with Session(target) as db:
        assert db.query(User).count() == 0
        assert db.query(LegacyRecordArchive).count() == 0
        assert db.get(LegacyMigrationRun, migration_id).status == "failed"
    with pytest.raises(LegacyMigrationError, match="no approved role mapping"):
        migrate_legacy_archive(source, target, migration_id)
    with Session(target) as db:
        assert db.query(LegacyRecordArchive).count() == 0
    with source.begin() as connection:
        connection.execute(text("UPDATE users SET role='dispatcher' WHERE id=4"))
    with pytest.raises(LegacyMigrationError, match="changed source data"):
        migrate_legacy_archive(source, target, migration_id)
    source.dispose()
    target.dispose()


def test_stage_target_and_exact_legacy_schema_are_required(tmp_path):
    source = make_source(tmp_path / "legacy.db", [])
    wrong_target = create_engine(f"sqlite:///{tmp_path / 'ordinary.db'}")
    with pytest.raises(LegacyMigrationError, match="must end with"):
        migrate_legacy_archive(source, wrong_target, str(uuid.uuid4()))
    source.dispose()
    wrong_target.dispose()


def test_broken_source_foreign_key_aborts_before_target_writes(tmp_path):
    source = make_source(tmp_path / "legacy.db", [])
    with source.begin() as connection:
        connection.execute(text("INSERT INTO customers(id, user_id, display_name) VALUES (99, 404, 'orphan')"))
    target = make_target(tmp_path / "optroute_migration_test.db")
    with pytest.raises(LegacyMigrationError, match="broken foreign-key reference"):
        migrate_legacy_archive(source, target, str(uuid.uuid4()))
    with Session(target) as db:
        assert db.query(User).count() == 0
        assert db.query(LegacyRecordArchive).count() == 0
        assert db.query(LegacyMigrationRun).count() == 0
    source.dispose()
    target.dispose()


def test_nonempty_target_is_never_merged_or_overwritten(tmp_path):
    source = make_source(tmp_path / "legacy.db", [])
    target = make_target(tmp_path / "optroute_migration_test.db")
    with target.begin() as connection:
        connection.execute(text(
            "INSERT INTO products(id, sku, name, quantity_unit, is_active) "
            "VALUES ('demo-existing', 'EXISTING', 'Existing', 'unit', 1)"
        ))
    with pytest.raises(LegacyMigrationError, match="Staged target is not empty"):
        migrate_legacy_archive(source, target, str(uuid.uuid4()))
    with target.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM products WHERE id='demo-existing'")).scalar_one() == 1
        assert connection.execute(text("SELECT count(*) FROM legacy_record_archive")).scalar_one() == 0
    source.dispose()
    target.dispose()
