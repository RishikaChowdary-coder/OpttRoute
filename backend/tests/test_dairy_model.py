from datetime import date, datetime, timezone
from pathlib import Path
import os
import sqlite3
import subprocess
import sys
import uuid

import pytest
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.models import (
    Customer, DeliveryPlanStop, DeliveryPlanVersion, DeliveryRun, DeliveryTask,
    DistributionFacility, DeliveryEvent, DailyOrderSnapshot, Order,
    OrderFinalizationBatch, Product, PermanentRoute, RoutePolygonVersion,
    CustomerRouteAssignment, User,
)


@pytest.fixture
def engine(tmp_path):
    db_path = tmp_path / "model.db"
    backend_dir = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    env["DATABASE_URL"] = f"sqlite:///{db_path}"
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=backend_dir, env=env, check=True)
    test_engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    @event.listens_for(test_engine, "connect")
    def enable_foreign_keys(dbapi_connection, _record):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")
    yield test_engine
    test_engine.dispose()


def _customer_order(session):
    customer = Customer(name="Customer", address="Address")
    session.add(customer)
    session.flush()
    order = Order(customer_id=customer.id, delivery_date="2026-12-19", address_snapshot="Address")
    session.add(order)
    session.flush()
    return customer, order


def test_facility_hierarchy_is_enforced_by_database(engine):
    with Session(engine) as session:
        invalid = DistributionFacility(facility_code="DC-X", name="DC", facility_type="distribution_centre")
        session.add(invalid)
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        plant = DistributionFacility(facility_code="P-1", name="Plant", facility_type="plant")
        session.add(plant)
        session.flush()
        centre = DistributionFacility(facility_code="DC-1", name="DC", facility_type="distribution_centre", parent=plant)
        session.add(centre)
        session.flush()
        dark = DistributionFacility(facility_code="DS-1", name="Store", facility_type="dark_store", parent=centre)
        session.add(dark)
        session.commit()


def test_daily_order_identity_and_finalized_snapshot_immutability(engine):
    with Session(engine) as session:
        customer, order = _customer_order(session)
        batch = OrderFinalizationBatch(
            service_date=date(2026, 12, 19), revision_no=1, source_system="test", idempotency_key="finalize-1"
        )
        session.add(batch)
        session.flush()
        session.add(OrderFinalizationBatch(
            service_date=date(2026, 12, 19), revision_no=2,
            source_system="test", idempotency_key="finalize-1",
        ))
        with pytest.raises(IntegrityError):
            session.flush()
        session.rollback()
        # The rollback also discards the preceding uncommitted setup; recreate it cleanly.
        customer, order = _customer_order(session)
        batch = OrderFinalizationBatch(
            service_date=date(2026, 12, 19), revision_no=1, source_system="test", idempotency_key="finalize-1"
        )
        session.add(batch)
        session.flush()
        snapshot = DailyOrderSnapshot(
            order_id=order.id, finalization_batch_id=batch.id, revision_no=1,
            customer_snapshot_json="{}", route_snapshot_json="{}", distribution_requirements_json="{}",
        )
        session.add(snapshot)
        session.commit()
        batch.status = "finalized"
        batch.finalized_at = datetime.now(timezone.utc)
        session.commit()

        with pytest.raises(IntegrityError):
            snapshot.customer_snapshot_json = '{"changed":true}'
            session.commit()
        session.rollback()

        duplicate = Order(customer_id=customer.id, delivery_date=order.delivery_date, address_snapshot="Address")
        session.add(duplicate)
        with pytest.raises(IntegrityError):
            session.commit()


