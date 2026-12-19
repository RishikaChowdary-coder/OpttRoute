from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.dependencies import get_current_user, require_roles
from app.models import (
    AuditEvent, Customer, CustomerRouteAssignment, DailyOrderSnapshot, DailyPlanHead,
    DeliveryEvent, DeliveryEventItem, DeliveryPlanActivationEvent, DeliveryPlanStop, DeliveryPlanVersion,
    DeliveryProofRecord, DeliveryRun, DeliveryTask, DistributionFacility,
    ExceptionRecord, GPSPosition, OperationalSetting, OperationalSettingRevision,
    Order, OrderFinalizationBatch, OrderItem, PacketManifest, PacketManifestLine,
    PermanentRoute, PlanRiderAssignment, Product, ProofOfDelivery, RoutePolygonVersion, Rider, Subscription,
    SubscriptionRevision, SubscriptionRevisionItem, User, UserRole,
)
from app.operational_schemas import (
    CustomerCreate, CustomerOut, DeliveryConfirmation, DeliveryFailure, FacilityCreate, FacilityOut,
    FinalizationOut, FinalizationRequest, GPSInput, ManifestPickup, OptimizeRequest, OperationalSettingInput,
    OrderCreate, PlanApproval, PolygonCreate, ProductCreate, ProductOut, ProofInput,
    RiderAvailabilityUpdate, RiderCreate, RouteAssignmentRequest, RouteCreate, RouteOut, SnapshotOut,
    SubscriptionCreate, SubscriptionOut, TrackingOut,
)
from app.routing import OSRMRoadDistanceProvider, RoutingProviderUnavailable, optimize_single_vehicle
from app.realtime import manager

router = APIRouter(prefix="/api/v1", tags=["operations"])
DISPATCH_ROLES = (UserRole.DISPATCHER, UserRole.HUB_INSPECTOR)


def _db_error(exc: IntegrityError):
    raise HTTPException(status_code=409, detail="The requested change conflicts with existing operational data") from exc


def _ensure_facility_hierarchy(db: Session, data: FacilityCreate):
    if data.facility_type == "plant":
        if data.parent_facility_id:
            raise HTTPException(status_code=422, detail="A plant cannot have a parent facility")
        return
    parent = db.get(DistributionFacility, data.parent_facility_id) if data.parent_facility_id else None
    required_parent = "plant" if data.facility_type == "distribution_centre" else "distribution_centre"
    if parent is None or parent.facility_type != required_parent:
        raise HTTPException(status_code=422, detail=f"{data.facility_type} requires a {required_parent} parent")


@router.get("/facilities", response_model=list[FacilityOut])
def list_facilities(facility_type: str | None = None, db: Session = Depends(get_db),
                    _actor: User = Depends(require_roles(*DISPATCH_ROLES))):
    query = select(DistributionFacility).order_by(DistributionFacility.facility_type, DistributionFacility.name)
    if facility_type:
        query = query.where(DistributionFacility.facility_type == facility_type)
    return list(db.scalars(query))


@router.post("/facilities", response_model=FacilityOut, status_code=201)
def create_facility(payload: FacilityCreate, db: Session = Depends(get_db),
                    actor: User = Depends(require_roles(*DISPATCH_ROLES))):
    _ensure_facility_hierarchy(db, payload)
    row = DistributionFacility(**payload.model_dump())
    db.add(row)
    try:
        db.flush()
        db.add(AuditEvent(actor_user_id=actor.id, action="facility.created", entity_type="distribution_facility", entity_id=row.id))
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        _db_error(exc)
    db.refresh(row)
    return row


@router.get("/permanent-routes", response_model=list[RouteOut])
def list_permanent_routes(dark_store_id: str | None = None, db: Session = Depends(get_db),
                          _actor: User = Depends(require_roles(*DISPATCH_ROLES))):
    query = select(PermanentRoute).order_by(PermanentRoute.route_code)
    if dark_store_id:
        query = query.where(PermanentRoute.dark_store_id == dark_store_id)
    routes = db.scalars(query).all()
    result = []
    for route in routes:
        polygon = db.scalar(select(RoutePolygonVersion).where(RoutePolygonVersion.route_id == route.id,
            RoutePolygonVersion.is_active.is_(True)))
        result.append({"id": route.id, "route_code": route.route_code,
            "dark_store_id": route.dark_store_id, "is_active": route.is_active,
            "active_polygon": json.loads(polygon.polygon_geojson) if polygon else None,
            "active_polygon_version_id": polygon.id if polygon else None})
    return result


@router.post("/permanent-routes", response_model=RouteOut, status_code=201)
def create_permanent_route(payload: RouteCreate, db: Session = Depends(get_db),
                           actor: User = Depends(require_roles(*DISPATCH_ROLES))):
    store = db.get(DistributionFacility, payload.dark_store_id)
    if store is None or store.facility_type != "dark_store":
        raise HTTPException(status_code=422, detail="Permanent routes must belong to a dark store")
    row = PermanentRoute(**payload.model_dump())
    db.add(row)
    try:
        db.flush()
        db.add(AuditEvent(actor_user_id=actor.id, action="permanent_route.created", entity_type="permanent_route", entity_id=row.id))
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        _db_error(exc)
    db.refresh(row)
    return row


@router.post("/permanent-routes/{route_id}/polygons", status_code=201)
def create_route_polygon(route_id: str, payload: PolygonCreate, db: Session = Depends(get_db),
                         actor: User = Depends(require_roles(*DISPATCH_ROLES))):
    route = db.get(PermanentRoute, route_id)
    if route is None:
        raise HTTPException(status_code=404, detail="Permanent route not found")
    previous = db.scalar(select(func.max(RoutePolygonVersion.version_no)).where(RoutePolygonVersion.route_id == route_id)) or 0
    versions = db.scalars(select(RoutePolygonVersion).where(RoutePolygonVersion.route_id == route_id, RoutePolygonVersion.is_active.is_(True)))
    for version in versions:
        version.is_active = False
    row = RoutePolygonVersion(route_id=route_id, version_no=previous + 1,
        polygon_geojson=json.dumps(payload.polygon_geojson, separators=(",", ":")), is_active=True,
        change_reason=payload.change_reason, created_by_user_id=actor.id, approved_by_user_id=actor.id)
    db.add(row)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        _db_error(exc)
    db.refresh(row)
    return {"id": row.id, "route_id": route_id, "version_no": row.version_no,
            "polygon_geojson": payload.polygon_geojson, "is_active": row.is_active}


def _point_in_ring(longitude: float, latitude: float, ring: list[list[float]]) -> bool:
    inside = False
    if len(ring) < 4:
        return False
    previous = ring[-1]
    for current in ring:
        x1, y1 = previous[0], previous[1]
        x2, y2 = current[0], current[1]
        if ((y1 > latitude) != (y2 > latitude)) and longitude < (x2 - x1) * (latitude - y1) / ((y2 - y1) or 1e-15) + x1:
            inside = not inside
        previous = current
    return inside


def _polygon_contains(geojson: dict[str, Any], longitude: float, latitude: float) -> bool:
    rings = geojson.get("coordinates", [])
    return bool(rings) and _point_in_ring(longitude, latitude, rings[0]) and not any(
        _point_in_ring(longitude, latitude, hole) for hole in rings[1:])


def _assign_customer_to_polygon(db: Session, customer: Customer, route: PermanentRoute,
                                polygon: RoutePolygonVersion, valid_from: date, actor: User,
                                source: str):
    if customer.latitude is None or customer.longitude is None:
        raise HTTPException(status_code=422, detail="Customer has no verified coordinates")
    geojson = json.loads(polygon.polygon_geojson)
    if not _polygon_contains(geojson, customer.longitude, customer.latitude):
        raise HTTPException(status_code=422, detail="Customer coordinates are outside the selected route polygon")
    current = db.scalar(select(CustomerRouteAssignment).where(CustomerRouteAssignment.customer_id == customer.id,
        CustomerRouteAssignment.valid_to.is_(None)))
    if current:
        if current.valid_from >= valid_from:
            raise HTTPException(status_code=409, detail="Route assignment history must be changed in date order")
        from datetime import timedelta
        current.valid_to = valid_from - timedelta(days=1)
    assignment = CustomerRouteAssignment(customer_id=customer.id, route_id=route.id,
        polygon_version_id=polygon.id, assignment_source=source, valid_from=valid_from,
        assigned_by_user_id=actor.id)
    db.add(assignment)
    return assignment


@router.post("/customers/{customer_id}/route-assignment", status_code=201)
def assign_customer_route(customer_id: str, payload: RouteAssignmentRequest, db: Session = Depends(get_db),
                          actor: User = Depends(require_roles(*DISPATCH_ROLES))):
    customer = db.get(Customer, customer_id)
    route = db.get(PermanentRoute, payload.route_id)
    if customer is None or route is None:
        raise HTTPException(status_code=404, detail="Customer or permanent route not found")
    polygon = db.get(RoutePolygonVersion, payload.polygon_version_id) if payload.polygon_version_id else db.scalar(
        select(RoutePolygonVersion).where(RoutePolygonVersion.route_id == route.id,
            RoutePolygonVersion.is_active.is_(True)))
    if polygon is None or polygon.route_id != route.id:
        raise HTTPException(status_code=422, detail="Select a polygon version belonging to this route")
    assignment = _assign_customer_to_polygon(db, customer, route, polygon, payload.valid_from,
                                              actor, payload.assignment_source)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        _db_error(exc)
    return {"id": assignment.id, "customer_id": customer.id, "route_id": route.id,
            "polygon_version_id": polygon.id, "valid_from": assignment.valid_from,
            "assignment_source": assignment.assignment_source}


@router.post("/route-assignments/assign-by-polygon")
def assign_customers_by_polygon(valid_from: date = Query(...), db: Session = Depends(get_db),
                                actor: User = Depends(require_roles(*DISPATCH_ROLES))):
    polygons = db.scalars(select(RoutePolygonVersion).where(RoutePolygonVersion.is_active.is_(True))).all()
    assigned, unmatched, ambiguous = [], [], []
    customers = db.scalars(select(Customer).where(Customer.latitude.is_not(None), Customer.longitude.is_not(None))).all()
    for customer in customers:
        matching = [polygon for polygon in polygons if _polygon_contains(
            json.loads(polygon.polygon_geojson), customer.longitude, customer.latitude)]
        if len(matching) == 0:
            unmatched.append(customer.id)
            continue
        if len(matching) > 1:
            ambiguous.append(customer.id)
            continue
        polygon = matching[0]
        route = db.get(PermanentRoute, polygon.route_id)
        if route:
            try:
                assignment = _assign_customer_to_polygon(db, customer, route, polygon, valid_from, actor, "polygon")
                assigned.append(assignment)
            except HTTPException:
                unmatched.append(customer.id)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        _db_error(exc)
    return {"assigned_count": len(assigned), "unmatched_customer_ids": unmatched,
            "ambiguous_customer_ids": ambiguous,
            "assignments": [{"customer_id": row.customer_id, "route_id": row.route_id,
                "polygon_version_id": row.polygon_version_id} for row in assigned]}


