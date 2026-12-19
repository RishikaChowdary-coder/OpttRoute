from datetime import date
from datetime import datetime, timezone
from decimal import Decimal
import asyncio
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from fastapi import HTTPException
from starlette.requests import Request

from app.database import Base
from app.main import app
from app.models import (
    Customer, DailyOrderSnapshot, DeliveryEvent, DeliveryPlanStop, DeliveryPlanVersion, DeliveryRun, ExceptionRecord,
    DeliveryProofRecord, DeliveryTask, Order, OrderFinalizationBatch, PacketManifest,
    CustomerRouteAssignment, DistributionFacility, OrderItem, PermanentRoute, PlanRiderAssignment, Product, Rider,
    RoutePolygonVersion, Subscription, SubscriptionRevision, SubscriptionRevisionItem,
    DailyPlanHead, DeliveryRecoveryProposal,
    User, UserRole,
)
from app.operational_api import (assign_customer_route, confirm_manifest_pickup,
    confirm_delivery, create_packet_manifest, customer_tracking, finalize_daily_orders, get_rider_task, optimize_delivery_plan,
    report_delivery_failure, upload_delivery_proof)
from app.operational_schemas import (DeliveryConfirmation, DeliveryFailure, DeliveredItemInput, FinalizationRequest, ManifestPickup, OptimizeRequest, RecoveryDecisionInput,
    RiderAbsenceRequest, RouteAssignmentRequest)
from app.recovery_api import decide_recovery, propose_rider_absence_recovery


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    Base.metadata.drop_all(engine)
    engine.dispose()


def test_operational_api_contracts_are_registered():
    paths = app.openapi()["paths"]
    expected = [
        "/api/v1/facilities", "/api/v1/permanent-routes", "/api/v1/customers",
        "/api/v1/subscriptions", "/api/v1/orders/finalize", "/api/v1/plans/optimize",
        "/api/v1/rider/assignments", "/api/v1/rider/runs/{run_id}/gps",
        "/api/v1/rider/tasks/{task_id}/confirm", "/api/v1/customer/orders/{order_id}/tracking",
        "/api/v1/rider/tasks/{task_id}/fail", "/api/v1/recovery-proposals",
        "/api/v1/route-assignments/assign-by-polygon", "/api/v1/dispatcher/positions",
        "/api/v1/plans/{plan_id}/runs/{run_id}/manifest", "/api/v1/packet-manifests/{manifest_id}/pickup",
    ]
    for path in expected:
        assert path in paths


