from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.auth import create_access_token, hash_password, get_db
from app.config import settings
from app.db import Base
from app.main import app
from app.models import User
import app.planning as planning_module


@pytest.fixture
def client(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'operations.db'}", connect_args={"check_same_thread": False})
    TestingSession = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    Base.metadata.create_all(engine)
    with TestingSession.begin() as db:
        user = User(email="dispatcher@test.example", password_hash=hash_password("test-password"),
                    role="dispatcher", display_name="Test Dispatcher")
        rider = User(email="rider@test.example", password_hash=hash_password("test-password"),
                     role="rider", display_name="Test Rider")
        db.add_all([user, rider])
        db.flush()
        token = create_access_token(user)
        rider_token = create_access_token(rider)

    def override_db():
        with TestingSession() as db:
            yield db

    app.dependency_overrides[get_db] = override_db
    monkeypatch.setattr(planning_module, "SessionLocal", TestingSession)
    monkeypatch.setattr(settings, "order_cutoff_local", time(0, 0))
    with TestClient(app) as test_client:
        test_client.headers.update({"Authorization": f"Bearer {token}"})
        test_client.rider_token = rider_token
        yield test_client
    app.dependency_overrides.clear()
    Base.metadata.drop_all(engine)
    engine.dispose()


def test_operational_setup_order_lock_and_stock_reservation(client):
    area = client.post("/api/v1/areas", json={"name": "Test Area", "city": "Hyderabad"})
    assert area.status_code == 201, area.text
    area_id = area.json()["id"]

    warehouse = client.post("/api/v1/warehouses", json={
        "name": "Test Warehouse", "address_label": "Synthetic", "area_ids": [area_id],
    })
    assert warehouse.status_code == 201, warehouse.text
    warehouse_id = warehouse.json()["id"]

    product = client.post("/api/v1/products", json={
        "sku": "TEST-MILK", "name": "Milk", "unit": "bottle", "weight_grams": 1000, "volume_ml": 1000,
    })
    assert product.status_code == 201, product.text
    product_id = product.json()["id"]
    assert client.put(f"/api/v1/inventory/{warehouse_id}/{product_id}", json={"on_hand": 12}).status_code == 200

    slot = client.post("/api/v1/delivery-slots", json={
        "name": "Test Slot", "start_local": "05:00:00", "end_local": "06:00:00",
    })
    assert slot.status_code == 201, slot.text
    slot_id = slot.json()["id"]

    delivery_date = datetime.now(ZoneInfo(settings.default_timezone)).date() + timedelta(days=1)
    customer = client.post("/api/v1/customers", json={"display_name": "Synthetic Customer"})
    customer_id = customer.json()["id"]
    address = client.post(f"/api/v1/customers/{customer_id}/addresses", json={
        "area_id": area_id, "label": "Home", "address_text": "Synthetic test address",
        "landmark": "Demo landmark", "unattended_allowed": True,
    })
    address_id = address.json()["id"]

    rider = client.post("/api/v1/riders", json={
        "display_name": "Test Rider", "max_weight_grams": 5000, "max_volume_ml": 10000,
    })
    assert rider.status_code == 201, rider.text
    assert client.put(f"/api/v1/riders/{rider.json()['id']}/availability", json={
        "availability": [{"slot_id": slot_id, "weekday": delivery_date.weekday(), "available": True}],
    }).status_code == 200
    replacement_rider = client.post("/api/v1/riders", json={
        "display_name": "Replacement Rider", "max_weight_grams": 5000, "max_volume_ml": 10000,
    })
    assert replacement_rider.status_code == 201, replacement_rider.text
    assert client.put(f"/api/v1/riders/{replacement_rider.json()['id']}/availability", json={
        "availability": [{"slot_id": slot_id, "weekday": delivery_date.weekday(), "available": True}],
    }).status_code == 200

    subscription = client.post("/api/v1/subscriptions", json={
        "customer_id": customer_id, "address_id": address_id, "slot_id": slot_id,
        "start_date": delivery_date.isoformat(),
        "lines": [{"product_id": product_id, "quantity": 2}],
    })
    assert subscription.status_code == 201, subscription.text
    generated = client.post("/api/v1/orders/generate", params={"delivery_date": delivery_date.isoformat()})
    assert generated.status_code == 200 and generated.json()["created"] == 1
    repeated = client.post("/api/v1/orders/generate", params={"delivery_date": delivery_date.isoformat()})
    assert repeated.status_code == 200 and repeated.json()["skipped_existing"] == 1

    order_id = generated.json()["order_ids"][0]
    locked = client.post(f"/api/v1/orders/{order_id}/lock")
    assert locked.status_code == 200 and locked.json()["status"] == "locked"
    assert locked.json()["address_text"] == "Synthetic test address"
    assigned = client.post(f"/api/v1/orders/{order_id}/warehouse-assignment", json={"warehouse_id": warehouse_id})
    assert assigned.status_code == 200 and assigned.json()["status"] == "reserved"
    stock = client.get("/api/v1/inventory", params={"warehouse_id": warehouse_id}).json()[0]
    assert (stock["on_hand"], stock["reserved"], stock["available"]) == (12, 2, 10)

    job = client.post("/api/v1/planning/jobs", json={"delivery_date": delivery_date.isoformat()})
    assert job.status_code == 202, job.text
    completed = client.get(f"/api/v1/planning/jobs/{job.json()['id']}")
    assert completed.status_code == 200 and completed.json()["status"] == "succeeded", completed.text
    plan_id = completed.json()["result_plan_version_id"]
    plan = client.get(f"/api/v1/planning/plans/{plan_id}")
    assert plan.status_code == 200, plan.text
    assert plan.json()["assigned_orders"] == 1 and plan.json()["unassigned_orders"] == 0
    assert len(plan.json()["routes"]) == 1 and plan.json()["routes"][0]["stops"][0]["order_id"] == order_id
    route_id = plan.json()["routes"][0]["id"]
    current_rider_id = plan.json()["routes"][0]["rider_id"]
    replacement_id = replacement_rider.json()["id"] if current_rider_id != replacement_rider.json()["id"] else rider.json()["id"]
    overridden = client.post(f"/api/v1/planning/routes/{route_id}/rider-override", json={
        "rider_id": replacement_id, "reason": "Cover dispatcher absence",
    })
    assert overridden.status_code == 200, overridden.text
    assert overridden.json()["routes"][0]["rider_id"] == replacement_id
    approved = client.post(f"/api/v1/planning/plans/{plan_id}/approve")
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved"


def test_operations_endpoints_reject_non_dispatcher(client):
    payload = {"name": "Blocked", "city": "Hyderabad"}
    invalid = client.post("/api/v1/areas", json=payload, headers={"Authorization": "Bearer invalid"})
    assert invalid.status_code == 401
    rider = client.post("/api/v1/areas", json=payload,
                        headers={"Authorization": f"Bearer {client.rider_token}"})
    assert rider.status_code == 403


def test_dispatcher_shell_is_served_with_security_headers(client):
    page = client.get("/dispatcher")
    assert page.status_code == 200
    assert "OptRoute Dispatcher" in page.text
    assert page.headers["content-security-policy"].startswith("default-src 'self'")
    asset = client.get("/static/app.js")
    assert asset.status_code == 200 and "runPlanning" in asset.text