@router.get("/customers", response_model=list[CustomerOut])
def list_customers(search: str | None = None, db: Session = Depends(get_db),
                   _actor: User = Depends(require_roles(*DISPATCH_ROLES))):
    query = select(Customer).order_by(Customer.name)
    if search:
        query = query.where(Customer.name.ilike(f"%{search}%"))
    return list(db.scalars(query.limit(500)))


@router.post("/customers", response_model=CustomerOut, status_code=201)
def create_customer(payload: CustomerCreate, db: Session = Depends(get_db),
                    actor: User = Depends(require_roles(*DISPATCH_ROLES))):
    if payload.user_id:
        user = db.get(User, payload.user_id)
        if user is None or user.role != UserRole.CUSTOMER.value:
            raise HTTPException(status_code=422, detail="Customer profile must link to an existing customer-role account")
    row = Customer(**payload.model_dump())
    db.add(row)
    try:
        db.flush()
        db.add(AuditEvent(actor_user_id=actor.id, action="customer.created", entity_type="customer", entity_id=row.id))
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        _db_error(exc)
    db.refresh(row)
    return row


@router.get("/riders")
def list_riders(db: Session = Depends(get_db), _actor: User = Depends(require_roles(*DISPATCH_ROLES))):
    rows = db.execute(select(Rider, User).join(User, User.id == Rider.user_id).order_by(User.full_name)).all()
    return [{"id": rider.id, "user_id": user.id, "name": user.full_name,
             "availability": rider.availability, "capacity": json.loads(rider.capacity_config)}
            for rider, user in rows]


@router.post("/riders", status_code=201)
def create_rider(payload: RiderCreate, db: Session = Depends(get_db),
                 _actor: User = Depends(require_roles(*DISPATCH_ROLES))):
    user = db.get(User, payload.user_id)
    if user is None or user.role != UserRole.RIDER.value:
        raise HTTPException(status_code=422, detail="Rider profile requires an existing rider-role account")
    row = Rider(user_id=user.id, availability=payload.availability,
                capacity_config=json.dumps(payload.capacity_config, separators=(",", ":")))
    db.add(row)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        _db_error(exc)
    return {"id": row.id, "user_id": user.id, "name": user.full_name,
            "availability": row.availability, "capacity": payload.capacity_config}


@router.patch("/riders/{rider_id}/availability")
def update_rider_availability(rider_id: str, payload: RiderAvailabilityUpdate, db: Session = Depends(get_db),
                              _actor: User = Depends(require_roles(*DISPATCH_ROLES))):
    rider = db.get(Rider, rider_id)
    if rider is None:
        raise HTTPException(status_code=404, detail="Rider not found")
    rider.availability = payload.availability
    if payload.capacity_config is not None:
        rider.capacity_config = json.dumps(payload.capacity_config, separators=(",", ":"))
    db.commit()
    return {"id": rider.id, "availability": rider.availability, "capacity": json.loads(rider.capacity_config)}


@router.get("/products", response_model=list[ProductOut])
def list_products(db: Session = Depends(get_db), _actor: User = Depends(require_roles(*DISPATCH_ROLES))):
    return list(db.scalars(select(Product).where(Product.is_active.is_(True)).order_by(Product.name)))


@router.post("/products", response_model=ProductOut, status_code=201)
def create_product(payload: ProductCreate, db: Session = Depends(get_db),
                   _actor: User = Depends(require_roles(*DISPATCH_ROLES))):
    row = Product(**payload.model_dump())
    db.add(row)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        _db_error(exc)
    db.refresh(row)
    return row


def _create_subscription_revision(db: Session, subscription: Subscription, payload: SubscriptionCreate,
                                  actor: User) -> SubscriptionRevision:
    if payload.effective_to and payload.effective_to < payload.effective_from:
        raise HTTPException(status_code=422, detail="effective_to precedes effective_from")
    for line in payload.items:
        if db.get(Product, line.product_id) is None:
            raise HTTPException(status_code=422, detail=f"Unknown product {line.product_id}")
    version = (db.scalar(select(func.max(SubscriptionRevision.version_no)).where(
        SubscriptionRevision.subscription_id == subscription.id)) or 0) + 1
    revision = SubscriptionRevision(subscription_id=subscription.id, version_no=version, status="active",
        effective_from=payload.effective_from, effective_to=payload.effective_to, changed_by_user_id=actor.id)
    db.add(revision)
    db.flush()
    for index, item in enumerate(payload.items, start=1):
        db.add(SubscriptionRevisionItem(revision_id=revision.id, product_id=item.product_id,
            line_no=index, quantity=item.quantity, quantity_unit=item.quantity_unit, packet_count=item.packet_count))
    return revision


@router.get("/subscriptions")
def list_subscriptions(customer_id: str | None = None, db: Session = Depends(get_db),
                       _actor: User = Depends(require_roles(*DISPATCH_ROLES))):
    query = select(Subscription).order_by(Subscription.created_at.desc())
    if customer_id:
        query = query.where(Subscription.customer_id == customer_id)
    return [{"id": row.id, "customer_id": row.customer_id, "status": row.status,
             "revision_count": len(row.revisions)} for row in db.scalars(query.limit(500))]


@router.post("/subscriptions", response_model=SubscriptionOut, status_code=201)
def create_subscription(payload: SubscriptionCreate, db: Session = Depends(get_db),
                        actor: User = Depends(require_roles(*DISPATCH_ROLES))):
    if db.get(Customer, payload.customer_id) is None:
        raise HTTPException(status_code=404, detail="Customer not found")
    subscription = Subscription(customer_id=payload.customer_id, status="active")
    db.add(subscription)
    db.flush()
    revision = _create_subscription_revision(db, subscription, payload, actor)
    db.commit()
    return SubscriptionOut(id=subscription.id, customer_id=subscription.customer_id,
                           status=subscription.status, revision_id=revision.id, version_no=revision.version_no)


@router.post("/subscriptions/{subscription_id}/revisions", response_model=SubscriptionOut, status_code=201)
def revise_subscription(subscription_id: str, payload: SubscriptionCreate, db: Session = Depends(get_db),
                        actor: User = Depends(require_roles(*DISPATCH_ROLES))):
    subscription = db.get(Subscription, subscription_id)
    if subscription is None:
        raise HTTPException(status_code=404, detail="Subscription not found")
    if payload.customer_id != subscription.customer_id:
        raise HTTPException(status_code=422, detail="Subscription customer cannot change")
    revision = _create_subscription_revision(db, subscription, payload, actor)
    db.commit()
    return SubscriptionOut(id=subscription.id, customer_id=subscription.customer_id,
                           status=subscription.status, revision_id=revision.id, version_no=revision.version_no)


@router.get("/orders")
def list_orders(service_date: date | None = None, db: Session = Depends(get_db),
                _actor: User = Depends(require_roles(*DISPATCH_ROLES))):
    query = select(Order).order_by(Order.delivery_date, Order.created_at)
    if service_date:
        query = query.where(Order.delivery_date == service_date.isoformat())
    result = []
    for order in db.scalars(query.limit(2000)):
        latest = db.scalar(select(DailyOrderSnapshot).where(DailyOrderSnapshot.order_id == order.id)
                           .order_by(DailyOrderSnapshot.revision_no.desc()).limit(1))
        lines_query = select(OrderItem).where(OrderItem.order_id == order.id)
        lines_query = lines_query.where(OrderItem.daily_order_snapshot_id == latest.id) if latest else lines_query.where(OrderItem.daily_order_snapshot_id.is_(None))
        lines = db.scalars(lines_query.order_by(OrderItem.line_number, OrderItem.id)).all()
        task = db.scalar(select(DeliveryTask).where(DeliveryTask.order_id == order.id))
        result.append({"id": order.id, "customer_id": order.customer_id, "delivery_date": order.delivery_date,
            "status": order.status, "is_demo_data": order.is_demo_data, "delivery_task_id": task.id if task else None,
            "snapshot_revision": latest.revision_no if latest else None,
            "items": [{"id": item.id, "product_id": item.product_id,
                       "quantity": item.quantity_amount or item.quantity,
                       "quantity_unit": item.quantity_unit_snapshot, "packet_count": item.packet_count}
                      for item in lines]})
    return result


@router.post("/orders", status_code=201)
def create_order(payload: OrderCreate, db: Session = Depends(get_db), actor: User = Depends(require_roles(*DISPATCH_ROLES))):
    customer = db.get(Customer, payload.customer_id)
    if customer is None:
        raise HTTPException(status_code=404, detail="Customer not found")
    for item in payload.items:
        if db.get(Product, item.product_id) is None:
            raise HTTPException(status_code=422, detail=f"Unknown product {item.product_id}")
    order = Order(customer_id=customer.id, delivery_date=payload.delivery_date.isoformat(),
        status="received", address_snapshot=payload.address_snapshot,
        window_start=payload.window_start, window_end=payload.window_end, is_demo_data=customer.is_demo_data)
    db.add(order)
    db.flush()
    for line in payload.items:
        db.add(OrderItem(order_id=order.id, product_id=line.product_id, quantity=max(1, int(line.quantity)),
                         quantity_amount=line.quantity, packet_count=line.packet_count))
    db.add(DeliveryTask(order_id=order.id))
    db.add(AuditEvent(actor_user_id=actor.id, action="order.created", entity_type="order", entity_id=order.id))
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        _db_error(exc)
    return {"id": order.id, "customer_id": order.customer_id, "delivery_date": payload.delivery_date,
            "status": order.status, "delivery_task_id": order.delivery_task.id}


def _active_assignment(db: Session, customer_id: str, service_date: date):
    return db.scalar(select(CustomerRouteAssignment).where(
        CustomerRouteAssignment.customer_id == customer_id,
        CustomerRouteAssignment.valid_from <= service_date,
        (CustomerRouteAssignment.valid_to.is_(None) | (CustomerRouteAssignment.valid_to >= service_date)),
    ).order_by(CustomerRouteAssignment.valid_from.desc()).limit(1))


def _window_seconds(start: str | None, end: str | None) -> tuple[int, int]:
    if not start and not end:
        return (0, 24 * 60 * 60)
    def seconds(value: str | None, default: int) -> int:
        if value is None:
            return default
        hour, minute = (int(part) for part in value.split(":"))
        return hour * 3600 + minute * 60
    lower, upper = seconds(start, 0), seconds(end, 24 * 60 * 60)
    if upper < lower:
        raise HTTPException(status_code=422, detail="Delivery window end must follow its start")
    return lower, upper