def test_daily_finalization_is_idempotent_and_preserves_decimal_order_quantity(db):
    actor = User(email="dispatcher@demo.invalid", full_name="Demo Dispatcher", password_hash="unused", role=UserRole.DISPATCHER.value)
    customer = Customer(name="[DEMO ONLY] Customer", address="[DEMO ONLY] address", is_demo_data=True)
    product = Product(sku="DEMO-MILK", name="Demo milk", quantity_unit="litre")
    db.add_all([actor, customer, product])
    db.flush()
    subscription = Subscription(customer_id=customer.id)
    db.add(subscription)
    db.flush()
    revision = SubscriptionRevision(subscription_id=subscription.id, version_no=1, status="active",
        effective_from=date(2026, 12, 18), changed_by_user_id=actor.id)
    db.add(revision)
    db.flush()
    db.add(SubscriptionRevisionItem(revision_id=revision.id, product_id=product.id, line_no=1,
        quantity=Decimal("0.750"), quantity_unit="litre", packet_count=1))
    db.commit()

    request = FinalizationRequest(service_date=date(2026, 12, 19), source_system="test", idempotency_key="finalize-demo-19")
    result = finalize_daily_orders(request, db, actor)
    replay = finalize_daily_orders(request, db, actor)

    assert result.status == "finalized"
    assert result.snapshot_count == 1
    assert replay.id == result.id
    assert replay.idempotent_replay is True
    with pytest.raises(HTTPException) as reused_key:
        finalize_daily_orders(FinalizationRequest(service_date=date(2026, 12, 20),
            source_system="test", idempotency_key="finalize-demo-19"), db, actor)
    assert reused_key.value.status_code == 409
    item = db.scalar(select(OrderItem))
    assert item.quantity_amount == Decimal("0.750")


    assert db.scalar(select(OrderFinalizationBatch).where(OrderFinalizationBatch.id == result.id)).status == "finalized"
    assert db.scalar(select(DeliveryTask).where(DeliveryTask.order_id == item.order_id)) is not None
    assert db.scalar(select(DailyOrderSnapshot).where(DailyOrderSnapshot.order_id == item.order_id)) is not None
    assert db.scalar(select(Order).where(Order.id == item.order_id)).is_demo_data is True

    correction_revision = SubscriptionRevision(subscription_id=subscription.id, version_no=2, status="active",
        effective_from=date(2026, 12, 19), changed_by_user_id=actor.id)
    db.add(correction_revision)
    db.flush()
    db.add(SubscriptionRevisionItem(revision_id=correction_revision.id, product_id=product.id,
        line_no=1, quantity=Decimal("1.250"), quantity_unit="litre", packet_count=2))
    db.commit()
    correction = finalize_daily_orders(FinalizationRequest(service_date=date(2026, 12, 19),
        source_system="test", idempotency_key="finalize-correction-19", correction_of_batch_id=result.id), db, actor)
    assert correction.revision_no == 2
    assert db.scalar(select(DailyOrderSnapshot).where(DailyOrderSnapshot.order_id == item.order_id,
        DailyOrderSnapshot.revision_no == 1)) is not None
    corrected_snapshot = db.scalar(select(DailyOrderSnapshot).where(DailyOrderSnapshot.order_id == item.order_id,
        DailyOrderSnapshot.revision_no == 2))
    corrected_item = db.scalar(select(OrderItem).where(OrderItem.daily_order_snapshot_id == corrected_snapshot.id))
    assert corrected_item.quantity_amount == Decimal("1.250")
    assert item.quantity_amount == Decimal("0.750")




def test_route_optimization_replays_idempotently_and_rejects_key_reuse(db):
    plant = DistributionFacility(facility_code="OPT-P", name="Plant", facility_type="plant")
    db.add(plant)
    db.flush()
    centre = DistributionFacility(facility_code="OPT-DC", name="Centre", facility_type="distribution_centre", parent=plant)
    actor = User(email="optimizer@example.invalid", full_name="Dispatcher", password_hash="x", role="dispatcher")
    db.add_all([centre, actor])
    db.flush()
    batch = OrderFinalizationBatch(service_date=date(2026, 12, 19), revision_no=1,
        source_system="test", idempotency_key="opt-batch", status="finalized")
    db.add(batch)
    db.flush()
    plan = DeliveryPlanVersion(distribution_centre_id=centre.id, service_date=date(2026, 12, 19),
        finalization_batch_id=batch.id, version_no=1, status="proposed",
        optimization_source_system="dispatcher-web", optimization_idempotency_key="same-opt-key",
        optimization_request_hash="", evaluation_snapshot_json='{"routes": [{"route_id": "saved"}]}')
    from hashlib import sha256
    import json
    identity = json.dumps({"distribution_centre_id": centre.id, "service_date": "2026-12-19",
        "packet_capacity": None, "delivery_window_start": None, "delivery_window_end": None},
        sort_keys=True, separators=(",", ":"))
    plan.optimization_request_hash = sha256(identity.encode()).hexdigest()
    db.add(plan)
    db.commit()

    request = OptimizeRequest(distribution_centre_id=centre.id, service_date=date(2026, 12, 19),
        source_system="dispatcher-web", idempotency_key="same-opt-key")
    replay = optimize_delivery_plan(request, db, actor)
    assert replay["plan_version_id"] == plan.id and replay["idempotent_replay"] is True
    assert replay["routes"] == [{"route_id": "saved"}]

    mismatched = OptimizeRequest(distribution_centre_id=centre.id, service_date=date(2026, 12, 19),
        source_system="dispatcher-web", idempotency_key="same-opt-key", packet_capacity=7)
    with pytest.raises(HTTPException) as error:
        optimize_delivery_plan(mismatched, db, actor)
    assert error.value.status_code == 409