def test_idempotency_and_stable_task_survive_plan_revisions(engine):
    with Session(engine) as session:
        customer, order = _customer_order(session)
        plant = DistributionFacility(facility_code="P", name="Plant", facility_type="plant")
        session.add(plant)
        session.flush()
        dc = DistributionFacility(facility_code="DC", name="DC", facility_type="distribution_centre", parent=plant)
        session.add(dc)
        session.flush()
        dark = DistributionFacility(facility_code="DS", name="Store", facility_type="dark_store", parent=dc)
        session.add(dark)
        session.flush()
        route = PermanentRoute(route_code="R-1", dark_store_id=dark.id)
        session.add(route)
        session.flush()
        batch = OrderFinalizationBatch(service_date=date(2026, 12, 19), revision_no=1,
                                       source_system="test", idempotency_key="batch-1", status="finalized")
        session.add(batch)
        session.flush()
        run = DeliveryRun(route_id=route.id, distribution_centre_id=dc.id, service_date=date(2026, 12, 19))
        task = DeliveryTask(order_id=order.id, state="completed")
        session.add_all([run, task])
        session.flush()
        versions = [DeliveryPlanVersion(distribution_centre_id=dc.id, service_date=date(2026, 12, 19),
                    finalization_batch_id=batch.id, version_no=n, status="approved",
                    optimization_source_system="optimizer", optimization_idempotency_key=f"request-{n}",
                    optimization_request_hash=f"hash-{n}") for n in (1, 2)]
        session.add_all(versions)
        session.flush()
        stops = [DeliveryPlanStop(plan_version_id=v.id, delivery_task_id=task.id, delivery_run_id=run.id, sequence_no=1)
                 for v in versions]
        session.add_all(stops)
        session.flush()
        event_row = DeliveryEvent(order_id=order.id, delivery_task_id=task.id,
                    delivery_plan_version_id=versions[0].id, delivery_plan_stop_id=stops[0].id,
                    event_type="delivered", source_system="rider-app", idempotency_key="confirm-1",
                    occurred_at=datetime.now(timezone.utc))
        session.add(event_row)
        session.commit()

        task.state = "pending"
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()
        assert session.scalar(select(DeliveryTask).where(DeliveryTask.id == task.id)).state == "completed"
        assert session.scalar(select(func.count()).select_from(DeliveryPlanStop).where(DeliveryPlanStop.delivery_task_id == task.id)) == 2

        duplicate_event = DeliveryEvent(order_id=order.id, delivery_task_id=task.id,
                    event_type="delivered", source_system="rider-app", idempotency_key="confirm-1",
                    occurred_at=datetime.now(timezone.utc))
        session.add(duplicate_event)
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

        duplicate_plan_request = DeliveryPlanVersion(
            distribution_centre_id=dc.id, service_date=date(2026, 12, 19),
            finalization_batch_id=batch.id, version_no=3, status="proposed",
            optimization_source_system="optimizer", optimization_idempotency_key="request-1",
            optimization_request_hash="another-hash",
        )
        session.add(duplicate_plan_request)
        with pytest.raises(IntegrityError):
            session.commit()


def test_upgrade_preserves_phase_one_records_and_backfills_task(tmp_path):
    db_path = tmp_path / "phase1.db"
    database_url = f"sqlite:///{db_path}"
    backend_dir = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    env["DATABASE_URL"] = database_url
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "20261218_0001"], cwd=backend_dir, env=env, check=True)
    connection = sqlite3.connect(db_path)
    connection.executescript("""
      INSERT INTO customers (id,name,address) VALUES ('customer-1','Existing','Existing address');
      INSERT INTO products (id,sku,name,quantity_unit,is_active) VALUES ('product-1','SKU-1','Milk','packet',1);
      INSERT INTO orders (id,customer_id,status,delivery_date,address_snapshot,is_demo_data,created_at)
        VALUES ('order-1','customer-1','delivered','2026-12-19','Existing address',0,'2026-12-18T10:00:00');
      INSERT INTO order_items (id,order_id,product_id,quantity) VALUES ('item-1','order-1','product-1',2);
      INSERT INTO delivery_events (id,order_id,event_type,details,occurred_at,received_at)
        VALUES ('event-1','order-1','delivered','{}','2026-12-19T08:00:00','2026-12-19T08:00:00');
    """)
    connection.commit()
    connection.close()

    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=backend_dir, env=env, check=True)
    connection = sqlite3.connect(db_path)
    assert connection.execute("SELECT id FROM orders WHERE id='order-1'").fetchone() == ("order-1",)
    assert connection.execute("SELECT quantity FROM order_items WHERE id='item-1'").fetchone() == (2,)
    assert connection.execute("SELECT delivery_task_id FROM delivery_events WHERE id='event-1'").fetchone()[0]
    assert connection.execute("SELECT state FROM delivery_tasks WHERE order_id='order-1'").fetchone() == ("completed",)
    connection.close()