@router.post("/orders/finalize", response_model=FinalizationOut)
def finalize_daily_orders(payload: FinalizationRequest, db: Session = Depends(get_db),
                          actor: User = Depends(require_roles(*DISPATCH_ROLES))):
    replay = db.scalar(select(OrderFinalizationBatch).where(
        OrderFinalizationBatch.source_system == payload.source_system,
        OrderFinalizationBatch.idempotency_key == payload.idempotency_key))
    if replay:
        if (replay.service_date != payload.service_date
                or replay.supersedes_batch_id != payload.correction_of_batch_id):
            raise HTTPException(status_code=409, detail="Finalization idempotency key was already used for a different request")
        count = db.scalar(select(func.count()).select_from(DailyOrderSnapshot).where(
            DailyOrderSnapshot.finalization_batch_id == replay.id)) or 0
        return FinalizationOut(id=replay.id, service_date=replay.service_date, revision_no=replay.revision_no,
            status=replay.status, idempotent_replay=True, snapshot_count=count)

    previous = db.scalar(select(OrderFinalizationBatch).where(
        OrderFinalizationBatch.service_date == payload.service_date,
        OrderFinalizationBatch.status == "finalized").order_by(OrderFinalizationBatch.revision_no.desc()).limit(1))
    if previous and payload.correction_of_batch_id != previous.id:
        raise HTTPException(status_code=409, detail="A finalized batch exists; corrections must explicitly supersede the latest batch")
    if not previous and payload.correction_of_batch_id:
        raise HTTPException(status_code=409, detail="The correction target is not the current finalized batch")
    revision_no = previous.revision_no + 1 if previous else 1
    batch = OrderFinalizationBatch(service_date=payload.service_date, revision_no=revision_no,
        source_system=payload.source_system, idempotency_key=payload.idempotency_key,
        supersedes_batch_id=previous.id if previous else None, status="draft", created_by_user_id=actor.id)
    db.add(batch)
    db.flush()

    subscriptions = db.scalars(select(Subscription).where(Subscription.status == "active")).all()
    for subscription in subscriptions:
        sub_revision = db.scalar(select(SubscriptionRevision).where(
            SubscriptionRevision.subscription_id == subscription.id,
            SubscriptionRevision.status == "active",
            SubscriptionRevision.effective_from <= payload.service_date,
            (SubscriptionRevision.effective_to.is_(None) | (SubscriptionRevision.effective_to >= payload.service_date)),
        ).order_by(SubscriptionRevision.version_no.desc()).limit(1))
        if sub_revision is None:
            continue
        customer = db.get(Customer, subscription.customer_id)
        if customer is None:
            continue
        order = db.scalar(select(Order).where(Order.customer_id == customer.id,
                                               Order.delivery_date == payload.service_date.isoformat()))
        if order is None:
            order = Order(customer_id=customer.id, delivery_date=payload.service_date.isoformat(),
                status="received", address_snapshot=customer.address, is_demo_data=customer.is_demo_data)
            db.add(order)
            db.flush()
        task = db.scalar(select(DeliveryTask).where(DeliveryTask.order_id == order.id))
        if task is None:
            task = DeliveryTask(order_id=order.id)
            db.add(task)
        assignment = _active_assignment(db, customer.id, payload.service_date)
        polygon = db.get(RoutePolygonVersion, assignment.polygon_version_id) if assignment else None
        route = db.get(PermanentRoute, assignment.route_id) if assignment else None
        snapshot = DailyOrderSnapshot(
            order_id=order.id, finalization_batch_id=batch.id, revision_no=revision_no,
            subscription_revision_id=sub_revision.id,
            customer_route_assignment_id=assignment.id if assignment else None,
            permanent_route_id=route.id if route else None, polygon_version_id=polygon.id if polygon else None,
            customer_snapshot_json=json.dumps({"name": customer.name, "address": order.address_snapshot,
                "latitude": customer.latitude, "longitude": customer.longitude,
                "delivery_instructions": customer.delivery_instructions,
                "delivery_window": {"start": order.window_start, "end": order.window_end},
                "is_demo_data": customer.is_demo_data}, separators=(",", ":")),
            route_snapshot_json=json.dumps({"route_id": route.id if route else None,
                "route_code": route.route_code if route else None,
                "polygon_version_id": polygon.id if polygon else None,
                "polygon": json.loads(polygon.polygon_geojson) if polygon else None}, separators=(",", ":")),
            distribution_requirements_json="{}",
        )
        db.add(snapshot)
        db.flush()
        revision_items = db.scalars(select(SubscriptionRevisionItem).where(
            SubscriptionRevisionItem.revision_id == sub_revision.id).order_by(SubscriptionRevisionItem.line_no)).all()
        for line_no, line in enumerate(revision_items, start=1):
            product = db.get(Product, line.product_id)
            db.add(OrderItem(order_id=order.id, product_id=line.product_id,
                quantity=max(1, int(line.quantity)), quantity_amount=line.quantity,
                daily_order_snapshot_id=snapshot.id, line_number=line_no,
                product_name_snapshot=product.name if product else None,
                quantity_unit_snapshot=line.quantity_unit, packet_count=line.packet_count))
    existing_batch_orders = set(db.scalars(select(DailyOrderSnapshot.order_id).where(
        DailyOrderSnapshot.finalization_batch_id == batch.id)))
    # Manual orders and legacy daily orders also receive an immutable finalized snapshot.
    daily_orders = db.scalars(select(Order).where(Order.delivery_date == payload.service_date.isoformat())).all()
    for order in daily_orders:
        if order.id in existing_batch_orders:
            continue
        customer = db.get(Customer, order.customer_id)
        assignment = _active_assignment(db, customer.id, payload.service_date) if customer else None
        route = db.get(PermanentRoute, assignment.route_id) if assignment else None
        polygon = db.get(RoutePolygonVersion, assignment.polygon_version_id) if assignment else None
        subscription_revision = db.scalar(select(SubscriptionRevision).join(Subscription).where(
            Subscription.customer_id == order.customer_id,
            SubscriptionRevision.status == "active",
            SubscriptionRevision.effective_from <= payload.service_date,
            (SubscriptionRevision.effective_to.is_(None) | (SubscriptionRevision.effective_to >= payload.service_date)),
        ).order_by(SubscriptionRevision.version_no.desc()).limit(1))
        task = db.scalar(select(DeliveryTask).where(DeliveryTask.order_id == order.id))
        if task is None:
            db.add(DeliveryTask(order_id=order.id))
        snapshot = DailyOrderSnapshot(order_id=order.id, finalization_batch_id=batch.id,
            revision_no=revision_no, subscription_revision_id=subscription_revision.id if subscription_revision else None,
            customer_route_assignment_id=assignment.id if assignment else None,
            permanent_route_id=route.id if route else None, polygon_version_id=polygon.id if polygon else None,
            customer_snapshot_json=json.dumps({"name": customer.name if customer else None,
                "address": order.address_snapshot, "latitude": customer.latitude if customer else None,
                "longitude": customer.longitude if customer else None,
                "delivery_instructions": customer.delivery_instructions if customer else None,
                "delivery_window": {"start": order.window_start, "end": order.window_end},
                "is_demo_data": bool(customer and customer.is_demo_data)}, separators=(",", ":")),
            route_snapshot_json=json.dumps({"route_id": route.id if route else None,
                "route_code": route.route_code if route else None,
                "polygon_version_id": polygon.id if polygon else None,
                "polygon": json.loads(polygon.polygon_geojson) if polygon else None}, separators=(",", ":")),
            distribution_requirements_json="{}")
        db.add(snapshot)
        db.flush()
        latest_snapshot = db.scalar(select(DailyOrderSnapshot).where(DailyOrderSnapshot.order_id == order.id,
            DailyOrderSnapshot.id != snapshot.id).order_by(DailyOrderSnapshot.revision_no.desc()).limit(1))
        source_items_query = select(OrderItem).where(OrderItem.order_id == order.id)
        if latest_snapshot:
            source_items_query = source_items_query.where(OrderItem.daily_order_snapshot_id == latest_snapshot.id)
        else:
            source_items_query = source_items_query.where(OrderItem.daily_order_snapshot_id.is_(None))
        source_items = db.scalars(source_items_query.order_by(OrderItem.line_number, OrderItem.id)).all()
        for line_no, item in enumerate(source_items, start=1):
            product = db.get(Product, item.product_id)
            db.add(OrderItem(order_id=order.id, product_id=item.product_id, quantity=item.quantity,
                quantity_amount=item.quantity_amount or Decimal(item.quantity),
                daily_order_snapshot_id=snapshot.id, line_number=line_no,
                product_name_snapshot=item.product_name_snapshot or (product.name if product else None),
                quantity_unit_snapshot=item.quantity_unit_snapshot or (product.quantity_unit if product else None),
                packet_count=item.packet_count or 0))
    snapshots = db.scalars(select(DailyOrderSnapshot).where(DailyOrderSnapshot.finalization_batch_id == batch.id)).all()
    batch.status = "finalized"
    batch.finalized_at = datetime.now(timezone.utc)
    db.add(AuditEvent(actor_user_id=actor.id, action="orders.finalized", entity_type="order_finalization_batch",
        entity_id=batch.id, details=json.dumps({"service_date": payload.service_date.isoformat(), "revision_no": revision_no})))
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        duplicate = db.scalar(select(OrderFinalizationBatch).where(
            OrderFinalizationBatch.source_system == payload.source_system,
            OrderFinalizationBatch.idempotency_key == payload.idempotency_key))
        if duplicate:
            count = db.scalar(select(func.count()).select_from(DailyOrderSnapshot).where(
                DailyOrderSnapshot.finalization_batch_id == duplicate.id)) or 0
            return FinalizationOut(id=duplicate.id, service_date=duplicate.service_date,
                revision_no=duplicate.revision_no, status=duplicate.status, idempotent_replay=True, snapshot_count=count)
        _db_error(exc)
    return FinalizationOut(id=batch.id, service_date=batch.service_date, revision_no=revision_no,
        status=batch.status, snapshot_count=len(snapshots))


@router.get("/finalizations/{batch_id}/snapshots", response_model=list[SnapshotOut])
def get_finalization_snapshots(batch_id: str, db: Session = Depends(get_db),
                               _actor: User = Depends(require_roles(*DISPATCH_ROLES))):
    batch = db.get(OrderFinalizationBatch, batch_id)
    if batch is None:
        raise HTTPException(status_code=404, detail="Finalization batch not found")
    rows = db.scalars(select(DailyOrderSnapshot).where(DailyOrderSnapshot.finalization_batch_id == batch_id)
                      .order_by(DailyOrderSnapshot.order_id))
    return [SnapshotOut(id=row.id, order_id=row.order_id, revision_no=row.revision_no,
        customer_snapshot=json.loads(row.customer_snapshot_json), route_snapshot=json.loads(row.route_snapshot_json),
        distribution_requirements=json.loads(row.distribution_requirements_json),
        items=[{"product_id": item.product_id, "product_name": item.product_name_snapshot,
                "quantity": item.quantity_amount or item.quantity,
                "quantity_unit": item.quantity_unit_snapshot, "packet_count": item.packet_count}
               for item in db.scalars(select(OrderItem).where(OrderItem.daily_order_snapshot_id == row.id)
                   .order_by(OrderItem.line_number))]) for row in rows]


@router.get("/operational-settings")
def list_operational_settings(db: Session = Depends(get_db), _actor: User = Depends(require_roles(*DISPATCH_ROLES))):
    return [{"key": row.key, "value": json.loads(row.value_json), "description": row.description,
             "version": row.version, "updated_at": row.updated_at} for row in db.scalars(select(OperationalSetting).order_by(OperationalSetting.key))]