def test_polygon_assignment_keeps_versioned_route_history(db):
    plant = DistributionFacility(facility_code="P", name="Plant", facility_type="plant")
    db.add(plant)
    db.flush()
    centre = DistributionFacility(facility_code="DC", name="Centre", facility_type="distribution_centre", parent=plant)
    db.add(centre)
    db.flush()
    store = DistributionFacility(facility_code="DS", name="Store", facility_type="dark_store", parent=centre)
    db.add(store)
    db.flush()
    route = PermanentRoute(route_code="R", dark_store_id=store.id)
    customer = Customer(name="Customer", address="Address", latitude=10, longitude=10)
    actor = User(email="dispatcher@example.invalid", full_name="Dispatcher", password_hash="x", role="dispatcher")
    db.add_all([route, customer, actor])
    db.flush()
    polygon = RoutePolygonVersion(route_id=route.id, version_no=1,
        polygon_geojson='{"type":"Polygon","coordinates":[[[9,9],[11,9],[11,11],[9,11],[9,9]]]}', is_active=True)
    db.add(polygon)
    db.commit()
    result = assign_customer_route(customer.id, RouteAssignmentRequest(route_id=route.id,
        polygon_version_id=polygon.id, valid_from=date(2026, 12, 19), assignment_source="manual"), db, actor)
    assert result["route_id"] == route.id
    assert db.scalar(select(CustomerRouteAssignment).where(CustomerRouteAssignment.customer_id == customer.id)).polygon_version_id == polygon.id


def test_customer_tracking_cannot_read_another_customers_order(db):
    actor = User(email="customer@example.invalid", full_name="Customer", password_hash="x", role="customer")
    db.add(actor)
    db.flush()
    owner = Customer(user_id=actor.id, name="Owner", address="Address")
    other = Customer(name="Other", address="Other address")
    db.add_all([owner, other])
    db.flush()
    order = Order(customer_id=other.id, delivery_date="2026-12-19", address_snapshot="Other address")
    own_order = Order(customer_id=owner.id, delivery_date="2026-12-19", address_snapshot="Address")
    db.add_all([order, own_order])
    db.flush()
    db.add_all([DeliveryTask(order_id=order.id), DeliveryTask(order_id=own_order.id)])
    db.commit()
    with pytest.raises(HTTPException) as error:
        customer_tracking(order.id, db, actor)
    assert error.value.status_code == 404
    own_task = db.scalar(select(DeliveryTask).where(DeliveryTask.order_id == own_order.id))
    tracking = customer_tracking(own_order.id, db, actor)
    assert tracking.latitude is None and tracking.longitude is None
    assert tracking.eta is None
    assert tracking.delivery_task_id == own_task.id