@router.put("/operational-settings/{key}")
def set_operational_setting(key: str, payload: OperationalSettingInput, db: Session = Depends(get_db),
                            actor: User = Depends(require_roles(UserRole.DISPATCHER))):
    if key.startswith("facility_coordinates:"):
        facility_id = key.partition(":")[2]
        facility = db.get(DistributionFacility, facility_id)
        try:
            latitude, longitude = float(payload.value["latitude"]), float(payload.value["longitude"])
        except (KeyError, TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="Facility coordinate setting requires numeric latitude and longitude") from exc
        if facility is None or facility.facility_type != "dark_store":
            raise HTTPException(status_code=404, detail="Coordinates can only be configured for an existing dark store")
        if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
            raise HTTPException(status_code=422, detail="Facility coordinates are outside valid ranges")
        payload.value = {**payload.value, "latitude": latitude, "longitude": longitude}
    elif key == "optimization_constraints":
        capacity = payload.value.get("packet_capacity", 100)
        service_seconds = payload.value.get("service_time_seconds", 300)
        if not isinstance(capacity, int) or not 1 <= capacity <= 10000:
            raise HTTPException(status_code=422, detail="packet_capacity must be between 1 and 10000")
        if not isinstance(service_seconds, int) or not 0 <= service_seconds <= 3600:
            raise HTTPException(status_code=422, detail="service_time_seconds must be between 0 and 3600")
    elif key == "gps_stale_after_seconds":
        seconds = payload.value.get("seconds")
        if not isinstance(seconds, int) or not 1 <= seconds <= 86400:
            raise HTTPException(status_code=422, detail="seconds must be between 1 and 86400")
    row = db.scalar(select(OperationalSetting).where(OperationalSetting.key == key))
    if row is None:
        row = OperationalSetting(key=key, value_json=json.dumps(payload.value), description=payload.description,
                                  version=1, updated_by_user_id=actor.id)
        db.add(row)
    else:
        row.version += 1
        row.value_json = json.dumps(payload.value)
        row.description = payload.description
        row.updated_by_user_id = actor.id
        row.updated_at = datetime.now(timezone.utc)
    db.flush()
    db.add(OperationalSettingRevision(setting_id=row.id, version_no=row.version,
        value_json=row.value_json, description=row.description, changed_by_user_id=actor.id))
    db.commit()
    return {"key": row.key, "value": payload.value, "description": row.description, "version": row.version}


@router.post("/plans/optimize")
def optimize_delivery_plan(payload: OptimizeRequest, db: Session = Depends(get_db),
                           actor: User = Depends(require_roles(*DISPATCH_ROLES))):
    dc = db.get(DistributionFacility, payload.distribution_centre_id)
    if dc is None or dc.facility_type != "distribution_centre":
        raise HTTPException(status_code=422, detail="Select a distribution centre")
    request_identity = json.dumps({
        "distribution_centre_id": payload.distribution_centre_id,
        "service_date": payload.service_date.isoformat(),
        "packet_capacity": payload.packet_capacity,
        "delivery_window_start": payload.delivery_window_start,
        "delivery_window_end": payload.delivery_window_end,
    }, sort_keys=True, separators=(",", ":"))
    request_hash = sha256(request_identity.encode()).hexdigest()
    prior_plan = db.scalar(select(DeliveryPlanVersion).where(
        DeliveryPlanVersion.optimization_source_system == payload.source_system,
        DeliveryPlanVersion.optimization_idempotency_key == payload.idempotency_key))
    if prior_plan:
        if prior_plan.optimization_request_hash != request_hash:
            raise HTTPException(status_code=409, detail="Optimization idempotency key was already used for a different request")
        evaluation = json.loads(prior_plan.evaluation_snapshot_json or "{}")
        return {"plan_version_id": prior_plan.id, "version_no": prior_plan.version_no,
            "status": prior_plan.status, "routes": evaluation.get("routes", []), "idempotent_replay": True}
    batch = db.scalar(select(OrderFinalizationBatch).where(OrderFinalizationBatch.service_date == payload.service_date,
        OrderFinalizationBatch.status == "finalized").order_by(OrderFinalizationBatch.revision_no.desc()).limit(1))
    if batch is None:
        raise HTTPException(status_code=409, detail="Finalize daily orders before route planning")
    snapshots = db.scalars(select(DailyOrderSnapshot).where(
        DailyOrderSnapshot.finalization_batch_id == batch.id,
        DailyOrderSnapshot.permanent_route_id.is_not(None))).all()
    route_ids = sorted({row.permanent_route_id for row in snapshots if row.permanent_route_id})
    if not route_ids:
        raise HTTPException(status_code=409, detail="No finalized orders have permanent route assignments")
    settings = get_settings()
    if not settings.road_routing_base_url:
        raise HTTPException(status_code=503, detail="Configure ROAD_ROUTING_BASE_URL before optimizing road routes")
    provider = OSRMRoadDistanceProvider(settings.road_routing_base_url)
    constraint_setting = db.scalar(select(OperationalSetting).where(OperationalSetting.key == "optimization_constraints"))
    configured = json.loads(constraint_setting.value_json) if constraint_setting else {}
    packet_capacity = payload.packet_capacity or int(configured.get("packet_capacity", 100))
    service_time_seconds = int(configured.get("service_time_seconds", 300))
    version_no = (db.scalar(select(func.max(DeliveryPlanVersion.version_no)).where(
        DeliveryPlanVersion.distribution_centre_id == dc.id,
        DeliveryPlanVersion.service_date == payload.service_date)) or 0) + 1
    plan = DeliveryPlanVersion(distribution_centre_id=dc.id, service_date=payload.service_date,
        finalization_batch_id=batch.id, version_no=version_no, status="proposed",
        optimization_source_system=payload.source_system,
        optimization_idempotency_key=payload.idempotency_key,
        optimization_request_hash=request_hash,
        constraints_snapshot_json=json.dumps({"packet_capacity": packet_capacity,
            "service_time_seconds": service_time_seconds,
            "delivery_window_start": payload.delivery_window_start,
            "delivery_window_end": payload.delivery_window_end}),
        created_by_user_id=actor.id)
    db.add(plan)
    db.flush()
    result_routes = []
    try:
        for route_id in route_ids:
            route = db.get(PermanentRoute, route_id)
            if route is None:
                continue
            if route.dark_store.parent_facility_id != dc.id:
                raise HTTPException(status_code=409, detail=f"Route {route.route_code} belongs to another distribution centre")
            run = db.scalar(select(DeliveryRun).where(DeliveryRun.route_id == route_id,
                DeliveryRun.service_date == payload.service_date))
            if run is None:
                run = DeliveryRun(route_id=route_id, distribution_centre_id=dc.id,
                                  service_date=payload.service_date, status="planned")
                db.add(run)
                db.flush()
            completed_ids = set(db.scalars(select(DeliveryTask.id).where(DeliveryTask.state.in_(["completed", "cancelled"]))))
            tasks = []
            for snapshot in snapshots:
                if snapshot.permanent_route_id != route_id:
                    continue
                task = db.scalar(select(DeliveryTask).where(DeliveryTask.order_id == snapshot.order_id))
                if task and task.id not in completed_ids:
                    tasks.append((snapshot, task))
            tasks.sort(key=lambda pair: pair[0].order_id)
            locations = [(route.dark_store_id, None, None)]
            demands = []
            time_windows = []
            product_mix: dict[str, dict[str, Any]] = {}
            for snapshot, task in tasks:
                order = db.get(Order, snapshot.order_id)
                customer_snapshot = json.loads(snapshot.customer_snapshot_json)
                lat, lon = customer_snapshot.get("latitude"), customer_snapshot.get("longitude")
                if lat is None or lon is None:
                    raise HTTPException(status_code=422, detail=f"Order {order.id} has no actual customer coordinates")
                locations.append((order.id, lat, lon))
                packet_count = db.scalar(select(func.coalesce(func.sum(OrderItem.packet_count), 0)).where(
                    OrderItem.daily_order_snapshot_id == snapshot.id))
                demands.append(int(packet_count or 0))
                for order_item in db.scalars(select(OrderItem).where(OrderItem.daily_order_snapshot_id == snapshot.id)):
                    mix = product_mix.setdefault(order_item.product_id, {"quantity": Decimal("0"),
                        "quantity_unit": order_item.quantity_unit_snapshot or "unit", "packet_count": 0})
                    mix["quantity"] += order_item.quantity_amount or Decimal(order_item.quantity)
                    mix["packet_count"] += order_item.packet_count or 0
                configured_window = payload.delivery_window_start, payload.delivery_window_end
                snap_window = customer_snapshot.get("delivery_window", {})
                time_windows.append(_window_seconds(
                    snap_window.get("start") or configured_window[0],
                    snap_window.get("end") or configured_window[1]))
            if tasks:
                # Depot coordinates must be supplied as real facility data; absent coordinates fail closed.
                depot = db.execute(select(OperationalSetting.value_json).where(OperationalSetting.key == f"facility_coordinates:{route.dark_store_id}")).scalar_one_or_none()
                if depot is None:
                    raise HTTPException(status_code=422, detail=f"Dark store {route.dark_store_id} has no configured coordinates")
                depot_location = json.loads(depot)
                points = [(float(depot_location["longitude"]), float(depot_location["latitude"]))]
                points.extend((float(lon), float(lat)) for _, lat, lon in locations[1:])
                distances, durations = provider.matrix(points)
                sequence = optimize_single_vehicle(distances, durations, demands,
                    packet_capacity, time_windows_seconds=time_windows,
                    stop_service_seconds=service_time_seconds)
                for sequence_no, index in enumerate(sequence, start=1):
                    snapshot, task = tasks[index]
                    customer_snapshot = json.loads(snapshot.customer_snapshot_json)
                    db.add(DeliveryPlanStop(plan_version_id=plan.id, delivery_task_id=task.id,
                        delivery_run_id=run.id, sequence_no=sequence_no,
                        plan_snapshot_json=json.dumps({"order_id": snapshot.order_id,
                            "address": customer_snapshot.get("address"), "latitude": customer_snapshot.get("latitude"),
                            "longitude": customer_snapshot.get("longitude"), "packet_count": demands[index],
                            "delivery_window": customer_snapshot.get("delivery_window")}, separators=(",", ":"))))
                total_distance = sum(distances[a][b] for a, b in zip([0] + [index + 1 for index in sequence],
                                                                     [index + 1 for index in sequence] + [0]))
                total_duration = sum(durations[a][b] for a, b in zip([0] + [index + 1 for index in sequence],
                                                                     [index + 1 for index in sequence] + [0]))
            else:
                total_distance = total_duration = 0
            result_routes.append({"route_id": route_id, "delivery_run_id": run.id,
                "customer_count": len(tasks), "order_count": len(tasks), "task_count": len(tasks),
                "packet_count": sum(demands), "product_mix": {key: {**value, "quantity": str(value["quantity"])}
                    for key, value in product_mix.items()},
                "road_distance_meters": total_distance, "travel_time_seconds": total_duration,
                "estimated_completion_duration_seconds": total_duration + len(tasks) * service_time_seconds})
        plan.evaluation_snapshot_json = json.dumps({"provider": "OSRM-compatible road table API",
            "computed_at": datetime.now(timezone.utc).isoformat(), "routes": result_routes}, separators=(",", ":"))
        db.add(AuditEvent(actor_user_id=actor.id, action="delivery_plan.proposed", entity_type="delivery_plan_version",
            entity_id=plan.id, details=json.dumps({"source_system": payload.source_system,
                "idempotency_key": payload.idempotency_key})))
        db.commit()
    except RoutingProviderUnavailable as exc:
        db.rollback()
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        _db_error(exc)
    return {"plan_version_id": plan.id, "version_no": version_no, "status": "proposed",
        "routes": result_routes, "idempotent_replay": False}


@router.post("/plans/{plan_id}/approve")
async def approve_delivery_plan(plan_id: str, payload: PlanApproval, db: Session = Depends(get_db),
                          actor: User = Depends(require_roles(UserRole.DISPATCHER))):
    previous_event = db.scalar(select(DeliveryPlanActivationEvent).where(
        DeliveryPlanActivationEvent.source_system == "dispatcher-api",
        DeliveryPlanActivationEvent.idempotency_key == payload.idempotency_key))
    if previous_event:
        if previous_event.plan_version_id != plan_id or previous_event.action != "activated":
            raise HTTPException(status_code=409, detail="Plan approval idempotency key was already used for another plan")
        return {"plan_version_id": previous_event.plan_version_id, "action": previous_event.action, "idempotent_replay": True}
    plan = db.get(DeliveryPlanVersion, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="Plan not found")
    if plan.status == "approved":
        return {"plan_version_id": plan.id, "action": "activated", "idempotent_replay": True}
    if plan.status != "proposed":
        raise HTTPException(status_code=409, detail="Only proposed plans can be approved")
    head = db.get(DailyPlanHead, {"distribution_centre_id": plan.distribution_centre_id, "service_date": plan.service_date})
    if head and head.active_plan_version_id:
        previous = db.get(DeliveryPlanVersion, head.active_plan_version_id)
        if previous:
            previous.status = "superseded"
            db.add(DeliveryPlanActivationEvent(plan_version_id=previous.id, action="superseded",
                source_system="dispatcher-api", idempotency_key=f"supersede:{payload.idempotency_key}", actor_user_id=actor.id))
    plan.status = "approved"
    if head is None:
        head = DailyPlanHead(distribution_centre_id=plan.distribution_centre_id,
                             service_date=plan.service_date, active_plan_version_id=plan.id)
        db.add(head)
    else:
        head.active_plan_version_id = plan.id
        head.updated_at = datetime.now(timezone.utc)
    db.add(DeliveryPlanActivationEvent(plan_version_id=plan.id, action="activated",
        source_system="dispatcher-api", idempotency_key=payload.idempotency_key, actor_user_id=actor.id))
    db.commit()
    run_ids = set(db.scalars(select(DeliveryPlanStop.delivery_run_id).where(DeliveryPlanStop.plan_version_id == plan.id)))
    rider_ids = set(db.scalars(select(PlanRiderAssignment.rider_id).where(PlanRiderAssignment.plan_version_id == plan.id)))
    order_ids = set(db.scalars(select(DeliveryTask.order_id).join(DeliveryPlanStop,
        DeliveryPlanStop.delivery_task_id == DeliveryTask.id).where(DeliveryPlanStop.plan_version_id == plan.id)))
    await manager.publish("plan.activated", {"plan_version_id": plan.id, "version_no": plan.version_no,
        "service_date": plan.service_date.isoformat()}, rider_ids=rider_ids,
        delivery_run_ids=run_ids, order_ids=order_ids)
    return {"plan_version_id": plan.id, "action": "activated", "idempotent_replay": False}


@router.post("/plans/{plan_id}/assignments")
def assign_rider(plan_id: str, delivery_run_id: str, rider_id: str, idempotency_key: str,
                 db: Session = Depends(get_db), actor: User = Depends(require_roles(UserRole.DISPATCHER))):
    plan = db.get(DeliveryPlanVersion, plan_id)
    rider = db.get(Rider, rider_id)
    if plan is None or rider is None:
        raise HTTPException(status_code=404, detail="Plan or rider not found")
    if plan.status != "approved":
        raise HTTPException(status_code=409, detail="Riders can only be assigned to an approved plan")
    if rider.availability != "available":
        raise HTTPException(status_code=409, detail="Rider is not marked available")
    run = db.get(DeliveryRun, delivery_run_id)
    if run is None or run.service_date != plan.service_date or run.distribution_centre_id != plan.distribution_centre_id:
        raise HTTPException(status_code=422, detail="Delivery run does not belong to this plan scope")
    capacity = json.loads(rider.capacity_config).get("packet_capacity")
    if capacity is not None:
        stop_ids = db.scalars(select(DeliveryPlanStop.delivery_task_id).where(
            DeliveryPlanStop.plan_version_id == plan.id, DeliveryPlanStop.delivery_run_id == run.id)).all()
        packet_total = db.scalar(select(func.coalesce(func.sum(OrderItem.packet_count), 0)).join(
            DailyOrderSnapshot, DailyOrderSnapshot.id == OrderItem.daily_order_snapshot_id).join(
            DeliveryTask, DeliveryTask.order_id == DailyOrderSnapshot.order_id).where(
            DeliveryTask.id.in_(stop_ids), DailyOrderSnapshot.finalization_batch_id == plan.finalization_batch_id)) or 0
        if packet_total > int(capacity):
            raise HTTPException(status_code=409, detail="Rider packet capacity is lower than the planned manifest")
    existing = db.scalar(select(PlanRiderAssignment).where(PlanRiderAssignment.source_system == "dispatcher-api",
        PlanRiderAssignment.idempotency_key == idempotency_key))
    if existing:
        if existing.plan_version_id != plan.id or existing.delivery_run_id != run.id or existing.rider_id != rider.id:
            raise HTTPException(status_code=409, detail="Assignment idempotency key was already used for a different assignment")
        return {"id": existing.id, "idempotent_replay": True}
    assignment = PlanRiderAssignment(plan_version_id=plan.id, delivery_run_id=delivery_run_id,
        rider_id=rider.id, source_system="dispatcher-api", idempotency_key=idempotency_key,
        assigned_by_user_id=actor.id)
    db.add(assignment)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        _db_error(exc)
    return {"id": assignment.id, "plan_version_id": plan.id, "rider_id": rider.id, "idempotent_replay": False}


@router.get("/plans/{plan_id}/manifests")
def list_packet_manifests(plan_id: str, db: Session = Depends(get_db),
                          _actor: User = Depends(require_roles(*DISPATCH_ROLES))):
    manifests = db.scalars(select(PacketManifest).where(PacketManifest.plan_version_id == plan_id)).all()
    return [{"id": manifest.id, "delivery_run_id": manifest.delivery_run_id,
        "rider_pickup_at": manifest.rider_pickup_at,
        "lines": [{"product_id": line.product_id, "planned_quantity": line.planned_quantity,
            "quantity_unit": line.quantity_unit, "planned_packet_count": line.planned_packet_count,
            "picked_packet_count": line.picked_packet_count} for line in manifest.lines]}
        for manifest in manifests]


@router.post("/plans/{plan_id}/runs/{run_id}/manifest", status_code=201)
def create_packet_manifest(plan_id: str, run_id: str, db: Session = Depends(get_db),
                           actor: User = Depends(require_roles(*DISPATCH_ROLES))):
    plan = db.get(DeliveryPlanVersion, plan_id)
    run = db.get(DeliveryRun, run_id)
    if plan is None or run is None or run.service_date != plan.service_date or run.distribution_centre_id != plan.distribution_centre_id:
        raise HTTPException(status_code=404, detail="Plan or matching delivery run not found")
    if plan.status != "approved":
        raise HTTPException(status_code=409, detail="Packet manifests can be created for approved plans")
    existing = db.scalar(select(PacketManifest).where(PacketManifest.plan_version_id == plan.id,
        PacketManifest.delivery_run_id == run.id))
    if existing:
        return {"id": existing.id, "delivery_run_id": run.id, "idempotent_replay": True,
                "lines": [{"product_id": line.product_id, "planned_quantity": line.planned_quantity,
                    "quantity_unit": line.quantity_unit, "planned_packet_count": line.planned_packet_count}
                    for line in existing.lines]}
    task_ids = db.scalars(select(DeliveryPlanStop.delivery_task_id).where(
        DeliveryPlanStop.plan_version_id == plan.id, DeliveryPlanStop.delivery_run_id == run.id)).all()
    totals: dict[str, dict[str, Any]] = {}
    order_ids = db.scalars(select(DeliveryTask.order_id).where(DeliveryTask.id.in_(task_ids))).all() if task_ids else []
    snapshots = db.scalars(select(DailyOrderSnapshot).where(DailyOrderSnapshot.order_id.in_(order_ids),
        DailyOrderSnapshot.finalization_batch_id == plan.finalization_batch_id)).all() if order_ids else []
    for snapshot in snapshots:
        for item in db.scalars(select(OrderItem).where(OrderItem.daily_order_snapshot_id == snapshot.id)):
            total = totals.setdefault(item.product_id, {"quantity": Decimal("0"), "unit": item.quantity_unit_snapshot or "unit", "packets": 0})
            total["quantity"] += item.quantity_amount or Decimal(item.quantity)
            total["packets"] += item.packet_count or 0
    manifest = PacketManifest(plan_version_id=plan.id, delivery_run_id=run.id)
    db.add(manifest)
    db.flush()
    for product_id, values in totals.items():
        db.add(PacketManifestLine(manifest_id=manifest.id, product_id=product_id,
            planned_quantity=values["quantity"], quantity_unit=values["unit"],
            planned_packet_count=values["packets"], picked_packet_count=0))
    db.add(AuditEvent(actor_user_id=actor.id, action="packet_manifest.created", entity_type="packet_manifest", entity_id=manifest.id))
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        duplicate = db.scalar(select(PacketManifest).where(PacketManifest.plan_version_id == plan.id,
            PacketManifest.delivery_run_id == run.id))
        if duplicate:
            return {"id": duplicate.id, "delivery_run_id": run.id, "idempotent_replay": True}
        _db_error(exc)
    return {"id": manifest.id, "delivery_run_id": run.id, "idempotent_replay": False,
            "lines": [{"product_id": line.product_id, "planned_quantity": line.planned_quantity,
                "quantity_unit": line.quantity_unit, "planned_packet_count": line.planned_packet_count}
                for line in manifest.lines]}