def test_delivery_idempotency_key_cannot_replay_another_tasks_event(db):
    rider_user = User(email="rider-key@example.invalid", full_name="Rider", password_hash="x", role="rider")
    customer = Customer(name="Customer", address="Address")
    db.add_all([rider_user, customer]); db.flush()
    rider = Rider(user_id=rider_user.id)
    first_order = Order(customer_id=customer.id, delivery_date="2026-12-19", address_snapshot="Address")
    second_order = Order(customer_id=customer.id, delivery_date="2026-12-20", address_snapshot="Address")
    db.add_all([rider, first_order, second_order]); db.flush()
    first_task = DeliveryTask(order_id=first_order.id)
    second_task = DeliveryTask(order_id=second_order.id)
    db.add_all([first_task, second_task]); db.flush()
    db.add(DeliveryEvent(order_id=first_order.id, delivery_task_id=first_task.id,
        actor_user_id=rider_user.id, event_type="delivered", source_system="rider-app",
        idempotency_key="reused-key", occurred_at=datetime.now(timezone.utc)))
    db.commit()
    payload = DeliveryConfirmation(idempotency_key="reused-key", occurred_at=datetime.now(timezone.utc),
        delivered_items=[DeliveredItemInput(order_item_id="irrelevant", delivered_quantity=1, delivered_packet_count=1)])
    with pytest.raises(HTTPException) as error:
        asyncio.run(confirm_delivery(second_task.id, payload, db, rider_user))
    assert error.value.status_code == 409


def test_rider_failed_delivery_creates_idempotent_exception_and_history(db):
    plant = DistributionFacility(facility_code="FAIL-P", name="Plant", facility_type="plant")
    db.add(plant)
    db.flush()
    centre = DistributionFacility(facility_code="FAIL-DC", name="Centre", facility_type="distribution_centre", parent=plant)
    db.add(centre)
    db.flush()
    store = DistributionFacility(facility_code="FAIL-DS", name="Store", facility_type="dark_store", parent=centre)
    customer = Customer(name="Customer", address="Address")
    rider_user = User(email="failed-rider@example.invalid", full_name="Rider", password_hash="x", role="rider")
    db.add_all([store, customer, rider_user])
    db.flush()
    route = PermanentRoute(route_code="FAIL-R", dark_store_id=store.id)
    db.add(route)
    db.flush()
    batch = OrderFinalizationBatch(service_date=date(2026, 12, 19), revision_no=1,
        source_system="test", idempotency_key="failed-batch", status="finalized")
    db.add(batch)
    db.flush()
    order = Order(customer_id=customer.id, delivery_date="2026-12-19", address_snapshot="Address")
    db.add(order)
    db.flush()
    task = DeliveryTask(order_id=order.id)
    run = DeliveryRun(route_id=route.id, distribution_centre_id=centre.id, service_date=date(2026, 12, 19))
    rider = Rider(user_id=rider_user.id, availability="available")
    db.add_all([task, run, rider])
    db.flush()
    plan = DeliveryPlanVersion(distribution_centre_id=centre.id, service_date=date(2026, 12, 19),
        finalization_batch_id=batch.id, version_no=1, status="approved")
    db.add(plan)
    db.flush()
    stop = DeliveryPlanStop(plan_version_id=plan.id, delivery_task_id=task.id,
        delivery_run_id=run.id, sequence_no=1)
    db.add(stop)
    db.flush()
    db.add(PlanRiderAssignment(plan_version_id=plan.id, delivery_run_id=run.id, rider_id=rider.id,
        source_system="test", idempotency_key="failed-rider-assignment"))
    db.commit()

    payload = DeliveryFailure(idempotency_key="failed-delivery-1", occurred_at=datetime.now(timezone.utc),
        reason="customer_unavailable", note="No one answered the bell")
    result = asyncio.run(report_delivery_failure(task.id, payload, db, rider_user))
    replay = asyncio.run(report_delivery_failure(task.id, payload, db, rider_user))
    assert result["idempotent_replay"] is False and replay["idempotent_replay"] is True
    assert db.get(DeliveryTask, task.id).state == "exception"
    assert db.scalar(select(func.count()).select_from(DeliveryEvent).where(
        DeliveryEvent.delivery_task_id == task.id, DeliveryEvent.event_type == "delivery_failed")) == 1
    assert db.scalar(select(func.count()).select_from(ExceptionRecord).where(
        ExceptionRecord.delivery_task_id == task.id, ExceptionRecord.status == "open")) == 1