@router.post("/packet-manifests/{manifest_id}/pickup")
def confirm_manifest_pickup(manifest_id: str, payload: ManifestPickup, db: Session = Depends(get_db),
                            actor: User = Depends(require_roles(UserRole.HUB_INSPECTOR, UserRole.DISPATCHER))):
    manifest = db.get(PacketManifest, manifest_id)
    if manifest is None:
        raise HTTPException(status_code=404, detail="Packet manifest not found")
    lines = {line.product_id: line for line in manifest.lines}
    if set(payload.picked_packet_counts) - set(lines):
        raise HTTPException(status_code=422, detail="Manifest contains no such product")
    if manifest.rider_pickup_at:
        if any(line.picked_packet_count != payload.picked_packet_counts.get(product_id, 0)
               for product_id, line in lines.items()):
            raise HTTPException(status_code=409, detail="Pickup was already confirmed with different quantities")
        return {"manifest_id": manifest.id, "rider_pickup_at": manifest.rider_pickup_at, "idempotent_replay": True}
    for product_id, line in lines.items():
        picked = payload.picked_packet_counts.get(product_id, 0)
        if picked > line.planned_packet_count:
            raise HTTPException(status_code=422, detail="Picked packets cannot exceed the planned manifest")
        line.picked_packet_count = picked
    manifest.rider_pickup_at = datetime.now(timezone.utc)
    manifest.pickup_confirmed_by_user_id = actor.id
    db.commit()
    return {"manifest_id": manifest.id, "rider_pickup_at": manifest.rider_pickup_at, "idempotent_replay": False}


@router.get("/rider/assignments")
def rider_assignments(db: Session = Depends(get_db), actor: User = Depends(require_roles(UserRole.RIDER))):
    rider = db.scalar(select(Rider).where(Rider.user_id == actor.id))
    if rider is None:
        raise HTTPException(status_code=404, detail="Rider profile not found")
    rows = db.execute(select(PlanRiderAssignment, DeliveryRun, DeliveryPlanVersion).join(
        DeliveryRun, DeliveryRun.id == PlanRiderAssignment.delivery_run_id).join(
        DeliveryPlanVersion, DeliveryPlanVersion.id == PlanRiderAssignment.plan_version_id).where(
        PlanRiderAssignment.rider_id == rider.id, DeliveryPlanVersion.status == "approved").order_by(DeliveryRun.service_date)).all()
    return [{"assignment_id": assignment.id, "delivery_run_id": run.id, "service_date": run.service_date,
             "plan_version_id": plan.id, "route_id": run.route_id,
             "stops": [{"stop_id": stop.id, "sequence_no": stop.sequence_no, "delivery_task_id": stop.delivery_task_id,
                        "snapshot": json.loads(stop.plan_snapshot_json)} for stop in db.scalars(
                            select(DeliveryPlanStop).where(DeliveryPlanStop.plan_version_id == plan.id,
                                DeliveryPlanStop.delivery_run_id == run.id).order_by(DeliveryPlanStop.sequence_no))]}
            for assignment, run, plan in rows]


@router.get("/rider/tasks/{task_id}")
def get_rider_task(task_id: str, db: Session = Depends(get_db),
                   actor: User = Depends(require_roles(UserRole.RIDER))):
    rider = db.scalar(select(Rider).where(Rider.user_id == actor.id))
    task = db.get(DeliveryTask, task_id)
    if rider is None or task is None:
        raise HTTPException(status_code=404, detail="Rider or delivery task not found")
    assigned = db.execute(select(DeliveryPlanStop, DeliveryPlanVersion, DeliveryRun).join(
        DeliveryPlanVersion, DeliveryPlanVersion.id == DeliveryPlanStop.plan_version_id).join(
        DeliveryRun, DeliveryRun.id == DeliveryPlanStop.delivery_run_id).join(
        PlanRiderAssignment, (PlanRiderAssignment.delivery_run_id == DeliveryRun.id) &
            (PlanRiderAssignment.plan_version_id == DeliveryPlanStop.plan_version_id)).where(
        DeliveryPlanStop.delivery_task_id == task.id,
        PlanRiderAssignment.rider_id == rider.id,
        DeliveryPlanVersion.status.in_(["approved", "superseded"])).order_by(
            DeliveryPlanVersion.status, DeliveryPlanVersion.version_no.desc()).limit(1)).first()
    if assigned is None:
        raise HTTPException(status_code=403, detail="Delivery task is not assigned to you")
    stop, plan, run = assigned
    snapshot = db.scalar(select(DailyOrderSnapshot).where(
        DailyOrderSnapshot.order_id == task.order_id,
        DailyOrderSnapshot.finalization_batch_id == plan.finalization_batch_id).limit(1))
    if snapshot is None:
        raise HTTPException(status_code=409, detail="Finalized order snapshot for this plan is unavailable")
    items = db.scalars(select(OrderItem).where(OrderItem.daily_order_snapshot_id == snapshot.id)
                       .order_by(OrderItem.line_number)).all()
    order = db.get(Order, task.order_id)
    customer = json.loads(snapshot.customer_snapshot_json)
    return {"delivery_task_id": task.id, "order_id": task.order_id, "status": task.state,
        "delivery_run_id": run.id, "plan_version_id": plan.id, "plan_stop_id": stop.id,
        "sequence_no": stop.sequence_no, "address": customer.get("address"),
        "delivery_instructions": customer.get("delivery_instructions"),
        "is_demo_data": order.is_demo_data if order else False,
        "items": [{"order_item_id": item.id, "product_id": item.product_id,
            "product_name": item.product_name_snapshot, "quantity": item.quantity_amount or item.quantity,
            "quantity_unit": item.quantity_unit_snapshot, "packet_count": item.packet_count or 0}
            for item in items]}


@router.post("/rider/runs/{run_id}/gps")
async def ingest_gps(run_id: str, payload: GPSInput, db: Session = Depends(get_db),
               actor: User = Depends(require_roles(UserRole.RIDER))):
    rider = db.scalar(select(Rider).where(Rider.user_id == actor.id))
    if rider is None:
        raise HTTPException(status_code=404, detail="Rider profile not found")
    assignment = db.scalar(select(PlanRiderAssignment).join(DeliveryPlanVersion).where(
        PlanRiderAssignment.rider_id == rider.id, PlanRiderAssignment.delivery_run_id == run_id,
        DeliveryPlanVersion.status == "approved"))
    if assignment is None:
        raise HTTPException(status_code=403, detail="This delivery run is not assigned to you")
    prior = db.scalar(select(GPSPosition).where(GPSPosition.rider_id == rider.id,
        GPSPosition.device_id == payload.device_id, GPSPosition.device_event_id == payload.device_event_id))
    if prior:
        return {"id": prior.id, "duplicate": True, "recorded_at": prior.recorded_at, "received_at": prior.received_at}
    row = GPSPosition(rider_id=rider.id, delivery_run_id=run_id, device_id=payload.device_id,
        device_event_id=payload.device_event_id, source_system="rider-device",
        latitude=payload.latitude, longitude=payload.longitude,
        accuracy_meters=payload.accuracy_meters, recorded_at=payload.recorded_at)
    db.add(row)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        duplicate = db.scalar(select(GPSPosition).where(GPSPosition.rider_id == rider.id,
            GPSPosition.device_id == payload.device_id, GPSPosition.device_event_id == payload.device_event_id))
        if duplicate:
            return {"id": duplicate.id, "duplicate": True, "recorded_at": duplicate.recorded_at, "received_at": duplicate.received_at}
        _db_error(exc)
    task_ids = db.scalars(select(DeliveryPlanStop.delivery_task_id).where(
        DeliveryPlanStop.plan_version_id == assignment.plan_version_id,
        DeliveryPlanStop.delivery_run_id == run_id)).all()
    order_ids = set(db.scalars(select(DeliveryTask.order_id).where(DeliveryTask.id.in_(task_ids)))) if task_ids else set()
    await manager.publish("gps.position", {"rider_id": rider.id, "delivery_run_id": run_id,
        "latitude": row.latitude, "longitude": row.longitude, "accuracy_meters": row.accuracy_meters,
        "recorded_at": row.recorded_at.isoformat(), "received_at": row.received_at.isoformat()},
        rider_ids={rider.id}, delivery_run_ids={run_id}, order_ids=order_ids)
    return {"id": row.id, "duplicate": False, "recorded_at": row.recorded_at, "received_at": row.received_at}


@router.post("/rider/tasks/{task_id}/confirm")
async def confirm_delivery(task_id: str, payload: DeliveryConfirmation, db: Session = Depends(get_db),
                     actor: User = Depends(require_roles(UserRole.RIDER))):
    rider = db.scalar(select(Rider).where(Rider.user_id == actor.id))
    task = db.get(DeliveryTask, task_id)
    if rider is None or task is None:
        raise HTTPException(status_code=404, detail="Rider or delivery task not found")
    prior = db.scalar(select(DeliveryEvent).where(DeliveryEvent.source_system == "rider-app",
        DeliveryEvent.idempotency_key == payload.idempotency_key))
    if prior:
        if prior.delivery_task_id != task.id or prior.event_type != "delivered" or prior.actor_user_id != actor.id:
            raise HTTPException(status_code=409, detail="Delivery idempotency key was already used for another event")
        return {"event_id": prior.id, "delivery_task_id": task.id, "idempotent_replay": True}
    context = db.execute(select(DeliveryPlanStop, DeliveryRun, DeliveryPlanVersion).join(
        DeliveryRun, DeliveryRun.id == DeliveryPlanStop.delivery_run_id).join(
        DeliveryPlanVersion, DeliveryPlanVersion.id == DeliveryPlanStop.plan_version_id).join(
        PlanRiderAssignment, (PlanRiderAssignment.delivery_run_id == DeliveryRun.id) &
            (PlanRiderAssignment.plan_version_id == DeliveryPlanStop.plan_version_id)).where(
        DeliveryPlanStop.delivery_task_id == task.id, PlanRiderAssignment.rider_id == rider.id,
        DeliveryPlanVersion.status == "approved")).first()
    if context is None:
        raise HTTPException(status_code=403, detail="Task is not on your active assigned plan")
    stop, run, plan = context
    if task.state == "completed":
        raise HTTPException(status_code=409, detail="Delivery task is already completed")
    order_items = {item.id: item for item in db.scalars(select(OrderItem).where(OrderItem.order_id == task.order_id))}
    submitted = {item.order_item_id: item for item in payload.delivered_items}
    if len(submitted) != len(payload.delivered_items) or set(submitted) != set(order_items):
        raise HTTPException(status_code=422, detail="Delivery confirmation must account for each order line exactly once")
    for item_id, order_item in order_items.items():
        delivered = submitted[item_id]
        expected_quantity = order_item.quantity_amount or Decimal(order_item.quantity)
        if delivered.delivered_quantity != expected_quantity or delivered.delivered_packet_count != (order_item.packet_count or 0):
            raise HTTPException(status_code=422, detail="Delivered quantities must match the finalized order")
    event_row = DeliveryEvent(order_id=task.order_id, delivery_task_id=task.id,
        delivery_plan_version_id=plan.id, delivery_plan_stop_id=stop.id, actor_user_id=actor.id,
        event_type="delivered", source_system="rider-app", idempotency_key=payload.idempotency_key,
        details=json.dumps({"note": payload.note}, separators=(",", ":")),
        occurred_at=payload.occurred_at)
    db.add(event_row)
    db.flush()
    for item in payload.delivered_items:
        db.add(DeliveryEventItem(delivery_event_id=event_row.id, order_item_id=item.order_item_id,
            order_id=task.order_id, delivered_quantity=item.delivered_quantity,
            delivered_packet_count=item.delivered_packet_count))
    task.state = "completed"
    order = db.get(Order, task.order_id)
    if order:
        order.status = "delivered"
    db.add(AuditEvent(actor_user_id=actor.id, action="delivery.confirmed", entity_type="delivery_task",
        entity_id=task.id, details=json.dumps({"plan_version_id": plan.id, "plan_stop_id": stop.id})))
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        prior = db.scalar(select(DeliveryEvent).where(DeliveryEvent.source_system == "rider-app",
            DeliveryEvent.idempotency_key == payload.idempotency_key))
        if prior:
            if prior.delivery_task_id == task.id and prior.event_type == "delivered" and prior.actor_user_id == actor.id:
                return {"event_id": prior.id, "delivery_task_id": task.id, "idempotent_replay": True}
        _db_error(exc)
    await manager.publish("delivery.status.updated", {"order_id": task.order_id,
        "delivery_task_id": task.id, "status": task.state, "event_id": event_row.id,
        "plan_version_id": plan.id, "plan_stop_id": stop.id},
        rider_ids={rider.id}, delivery_run_ids={run.id}, order_ids={task.order_id})
    return {"event_id": event_row.id, "delivery_task_id": task.id, "delivery_run_id": run.id,
            "plan_version_id": plan.id, "plan_stop_id": stop.id, "idempotent_replay": False}


@router.post("/rider/tasks/{task_id}/fail")
async def report_delivery_failure(task_id: str, payload: DeliveryFailure, db: Session = Depends(get_db),
                                  actor: User = Depends(require_roles(UserRole.RIDER))):
    rider = db.scalar(select(Rider).where(Rider.user_id == actor.id))
    task = db.get(DeliveryTask, task_id)
    if rider is None or task is None:
        raise HTTPException(status_code=404, detail="Rider or delivery task not found")
    prior = db.scalar(select(DeliveryEvent).where(DeliveryEvent.source_system == "rider-app",
        DeliveryEvent.idempotency_key == payload.idempotency_key))
    if prior:
        if prior.delivery_task_id != task.id or prior.event_type != "delivery_failed" or prior.actor_user_id != actor.id:
            raise HTTPException(status_code=409, detail="Idempotency key was already used for a different delivery event")
        return {"event_id": prior.id, "delivery_task_id": task.id, "idempotent_replay": True}
    context = db.execute(select(DeliveryPlanStop, DeliveryRun, DeliveryPlanVersion).join(
        DeliveryRun, DeliveryRun.id == DeliveryPlanStop.delivery_run_id).join(
        DeliveryPlanVersion, DeliveryPlanVersion.id == DeliveryPlanStop.plan_version_id).join(
        PlanRiderAssignment, (PlanRiderAssignment.delivery_run_id == DeliveryRun.id) &
            (PlanRiderAssignment.plan_version_id == DeliveryPlanStop.plan_version_id)).where(
        DeliveryPlanStop.delivery_task_id == task.id, PlanRiderAssignment.rider_id == rider.id,
        DeliveryPlanVersion.status == "approved")).first()
    if context is None:
        raise HTTPException(status_code=403, detail="Task is not on your active assigned plan")
    stop, run, plan = context
    if task.state == "completed":
        raise HTTPException(status_code=409, detail="Completed deliveries cannot be marked failed")
    detail = {"reason": payload.reason, "note": payload.note}
    event_row = DeliveryEvent(order_id=task.order_id, delivery_task_id=task.id,
        delivery_plan_version_id=plan.id, delivery_plan_stop_id=stop.id, actor_user_id=actor.id,
        event_type="delivery_failed", source_system="rider-app", idempotency_key=payload.idempotency_key,
        details=json.dumps(detail, separators=(",", ":")), occurred_at=payload.occurred_at)
    task.state = "exception"
    order = db.get(Order, task.order_id)
    if order:
        order.status = "exception"
    exception = ExceptionRecord(route_id=run.route_id, order_id=task.order_id, delivery_task_id=task.id,
        delivery_run_id=run.id, rider_id=rider.id, exception_type=payload.reason, status="open",
        summary=(payload.note or payload.reason.replace("_", " "))[:2000])
    db.add_all([event_row, exception, AuditEvent(actor_user_id=actor.id, action="delivery.failed",
        entity_type="delivery_task", entity_id=task.id,
        details=json.dumps({"plan_version_id": plan.id, "plan_stop_id": stop.id, **detail}))])
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        prior = db.scalar(select(DeliveryEvent).where(DeliveryEvent.source_system == "rider-app",
            DeliveryEvent.idempotency_key == payload.idempotency_key))
        if (prior and prior.delivery_task_id == task.id and prior.event_type == "delivery_failed"
                and prior.actor_user_id == actor.id):
            return {"event_id": prior.id, "delivery_task_id": task.id, "idempotent_replay": True}
        _db_error(exc)
    await manager.publish("delivery.exception.reported", {"order_id": task.order_id,
        "delivery_task_id": task.id, "delivery_run_id": run.id, "exception_id": exception.id,
        "status": task.state}, rider_ids={rider.id}, delivery_run_ids={run.id}, order_ids={task.order_id})
    return {"event_id": event_row.id, "exception_id": exception.id,
        "delivery_task_id": task.id, "idempotent_replay": False}


@router.post("/rider/tasks/{task_id}/proof", status_code=201)
def create_proof(task_id: str, payload: ProofInput, db: Session = Depends(get_db),
                 actor: User = Depends(require_roles(UserRole.RIDER))):
    rider = db.scalar(select(Rider).where(Rider.user_id == actor.id))
    task = db.get(DeliveryTask, task_id)
    if rider is None or task is None:
        raise HTTPException(status_code=404, detail="Rider or delivery task not found")
    existing = db.scalar(select(DeliveryProofRecord).where(DeliveryProofRecord.source_system == "rider-app",
        DeliveryProofRecord.idempotency_key == payload.idempotency_key))
    if existing:
        if (existing.delivery_task_id != task.id or existing.captured_by_user_id != actor.id
                or existing.content_hash != payload.content_hash or existing.proof_type != payload.proof_type):
            raise HTTPException(status_code=409, detail="Proof idempotency key was already used for different proof")
        return {"id": existing.id, "idempotent_replay": True}
    delivered = db.execute(select(DeliveryEvent, DeliveryPlanStop, PlanRiderAssignment).join(
        DeliveryPlanStop, DeliveryPlanStop.id == DeliveryEvent.delivery_plan_stop_id).join(
        PlanRiderAssignment, (PlanRiderAssignment.delivery_run_id == DeliveryPlanStop.delivery_run_id) &
            (PlanRiderAssignment.plan_version_id == DeliveryPlanStop.plan_version_id)).where(
        DeliveryEvent.delivery_task_id == task.id, DeliveryEvent.event_type == "delivered",
        PlanRiderAssignment.rider_id == rider.id)).first()
    if delivered is None:
        raise HTTPException(status_code=409, detail="Proof can be attached after an assigned delivery confirmation")
    event_row, stop, _assignment = delivered
    plan = db.get(DeliveryPlanVersion, event_row.delivery_plan_version_id)
    proof = DeliveryProofRecord(delivery_task_id=task.id, delivery_event_id=event_row.id,
        delivery_plan_version_id=event_row.delivery_plan_version_id, delivery_plan_stop_id=event_row.delivery_plan_stop_id,
        captured_by_user_id=actor.id, proof_type=payload.proof_type, storage_reference=payload.storage_reference,
        content_hash=payload.content_hash, source_system="rider-app", idempotency_key=payload.idempotency_key,
        captured_at=payload.captured_at)
    db.add(proof)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        _db_error(exc)
    return {"id": proof.id, "delivery_task_id": task.id, "plan_version_id": plan.id, "idempotent_replay": False}


@router.put("/rider/tasks/{task_id}/proof-upload", status_code=201)
async def upload_delivery_proof(task_id: str, request: Request,
        idempotency_key: str = Header(min_length=1, max_length=160, alias="Idempotency-Key"),
        proof_type: str = Header(default="photo", alias="X-Proof-Type"),
        captured_at: datetime | None = Header(default=None, alias="X-Captured-At"),
        db: Session = Depends(get_db), actor: User = Depends(require_roles(UserRole.RIDER))):
    rider = db.scalar(select(Rider).where(Rider.user_id == actor.id))
    task = db.get(DeliveryTask, task_id)
    if rider is None or task is None:
        raise HTTPException(status_code=404, detail="Rider or delivery task not found")
    if proof_type not in {"photo", "signature", "recipient_confirmation", "other"}:
        raise HTTPException(status_code=422, detail="Unsupported proof type")
    content_type = request.headers.get("content-type", "").split(";", 1)[0].lower()
    extensions = {"image/jpeg": (".jpg", b"\xff\xd8\xff"), "image/png": (".png", b"\x89PNG\r\n\x1a\n")}
    if content_type not in extensions:
        raise HTTPException(status_code=415, detail="Proof upload must be a JPEG or PNG image")
    limit = get_settings().proof_upload_max_bytes
    chunks = bytearray()
    async for chunk in request.stream():
        if len(chunks) + len(chunk) > limit:
            raise HTTPException(status_code=413, detail=f"Proof image exceeds {limit} bytes")
        chunks.extend(chunk)
    content = bytes(chunks)
    if not content:
        raise HTTPException(status_code=413, detail=f"Proof image must be between 1 byte and {limit} bytes")
    extension, signature = extensions[content_type]
    if not content.startswith(signature):
        raise HTTPException(status_code=415, detail="Image bytes do not match the declared image type")
    if captured_at is not None and captured_at.tzinfo is None:
        raise HTTPException(status_code=422, detail="X-Captured-At must include a timezone")
    digest = sha256(content).hexdigest()
    existing = db.scalar(select(DeliveryProofRecord).where(DeliveryProofRecord.source_system == "rider-app",
        DeliveryProofRecord.idempotency_key == idempotency_key))
    if existing:
        if (existing.delivery_task_id != task.id or existing.captured_by_user_id != actor.id
                or existing.content_hash != digest):
            raise HTTPException(status_code=409, detail="Idempotency key was already used for different proof")
        return {"id": existing.id, "delivery_task_id": task.id, "storage_reference": existing.storage_reference,
                "content_hash": digest, "idempotent_replay": True}
    assigned_event = db.execute(select(DeliveryEvent, DeliveryPlanStop, PlanRiderAssignment).join(
        DeliveryPlanStop, DeliveryPlanStop.id == DeliveryEvent.delivery_plan_stop_id).join(
        PlanRiderAssignment, (PlanRiderAssignment.delivery_run_id == DeliveryPlanStop.delivery_run_id) &
            (PlanRiderAssignment.plan_version_id == DeliveryPlanStop.plan_version_id)).where(
        DeliveryEvent.delivery_task_id == task.id, DeliveryEvent.event_type == "delivered",
        PlanRiderAssignment.rider_id == rider.id)).first()
    if assigned_event is None:
        raise HTTPException(status_code=409, detail="Upload proof after confirming an assigned delivery")
    event_row, stop, _assignment = assigned_event
    filename = f"{uuid4().hex}{extension}"
    storage_dir = Path(get_settings().proof_storage_dir).expanduser().resolve()
    storage_dir.mkdir(parents=True, exist_ok=True)
    file_path = storage_dir / filename
    file_path.write_bytes(content)
    plan_id = event_row.delivery_plan_version_id
    proof = DeliveryProofRecord(delivery_task_id=task.id, delivery_event_id=event_row.id,
        delivery_plan_version_id=plan_id, delivery_plan_stop_id=event_row.delivery_plan_stop_id,
        captured_by_user_id=actor.id, proof_type=proof_type,
        storage_reference=f"local-proof://{filename}", content_hash=digest,
        source_system="rider-app", idempotency_key=idempotency_key,
        captured_at=captured_at or datetime.now(timezone.utc))
    db.add(proof)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        file_path.unlink(missing_ok=True)
        duplicate = db.scalar(select(DeliveryProofRecord).where(
            DeliveryProofRecord.source_system == "rider-app",
            DeliveryProofRecord.idempotency_key == idempotency_key))
        if (duplicate and duplicate.delivery_task_id == task.id
                and duplicate.captured_by_user_id == actor.id and duplicate.content_hash == digest):
            return {"id": duplicate.id, "delivery_task_id": task.id,
                    "storage_reference": duplicate.storage_reference, "content_hash": digest,
                    "idempotent_replay": True}
        _db_error(exc)
    except Exception:
        db.rollback()
        file_path.unlink(missing_ok=True)
        raise
    await manager.publish("proof.uploaded", {"proof_id": proof.id, "delivery_task_id": task.id,
        "order_id": task.order_id, "plan_version_id": plan_id}, rider_ids={rider.id},
        delivery_run_ids={stop.delivery_run_id}, order_ids={task.order_id})
    return {"id": proof.id, "delivery_task_id": task.id, "storage_reference": proof.storage_reference,
            "content_hash": digest, "idempotent_replay": False}