def test_packet_manifest_uses_finalized_quantities_and_pickup_is_idempotent(db):
    plant = DistributionFacility(facility_code="P", name="Plant", facility_type="plant")
    db.add(plant)
    db.flush()
    centre = DistributionFacility(facility_code="DC", name="Centre", facility_type="distribution_centre", parent=plant)
    db.add(centre)
    db.flush()
    store = DistributionFacility(facility_code="DS", name="Store", facility_type="dark_store", parent=centre)
    product = Product(sku="MILK", name="Milk", quantity_unit="litre")
    customer = Customer(name="Customer", address="Address")
    actor = User(email="hub@example.invalid", full_name="Hub", password_hash="x", role="hub_inspector")
    rider_user = User(email="rider@example.invalid", full_name="Rider", password_hash="x", role="rider")
    db.add_all([store, product, customer, actor, rider_user])
    db.flush()
    route = PermanentRoute(route_code="R", dark_store_id=store.id)
    db.add(route)
    db.flush()
    batch = OrderFinalizationBatch(service_date=date(2026, 12, 19), revision_no=1,
        source_system="test", idempotency_key="batch-manifest", status="finalized")
    db.add(batch)
    db.flush()
    order = Order(customer_id=customer.id, delivery_date="2026-12-19", address_snapshot="Address")
    db.add(order)
    db.flush()
    snapshot = DailyOrderSnapshot(order_id=order.id, finalization_batch_id=batch.id, revision_no=1,
        customer_snapshot_json="{}", route_snapshot_json="{}", distribution_requirements_json="{}")
    db.add(snapshot)
    db.flush()
    item = OrderItem(order_id=order.id, product_id=product.id, quantity=2, quantity_amount=Decimal("2.500"),
        daily_order_snapshot_id=snapshot.id, line_number=1, packet_count=3, quantity_unit_snapshot="litre")
    task = DeliveryTask(order_id=order.id)
    db.add_all([item, task])
    db.flush()
    run = DeliveryRun(route_id=route.id, distribution_centre_id=centre.id, service_date=date(2026, 12, 19))
    plan = DeliveryPlanVersion(distribution_centre_id=centre.id, service_date=date(2026, 12, 19),
        finalization_batch_id=batch.id, version_no=1, status="approved")
    db.add_all([run, plan])
    db.flush()
    stop = DeliveryPlanStop(plan_version_id=plan.id, delivery_task_id=task.id,
        delivery_run_id=run.id, sequence_no=1)
    rider = Rider(user_id=rider_user.id, availability="available", capacity_config='{"packet_capacity":10}')
    db.add_all([stop, rider])
    db.flush()
    db.add(PlanRiderAssignment(plan_version_id=plan.id, delivery_run_id=run.id, rider_id=rider.id,
        source_system="test", idempotency_key="assignment-manifest"))
    db.commit()

    manifest_result = create_packet_manifest(plan.id, run.id, db, actor)
    replay_result = create_packet_manifest(plan.id, run.id, db, actor)
    assert manifest_result["lines"][0]["planned_quantity"] == Decimal("2.500")
    assert manifest_result["lines"][0]["planned_packet_count"] == 3
    assert replay_result["id"] == manifest_result["id"]
    manifest = db.get(PacketManifest, manifest_result["id"])
    rider_task = get_rider_task(task.id, db, rider_user)
    assert rider_task["items"][0]["order_item_id"] == item.id
    assert rider_task["items"][0]["quantity"] == Decimal("2.500")
    pickup = confirm_manifest_pickup(manifest.id, ManifestPickup(picked_packet_counts={product.id: 2}), db, actor)
    pickup_replay = confirm_manifest_pickup(manifest.id, ManifestPickup(picked_packet_counts={product.id: 2}), db, actor)
    assert pickup["idempotent_replay"] is False
    assert pickup_replay["idempotent_replay"] is True