@router.get("/delivery-tasks/{task_id}/proof/{proof_id}/content")
def get_proof_content(task_id: str, proof_id: str, db: Session = Depends(get_db),
                      actor: User = Depends(get_current_user)):
    proof = db.get(DeliveryProofRecord, proof_id)
    task = db.get(DeliveryTask, task_id)
    if proof is None or task is None or proof.delivery_task_id != task.id:
        raise HTTPException(status_code=404, detail="Proof record not found")
    allowed = actor.role in {UserRole.DISPATCHER.value, UserRole.HUB_INSPECTOR.value}
    if actor.role == UserRole.RIDER.value:
        allowed = proof.captured_by_user_id == actor.id
    if actor.role == UserRole.CUSTOMER.value:
        customer = db.scalar(select(Customer).where(Customer.user_id == actor.id))
        order = db.get(Order, task.order_id)
        allowed = bool(customer and order and customer.id == order.customer_id)
    if not allowed:
        raise HTTPException(status_code=403, detail="Proof access denied")
    prefix = "local-proof://"
    if not proof.storage_reference.startswith(prefix):
        raise HTTPException(status_code=404, detail="This proof is stored by an external provider")
    storage_dir = Path(get_settings().proof_storage_dir).expanduser().resolve()
    path = (storage_dir / proof.storage_reference[len(prefix):]).resolve()
    if path.parent != storage_dir or not path.is_file():
        raise HTTPException(status_code=404, detail="Proof file is unavailable")
    media_type = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
    return FileResponse(path, media_type=media_type, filename=path.name)


@router.get("/customer/orders/{order_id}/tracking", response_model=TrackingOut)
def customer_tracking(order_id: str, db: Session = Depends(get_db), actor: User = Depends(require_roles(UserRole.CUSTOMER))):
    customer = db.scalar(select(Customer).where(Customer.user_id == actor.id))
    if customer is None:
        raise HTTPException(status_code=404, detail="Customer profile not found")
    order = db.get(Order, order_id)
    if order is None or order.customer_id != customer.id:
        raise HTTPException(status_code=404, detail="Order not found")
    task = db.scalar(select(DeliveryTask).where(DeliveryTask.order_id == order.id))
    if task is None:
        raise HTTPException(status_code=404, detail="Delivery task not found")
    assignment = db.scalar(select(DeliveryPlanStop, DeliveryRun, PlanRiderAssignment, Rider, User).join(
        DeliveryRun, DeliveryRun.id == DeliveryPlanStop.delivery_run_id).join(
        DeliveryPlanVersion, DeliveryPlanVersion.id == DeliveryPlanStop.plan_version_id).join(
        PlanRiderAssignment, (PlanRiderAssignment.delivery_run_id == DeliveryRun.id) &
            (PlanRiderAssignment.plan_version_id == DeliveryPlanStop.plan_version_id)).join(
        Rider, Rider.id == PlanRiderAssignment.rider_id).join(User, User.id == Rider.user_id).where(
        DeliveryPlanStop.delivery_task_id == task.id, DeliveryPlanVersion.status == "approved"))
    gps = None
    rider_name = None
    if assignment:
        _stop, run, _rider_assignment, rider, user = assignment
        rider_name = user.full_name
        gps = db.scalar(select(GPSPosition).where(GPSPosition.delivery_run_id == run.id,
            GPSPosition.rider_id == rider.id).order_by(GPSPosition.recorded_at.desc()).limit(1))
    now = datetime.now(timezone.utc)
    stale_seconds = get_settings().gps_stale_after_seconds
    settings_row = db.scalar(select(OperationalSetting).where(OperationalSetting.key == "gps_stale_after_seconds"))
    if settings_row:
        try:
            stale_seconds = int(json.loads(settings_row.value_json).get("seconds", stale_seconds))
        except (ValueError, TypeError, AttributeError):
            pass
    if gps:
        recorded_at = gps.recorded_at
        recorded_at_utc = recorded_at.astimezone(timezone.utc) if recorded_at.tzinfo else recorded_at.replace(tzinfo=timezone.utc)
        stale = now - recorded_at_utc > timedelta(seconds=stale_seconds)
    else:
        stale = None
    return TrackingOut(order_id=order.id, delivery_task_id=task.id, status=task.state, rider_name=rider_name,
        latitude=gps.latitude if gps else None, longitude=gps.longitude if gps else None,
        position_recorded_at=gps.recorded_at if gps else None, position_received_at=gps.received_at if gps else None,
        gps_stale=stale, eta=None, is_demo_data=order.is_demo_data)


@router.get("/dispatcher/overview")
def dispatcher_overview(service_date: date | None = None, db: Session = Depends(get_db),
                        _actor: User = Depends(require_roles(*DISPATCH_ROLES))):
    date_filter = service_date.isoformat() if service_date else date.today().isoformat()
    orders = db.scalars(select(Order).where(Order.delivery_date == date_filter)).all()
    runs = db.scalars(select(DeliveryRun).where(DeliveryRun.service_date == (service_date or date.today()))).all()
    exceptions = db.scalars(select(ExceptionRecord).where(ExceptionRecord.status == "open")).all()
    riders = db.scalars(select(Rider).order_by(Rider.availability)).all()
    dark_stores = db.scalars(select(DistributionFacility).where(
        DistributionFacility.facility_type == "dark_store", DistributionFacility.is_active.is_(True))).all()
    return {"service_date": date_filter,
        "orders": {"total": len(orders), "delivered": sum(o.status == "delivered" for o in orders),
                   "exceptions": sum(o.status == "exception" for o in orders)},
        "runs": [{"id": r.id, "route_id": r.route_id, "status": r.status} for r in runs],
        "riders": [{"id": r.id, "user_id": r.user_id, "availability": r.availability} for r in riders],
        "dark_stores": [{"id": f.id, "name": f.name, "facility_code": f.facility_code} for f in dark_stores],
        "open_exceptions": [{"id": e.id, "type": e.exception_type, "summary": e.summary} for e in exceptions]}


@router.get("/delivery-runs")
def list_delivery_runs(service_date: date | None = None, route_id: str | None = None,
                       db: Session = Depends(get_db), _actor: User = Depends(require_roles(*DISPATCH_ROLES))):
    query = select(DeliveryRun).order_by(DeliveryRun.service_date.desc(), DeliveryRun.route_id)
    if service_date:
        query = query.where(DeliveryRun.service_date == service_date)
    if route_id:
        query = query.where(DeliveryRun.route_id == route_id)
    return [{"id": row.id, "route_id": row.route_id, "distribution_centre_id": row.distribution_centre_id,
             "service_date": row.service_date, "status": row.status} for row in db.scalars(query.limit(500))]


@router.get("/plans")
def list_delivery_plans(service_date: date | None = None, db: Session = Depends(get_db),
                        _actor: User = Depends(require_roles(*DISPATCH_ROLES))):
    query = select(DeliveryPlanVersion).order_by(DeliveryPlanVersion.service_date.desc(), DeliveryPlanVersion.version_no.desc())
    if service_date:
        query = query.where(DeliveryPlanVersion.service_date == service_date)
    return [{"id": plan.id, "distribution_centre_id": plan.distribution_centre_id,
        "service_date": plan.service_date, "version_no": plan.version_no, "status": plan.status,
        "evaluation": json.loads(plan.evaluation_snapshot_json or "{}"),
        "stops": [{"id": stop.id, "delivery_task_id": stop.delivery_task_id,
                   "delivery_run_id": stop.delivery_run_id, "sequence_no": stop.sequence_no,
                   "snapshot": json.loads(stop.plan_snapshot_json)} for stop in db.scalars(
            select(DeliveryPlanStop).where(DeliveryPlanStop.plan_version_id == plan.id)
                .order_by(DeliveryPlanStop.delivery_run_id, DeliveryPlanStop.sequence_no))]}
        for plan in db.scalars(query.limit(200))]


@router.get("/dispatcher/positions")
def list_actual_rider_positions(delivery_run_id: str | None = None, db: Session = Depends(get_db),
                                _actor: User = Depends(require_roles(*DISPATCH_ROLES))):
    query = select(GPSPosition, Rider, User).join(Rider, Rider.id == GPSPosition.rider_id).join(
        User, User.id == Rider.user_id).order_by(GPSPosition.recorded_at.desc())
    if delivery_run_id:
        query = query.where(GPSPosition.delivery_run_id == delivery_run_id)
    rows = db.execute(query.limit(1000)).all()
    return [{"rider_id": rider.id, "rider_name": user.full_name, "delivery_run_id": gps.delivery_run_id,
        "latitude": gps.latitude, "longitude": gps.longitude, "accuracy_meters": gps.accuracy_meters,
        "recorded_at": gps.recorded_at, "received_at": gps.received_at, "source": gps.source_system}
        for gps, rider, user in rows]


@router.get("/exceptions")
def list_exceptions(status_filter: str | None = Query(default=None, alias="status"), db: Session = Depends(get_db),
                    _actor: User = Depends(require_roles(*DISPATCH_ROLES))):
    query = select(ExceptionRecord).order_by(ExceptionRecord.created_at.desc())
    if status_filter:
        query = query.where(ExceptionRecord.status == status_filter)
    return [{"id": row.id, "route_id": row.route_id, "order_id": row.order_id,
        "delivery_task_id": row.delivery_task_id, "delivery_run_id": row.delivery_run_id,
        "exception_type": row.exception_type, "status": row.status, "summary": row.summary,
        "created_at": row.created_at, "resolved_at": row.resolved_at} for row in db.scalars(query.limit(500))]