def test_absence_recovery_proposes_backup_then_dispatcher_approval_preserves_task(db):
    plant = DistributionFacility(facility_code="P", name="Plant", facility_type="plant")
    db.add(plant)
    db.flush()
    centre = DistributionFacility(facility_code="DC", name="Centre", facility_type="distribution_centre", parent=plant)
    db.add(centre)
    db.flush()
    store = DistributionFacility(facility_code="DS", name="Store", facility_type="dark_store", parent=centre)
    product = Product(sku="MILK", name="Milk", quantity_unit="packet")
    customer = Customer(name="Customer", address="Address", latitude=17.4, longitude=78.4)
    dispatcher = User(email="dispatcher-recovery@example.invalid", full_name="Dispatcher", password_hash="x", role="dispatcher")
    absent_user = User(email="absent@example.invalid", full_name="Absent Rider", password_hash="x", role="rider")
    backup_user = User(email="backup@example.invalid", full_name="Backup Rider", password_hash="x", role="rider")
    db.add_all([store, product, customer, dispatcher, absent_user, backup_user])
    db.flush()
    route = PermanentRoute(route_code="R", dark_store_id=store.id)
    db.add(route)
    db.flush()
    batch = OrderFinalizationBatch(service_date=date(2026, 12, 19), revision_no=1,
        source_system="test", idempotency_key="batch-recovery", status="finalized")
    db.add(batch)
    db.flush()
    order = Order(customer_id=customer.id, delivery_date="2026-12-19", address_snapshot="Address")
    db.add(order)
    db.flush()
    snapshot = DailyOrderSnapshot(order_id=order.id, finalization_batch_id=batch.id, revision_no=1,
        customer_snapshot_json='{"name":"Customer","address":"Address","latitude":17.4,"longitude":78.4}',
        route_snapshot_json="{}", distribution_requirements_json="{}")
    db.add(snapshot)
    db.flush()
    item = OrderItem(order_id=order.id, product_id=product.id, quantity=2, quantity_amount=Decimal("2"),
        daily_order_snapshot_id=snapshot.id, line_number=1, packet_count=2, quantity_unit_snapshot="packet")
    task = DeliveryTask(order_id=order.id)
    db.add_all([item, task])
    db.flush()
    completed_customer = Customer(name="Completed Customer", address="Completed address", latitude=17.41, longitude=78.41)
    db.add(completed_customer)
    db.flush()
    completed_order = Order(customer_id=completed_customer.id, delivery_date="2026-12-19",
        address_snapshot="Completed address", status="delivered")
    db.add(completed_order)
    db.flush()
    completed_snapshot = DailyOrderSnapshot(order_id=completed_order.id,
        finalization_batch_id=batch.id, revision_no=1,
        customer_snapshot_json='{"name":"Completed Customer","address":"Completed address","latitude":17.41,"longitude":78.41}',
        route_snapshot_json="{}", distribution_requirements_json="{}")
    db.add(completed_snapshot)
    db.flush()
    completed_item = OrderItem(order_id=completed_order.id, product_id=product.id, quantity=1,
        quantity_amount=Decimal("1"), daily_order_snapshot_id=completed_snapshot.id,
        line_number=1, packet_count=1, quantity_unit_snapshot="packet")
    completed_task = DeliveryTask(order_id=completed_order.id, state="completed")
    db.add_all([completed_item, completed_task])
    db.flush()
    absent = Rider(user_id=absent_user.id, availability="unavailable", capacity_config='{"packet_capacity":10}')
    backup = Rider(user_id=backup_user.id, availability="available", capacity_config='{"packet_capacity":10}')
    db.add_all([absent, backup])
    db.flush()
    run = DeliveryRun(route_id=route.id, distribution_centre_id=centre.id, service_date=date(2026, 12, 19))
    plan = DeliveryPlanVersion(distribution_centre_id=centre.id, service_date=date(2026, 12, 19),
        finalization_batch_id=batch.id, version_no=1, status="approved",
        evaluation_snapshot_json='{"routes":[{"delivery_run_id":"pending","travel_time_seconds":1200,"road_distance_meters":5000}]}')
    db.add_all([run, plan])
    db.flush()
    plan.evaluation_snapshot_json = f'{{"routes":[{{"delivery_run_id":"{run.id}","travel_time_seconds":1200,"road_distance_meters":5000}}]}}'
    stop = DeliveryPlanStop(plan_version_id=plan.id, delivery_task_id=task.id, delivery_run_id=run.id,
        sequence_no=1, plan_snapshot_json='{"latitude":17.4,"longitude":78.4,"packet_count":2}')
    db.add_all([stop, DailyPlanHead(distribution_centre_id=centre.id, service_date=date(2026, 12, 19), active_plan_version_id=plan.id)])
    db.flush()
    completed_stop = DeliveryPlanStop(plan_version_id=plan.id, delivery_task_id=completed_task.id,
        delivery_run_id=run.id, sequence_no=2,
        plan_snapshot_json='{"latitude":17.41,"longitude":78.41,"packet_count":1}')
    db.add(completed_stop)
    db.flush()
    completed_event = DeliveryEvent(order_id=completed_order.id, delivery_task_id=completed_task.id,
        delivery_plan_version_id=plan.id, delivery_plan_stop_id=completed_stop.id,
        actor_user_id=absent_user.id, event_type="delivered", source_system="rider-app",
        idempotency_key="completed-before-recovery", details="{}", occurred_at=datetime.now(timezone.utc))
    db.add(completed_event)
    db.add(PlanRiderAssignment(plan_version_id=plan.id, delivery_run_id=run.id, rider_id=absent.id,
        source_system="test", idempotency_key="absent-assignment"))
    db.commit()

    request = RiderAbsenceRequest(idempotency_key="absence-event-1", absence_reason="Reported unavailable")
    proposal_response = asyncio.run(propose_rider_absence_recovery(run.id, request, db, dispatcher))
    assert proposal_response["status"] == "pending_review"
    assert proposal_response["alternatives"][0]["strategy"] == "backup_rider"
    replay = asyncio.run(propose_rider_absence_recovery(run.id, request, db, dispatcher))
    assert replay["id"] == proposal_response["id"] and replay["idempotent_replay"] is True

    decision = asyncio.run(decide_recovery(proposal_response["id"], RecoveryDecisionInput(
        decision="approved", alternative_id=proposal_response["alternatives"][0]["id"],
        idempotency_key="recovery-approval-1"), db, dispatcher))
    assert decision["decision"] == "committed"
    assert db.get(DeliveryTask, task.id).state == "pending"
    assert db.get(DeliveryPlanVersion, plan.id).status == "superseded"
    assert db.get(DailyPlanHead, {"distribution_centre_id": centre.id, "service_date": date(2026, 12, 19)}).active_plan_version_id == decision["resulting_plan_version_id"]
    replacement = db.scalar(select(PlanRiderAssignment).where(
        PlanRiderAssignment.plan_version_id == decision["resulting_plan_version_id"],
        PlanRiderAssignment.delivery_run_id == run.id))
    assert replacement.rider_id == backup.id
    assert db.scalar(select(DeliveryTask).where(DeliveryTask.order_id == order.id)).id == task.id
    assert db.get(DeliveryTask, completed_task.id).state == "completed"
    assert db.get(DeliveryEvent, completed_event.id) is not None
    replacement_stops = db.scalars(select(DeliveryPlanStop).where(
        DeliveryPlanStop.plan_version_id == decision["resulting_plan_version_id"])).all()
    assert [row.delivery_task_id for row in replacement_stops] == [task.id]
    retry = asyncio.run(decide_recovery(proposal_response["id"], RecoveryDecisionInput(
        decision="approved", alternative_id=proposal_response["alternatives"][0]["id"],
        idempotency_key="recovery-approval-1"), db, dispatcher))
    assert retry["idempotent_replay"] is True


def test_proof_upload_stores_actual_image_and_is_idempotent(db, tmp_path, monkeypatch):
    import app.operational_api as api_module
    monkeypatch.setattr(api_module, "get_settings", lambda: SimpleNamespace(
        proof_storage_dir=str(tmp_path), proof_upload_max_bytes=1024))
    rider_user = User(email="proof-rider@example.invalid", full_name="Rider", password_hash="x", role="rider")
    plant = DistributionFacility(facility_code="P", name="Plant", facility_type="plant")
    db.add_all([rider_user, plant])
    db.flush()
    centre = DistributionFacility(facility_code="DC", name="Centre", facility_type="distribution_centre", parent=plant)
    db.add(centre)
    db.flush()
    store = DistributionFacility(facility_code="DS", name="Store", facility_type="dark_store", parent=centre)
    customer = Customer(name="Customer", address="Address")
    db.add_all([store, customer])
    db.flush()
    route = PermanentRoute(route_code="R", dark_store_id=store.id)
    db.add(route)
    db.flush()
    batch = OrderFinalizationBatch(service_date=date(2026, 12, 19), revision_no=1,
        source_system="test", idempotency_key="proof-batch", status="finalized")
    db.add(batch)
    db.flush()
    order = Order(customer_id=customer.id, delivery_date="2026-12-19", address_snapshot="Address")
    db.add(order)
    db.flush()
    task = DeliveryTask(order_id=order.id, state="completed")
    db.add(task)
    db.flush()
    rider = Rider(user_id=rider_user.id, availability="available", capacity_config='{}')
    run = DeliveryRun(route_id=route.id, distribution_centre_id=centre.id, service_date=date(2026, 12, 19))
    plan = DeliveryPlanVersion(distribution_centre_id=centre.id, service_date=date(2026, 12, 19),
        finalization_batch_id=batch.id, version_no=1, status="superseded")
    db.add_all([rider, run, plan])
    db.flush()
    stop = DeliveryPlanStop(plan_version_id=plan.id, delivery_task_id=task.id,
        delivery_run_id=run.id, sequence_no=1)
    db.add(stop)
    db.flush()
    db.add(PlanRiderAssignment(plan_version_id=plan.id, delivery_run_id=run.id,
        rider_id=rider.id, source_system="test", idempotency_key="proof-assignment"))
    event = DeliveryEvent(order_id=order.id, delivery_task_id=task.id,
        delivery_plan_version_id=plan.id, delivery_plan_stop_id=stop.id,
        actor_user_id=rider_user.id, event_type="delivered", source_system="rider-app",
        idempotency_key="delivered-proof-task", details="{}", occurred_at=datetime.now(timezone.utc))
    db.add(event)
    db.commit()

    image = b"\x89PNG\r\n\x1a\n" + b"actual-image-content"
    async def receive():
        return {"type": "http.request", "body": image, "more_body": False}
    def request():
        return Request({"type": "http", "method": "PUT", "path": "/upload",
            "headers": [(b"content-type", b"image/png")]}, receive)

    uploaded = asyncio.run(upload_delivery_proof(task.id, request(), "proof-upload-1", "photo", None, db, rider_user))
    replay = asyncio.run(upload_delivery_proof(task.id, request(), "proof-upload-1", "photo", None, db, rider_user))
    assert uploaded["content_hash"] == replay["content_hash"]
    assert replay["idempotent_replay"] is True
    proof = db.get(DeliveryProofRecord, uploaded["id"])
    filename = proof.storage_reference.removeprefix("local-proof://")
    assert (tmp_path / filename).read_bytes() == image
    assert db.scalar(select(DeliveryProofRecord.id).where(DeliveryProofRecord.delivery_task_id == task.id)) == proof.id
