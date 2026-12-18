"""Load, solve, and persist one immutable planning-job result."""
import logging
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth import get_db, require_roles
from app.config import settings
from app.db import SessionLocal
from app.models import (
    Address, Area, AuditEvent, DeliverySlot, InventoryBalance, InventoryReservation, Order,
    OrderLine, PlanRoute, PlanStop, PlanUnassigned, PlanVersion, PlanningJob, Product,
    Rider, RiderAvailability, User, Warehouse, WarehouseArea,
)
from app.planner import (
    OrderDemand, ProductDemand, RiderOption, SlotOption, WarehouseOption,
    optimize_slot, route_local_datetime,
)
from app.schemas import (
    PlanningJobCreate, PlanningJobView, PlanRouteView, PlanStopView, PlanUnassignedView, RiderAbsenceInput,
    RiderOverrideInput, RiderReplanInput,
    PlanVersionView,
)
from app.travel import get_travel_provider

router = APIRouter(prefix="/api/v1/planning", tags=["planning"])

logger = logging.getLogger(__name__)


def _run_one_job(job_id: int) -> None:
    with SessionLocal.begin() as status_db:
        job = status_db.get(PlanningJob, job_id)
        if job is None or job.status != "pending":
            return
        job.status = "running"
        job.started_at = datetime.now(timezone.utc)
    try:
        with SessionLocal.begin() as db:
            job = db.scalar(select(PlanningJob).where(PlanningJob.id == job_id).with_for_update())
            if job is None:
                return
            date = job.delivery_date
            orders = db.scalars(select(Order).where(
                Order.delivery_date == date, Order.status == "locked").order_by(Order.slot_id, Order.id).with_for_update()).all()
            if not orders:
                raise ValueError("No locked orders are available for this delivery date")
            if len(orders) > settings.max_planning_orders:
                raise ValueError(f"Planning limit is {settings.max_planning_orders} orders per job; received {len(orders)}")
            provider = get_travel_provider(job.travel_provider)
            order_ids = [order.id for order in orders]
            order_map = {order.id: order for order in orders}

            all_warehouses = db.scalars(select(Warehouse).where(Warehouse.active.is_(True)).order_by(Warehouse.id)).all()
            warehouse_areas_rows = db.execute(select(WarehouseArea.warehouse_id, WarehouseArea.area_id)).all()
            area_map: dict[int, set[int]] = defaultdict(set)
            for warehouse_id, area_id in warehouse_areas_rows:
                area_map[warehouse_id].add(area_id)
            warehouse_options = [WarehouseOption(w.id, frozenset(area_map.get(w.id, set())), w.loading_capacity_orders)
                                 for w in all_warehouses]
            rider_rows = db.scalars(select(Rider).where(Rider.active.is_(True)).order_by(Rider.id)).all()
            rider_options = [RiderOption(r.id, r.max_weight_grams, r.max_volume_ml) for r in rider_rows]

            slot_ids = {order.slot_id for order in orders}
            slot_rows = db.scalars(select(DeliverySlot).where(DeliverySlot.id.in_(slot_ids))).all()
            slot_by_id = {slot.id: slot for slot in slot_rows}
            weekday = date.weekday()
            availability_rows = db.scalars(select(RiderAvailability).where(
                RiderAvailability.available.is_(True), RiderAvailability.weekday == weekday,
                RiderAvailability.slot_id.in_(slot_ids))).all()
            available_by_slot: dict[int, set[int]] = defaultdict(set)
            for availability in availability_rows:
                available_by_slot[availability.slot_id].add(availability.rider_id)

            # Lock all stock rows for the solve and the subsequent reservation commit.
            inventory_rows = db.scalars(select(InventoryBalance).order_by(
                InventoryBalance.warehouse_id, InventoryBalance.product_id).with_for_update()).all()
            free_stock = {(row.warehouse_id, row.product_id): row.on_hand - row.reserved for row in inventory_rows}
            inventory_by_key = {(row.warehouse_id, row.product_id): row for row in inventory_rows}
            reservation_rows = db.scalars(select(InventoryReservation).where(
                InventoryReservation.status == "reserved", InventoryReservation.order_id.in_(order_ids))).all()
            reserved_by_slot: dict[tuple[int, int, int], int] = defaultdict(int)
            reserved_by_order: dict[int, list[InventoryReservation]] = defaultdict(list)
            for reservation in reservation_rows:
                reserved_by_order[reservation.order_id].append(reservation)
                target = order_map[reservation.order_id]
                reserved_by_slot[(target.slot_id, reservation.warehouse_id, reservation.product_id)] += reservation.quantity

            demands_by_slot: dict[int, list[OrderDemand]] = defaultdict(list)
            invalid_orders: dict[int, tuple[str, str, dict[str, Any]]] = {}
            for order in orders:
                address = db.get(Address, order.address_id)
                area_id = order.snapshot_area_id or (address.area_id if address else None)
                if area_id is None:
                    invalid_orders[order.id] = ("MISSING_ADDRESS_AREA", "Order has no usable delivery area.", {})
                    continue
                lines = db.scalars(select(OrderLine).where(OrderLine.order_id == order.id).order_by(OrderLine.id)).all()
                products: list[ProductDemand] = []
                missing_product = False
                for line in lines:
                    product = db.get(Product, line.product_id) if line.product_id is not None else None
                    if product is None:
                        missing_product = True
                        break
                    products.append(ProductDemand(product.id, line.quantity, product.weight_grams, product.volume_ml))
                if missing_product or not products:
                    invalid_orders[order.id] = ("INVALID_ORDER_LINES", "Order is missing a valid product line.", {})
                    continue
                if order.slot_id not in slot_by_id:
                    invalid_orders[order.id] = ("UNKNOWN_DELIVERY_SLOT", "Order references an unavailable delivery slot.",
                                                {"slot_id": order.slot_id})
                    continue
                assigned_id = order.assigned_warehouse_id
                prior_reservations = reserved_by_order.get(order.id, [])
                if prior_reservations:
                    if assigned_id is None or any(row.warehouse_id != assigned_id for row in prior_reservations):
                        invalid_orders[order.id] = ("RESERVATION_MISMATCH", "Existing stock reservation does not match the order warehouse assignment.", {})
                        continue
                    existing_quantities = defaultdict(int)
                    for row in prior_reservations:
                        existing_quantities[row.product_id] += row.quantity
                    if any(existing_quantities.get(p.product_id, 0) != p.quantity for p in products):
                        invalid_orders[order.id] = ("RESERVATION_MISMATCH", "Existing stock reservation quantities do not match the locked order lines.", {})
                        continue
                demands_by_slot[order.slot_id].append(OrderDemand(
                    order_id=order.id, slot_id=order.slot_id, area_id=area_id,
                    fixed_warehouse_id=assigned_id, products=tuple(products)))

            routes = []
            unassigned = dict(invalid_orders)
            rider_ready_minute: dict[int, int] = {}
            for slot_id in sorted(slot_ids, key=lambda sid: (slot_by_id[sid].start_local, sid) if sid in slot_by_id else (datetime.max.time(), sid)):
                slot_row = slot_by_id.get(slot_id)
                if slot_row is None:
                    continue
                start_minute = slot_row.start_local.hour * 60 + slot_row.start_local.minute
                end_minute = slot_row.end_local.hour * 60 + slot_row.end_local.minute
                slot = SlotOption(slot_row.id, slot_row.name, start_minute, end_minute)
                slot_demands = demands_by_slot.get(slot_id, [])
                current_stock = dict(free_stock)
                for (reserved_slot, warehouse_id, product_id), quantity in reserved_by_slot.items():
                    if reserved_slot == slot_id:
                        key = (warehouse_id, product_id)
                        current_stock[key] = current_stock.get(key, 0) + quantity
                result_routes, result_unassigned = optimize_slot(
                    delivery_date=date, slot=slot, orders=slot_demands,
                    warehouses=warehouse_options, riders=rider_options,
                    available_rider_ids=available_by_slot.get(slot_id, set()),
                    rider_ready_minute=rider_ready_minute, stock_limits=current_stock,
                    provider=provider)
                routes.extend(result_routes)
                unassigned.update(result_unassigned)
                for route in result_routes:
                    rider_ready_minute[route.rider_id] = route.return_minute + settings.rider_turnaround_minutes
                    for stop in route.stops:
                        order = order_map[stop.order_id]
                        has_reservation = bool(reserved_by_order.get(order.id))
                        if has_reservation:
                            continue
                        for product_id, quantity in next(d for d in slot_demands if d.order_id == order.id).product_quantities.items():
                            free_stock[(route.warehouse_id, product_id)] = free_stock.get((route.warehouse_id, product_id), 0) - quantity

            assigned_order_ids = {stop.order_id for route in routes for stop in route.stops}
            for order in orders:
                if order.id not in assigned_order_ids and order.id not in unassigned:
                    unassigned[order.id] = ("NOT_ROUTED", "Order was not included in a feasible route.", {})

            previous_version = db.scalar(select(func.max(PlanVersion.version_number)).where(PlanVersion.delivery_date == date)) or 0
            if not assigned_order_ids:
                solver_status = "NO_FEASIBLE_ROUTES"
            elif unassigned:
                solver_status = "FEASIBLE_WITH_UNASSIGNED_NOT_PROVEN_OPTIMAL"
            else:
                solver_status = "FEASIBLE_NOT_PROVEN_OPTIMAL"
            plan = PlanVersion(
                planning_job_id=job.id, delivery_date=date, version_number=previous_version + 1,
                status="draft", solver_status=solver_status,
                travel_provider=provider.name, distance_unit=provider.distance_unit,
                total_distance_units=sum(route.total_distance_units for route in routes),
                total_route_minutes=sum(route.return_minute - route.departure_minute for route in routes),
                total_orders=len(orders), assigned_orders=len(assigned_order_ids), unassigned_orders=len(orders) - len(assigned_order_ids))
            db.add(plan)
            db.flush()

            order_demand_by_id = {d.order_id: d for slot_orders in demands_by_slot.values() for d in slot_orders}
            for route_result in routes:
                route_row = PlanRoute(
                    plan_version_id=plan.id, warehouse_id=route_result.warehouse_id, slot_id=route_result.slot_id,
                    rider_id=route_result.rider_id,
                    departure_local=route_local_datetime(date, route_result.departure_minute),
                    return_local=route_local_datetime(date, route_result.return_minute),
                    total_distance_units=route_result.total_distance_units,
                    route_duration_minutes=route_result.return_minute - route_result.departure_minute,
                    stop_count=route_result.stop_count, total_weight_grams=route_result.total_weight_grams,
                    total_volume_ml=route_result.total_volume_ml)
                db.add(route_row)
                db.flush()
                for stop in route_result.stops:
                    demand = order_demand_by_id[stop.order_id]
                    order = order_map[stop.order_id]
                    db.add(PlanStop(
                        plan_version_id=plan.id, route_id=route_row.id, order_id=stop.order_id,
                        sequence=stop.sequence, planned_arrival=route_local_datetime(date, stop.arrival_minute),
                        travel_from_previous_minutes=stop.travel_from_previous_minutes,
                        distance_from_previous_units=stop.distance_from_previous_units,
                        weight_grams=demand.weight_grams, volume_ml=demand.volume_ml))
                    order.assigned_warehouse_id = route_result.warehouse_id
                    order.status = "planned"
                    if not reserved_by_order.get(order.id):
                        for product_id, quantity in demand.product_quantities.items():
                            balance = inventory_by_key.get((route_result.warehouse_id, product_id))
                            if balance is None or balance.on_hand - balance.reserved < quantity:
                                raise ValueError(f"Inventory changed while planning order {order.id}; retry planning")
                            balance.reserved += quantity
                            reservation = InventoryReservation(order_id=order.id, warehouse_id=route_result.warehouse_id,
                                                               product_id=product_id, quantity=quantity, status="reserved")
                            db.add(reservation)
                            reserved_by_order[order.id].append(reservation)
                audit = AuditEvent(actor_user_id=job.requested_by_user_id, action="planning.route_created",
                                   object_type="plan_route", object_id=str(route_row.id),
                                   details={"plan_version_id": plan.id, "rider_id": route_row.rider_id,
                                            "warehouse_id": route_row.warehouse_id, "stop_count": route_row.stop_count})
                db.add(audit)
            for order_id, (reason_code, explanation, details) in unassigned.items():
                db.add(PlanUnassigned(plan_version_id=plan.id, order_id=order_id,
                                      reason_code=reason_code, explanation=explanation, details=details))
            job.status = "succeeded"
            job.result_plan_version_id = plan.id
            job.completed_at = datetime.now(timezone.utc)
            db.add(AuditEvent(actor_user_id=job.requested_by_user_id, action="planning.completed",
                              object_type="plan_version", object_id=str(plan.id),
                              details={"assigned": plan.assigned_orders, "unassigned": plan.unassigned_orders,
                                       "travel_provider": plan.travel_provider}))
    except Exception as exc:  # noqa: BLE001 - persist a failed job and a safe, bounded error summary.
        logger.exception("Planning job %s failed", job_id)
        with SessionLocal.begin() as failed_db:
            failed = failed_db.get(PlanningJob, job_id)
            if failed is not None:
                failed.status = "failed"
                failed.error_detail = str(exc)[:1000]
                failed.completed_at = datetime.now(timezone.utc)


def _planning_job_view(db: Session, job: PlanningJob) -> PlanningJobView:
    return PlanningJobView(id=job.id, delivery_date=job.delivery_date, status=job.status,
                           travel_provider=job.travel_provider, result_plan_version_id=job.result_plan_version_id,
                           error_detail=job.error_detail, created_at=job.created_at,
                           started_at=job.started_at, completed_at=job.completed_at)


def create_planning_job(payload: PlanningJobCreate, background: BackgroundTasks,
                        db: Session, actor: User) -> PlanningJobView:
    active = db.scalar(select(PlanningJob.id).where(
        PlanningJob.delivery_date == payload.delivery_date,
        PlanningJob.status.in_(["pending", "running"])))
    if active is not None:
        raise HTTPException(409, "A planning job for this delivery date is already running")
    if payload.delivery_date < datetime.now(ZoneInfo(settings.default_timezone)).date():
        raise HTTPException(422, "delivery_date must not be in the past")
    if settings.travel_provider_name != "synthetic_test_matrix_v1":
        raise HTTPException(503, f"Configured travel provider is unavailable: {settings.travel_provider_name}")
    job = PlanningJob(delivery_date=payload.delivery_date, requested_by_user_id=actor.id,
                      status="pending", travel_provider=settings.travel_provider_name)
    db.add(job)
    db.commit()
    db.refresh(job)
    background.add_task(_run_one_job, job.id)
    return _planning_job_view(db, job)


@router.post("/jobs", response_model=PlanningJobView, status_code=202)
def request_plan(payload: PlanningJobCreate, background: BackgroundTasks,
                 db: Session = Depends(get_db), actor: User = Depends(require_roles("dispatcher"))):
    return create_planning_job(payload, background, db, actor)


@router.get("/jobs/{job_id}", response_model=PlanningJobView)
def planning_job_status(job_id: int, db: Session = Depends(get_db),
                        _: User = Depends(require_roles("dispatcher"))):
    job = db.get(PlanningJob, job_id)
    if job is None:
        raise HTTPException(404, "Planning job not found")
    return _planning_job_view(db, job)


@router.get("/plans/{plan_version_id}", response_model=PlanVersionView)
def plan_version_detail(plan_version_id: int, db: Session = Depends(get_db),
                        _: User = Depends(require_roles("dispatcher"))):
    return get_plan_detail(db, plan_version_id)


@router.get("/plans", response_model=list[PlanVersionView])
def list_plan_versions(delivery_date: date | None = Query(default=None), db: Session = Depends(get_db),
                       _: User = Depends(require_roles("dispatcher"))):
    query = select(PlanVersion).order_by(PlanVersion.delivery_date.desc(), PlanVersion.version_number.desc())
    if delivery_date is not None:
        query = query.where(PlanVersion.delivery_date == delivery_date)
    plans = db.scalars(query).all()
    return [get_plan_detail(db, plan.id) for plan in plans]


@router.post("/plans/{plan_version_id}/approve", response_model=PlanVersionView)
def approve_plan(plan_version_id: int, db: Session = Depends(get_db),
                 actor: User = Depends(require_roles("dispatcher"))):
    plan = db.scalar(select(PlanVersion).where(PlanVersion.id == plan_version_id).with_for_update())
    if plan is None:
        raise HTTPException(404, "Plan version not found")
    if plan.status == "approved":
        return get_plan_detail(db, plan.id)
    if plan.status != "draft":
        raise HTTPException(409, f"Only draft plans can be approved (current status: {plan.status})")
    if plan.unassigned_orders:
        raise HTTPException(409, "Resolve all unassigned orders before approving this plan")
    if plan.assigned_orders == 0 or plan.assigned_orders != plan.total_orders:
        raise HTTPException(409, "Plan has no complete, assigned route set")
    plan.status = "approved"
    previous_approved = db.scalars(select(PlanVersion).where(
        PlanVersion.delivery_date == plan.delivery_date, PlanVersion.id != plan.id,
        PlanVersion.status.in_(["approved", "published"])).with_for_update()).all()
    for previous in previous_approved:
        previous.status = "superseded"
    db.add(AuditEvent(actor_user_id=actor.id, action="planning.approved", object_type="plan_version",
                      object_id=str(plan.id), details={"version_number": plan.version_number}))
    db.commit()
    return get_plan_detail(db, plan.id)


@router.post("/routes/{route_id}/replan", response_model=PlanVersionView, status_code=201)
def create_replacement_plan(route_id: int, payload: RiderReplanInput, db: Session = Depends(get_db),
                            actor: User = Depends(require_roles("dispatcher"))):
    source_route = db.get(PlanRoute, route_id)
    source_plan = db.get(PlanVersion, source_route.plan_version_id) if source_route else None
    if source_route is None or source_plan is None:
        raise HTTPException(404, "Plan route not found")
    if source_plan.status not in {"approved", "published"}:
        raise HTTPException(409, "Replacement planning requires an approved plan")
    replacement = db.get(Rider, payload.replacement_rider_id)
    if replacement is None or not replacement.active or replacement.id == source_route.rider_id:
        raise HTTPException(422, "Choose a different active rider")
    if source_route.total_weight_grams > replacement.max_weight_grams or source_route.total_volume_ml > replacement.max_volume_ml:
        raise HTTPException(409, "Replacement rider capacity is below the route load")
    if db.scalar(select(RiderAvailability.id).where(
        RiderAvailability.rider_id == replacement.id, RiderAvailability.slot_id == source_route.slot_id,
        RiderAvailability.weekday == source_plan.delivery_date.weekday(), RiderAvailability.available.is_(True))) is None:
        raise HTTPException(409, "Replacement rider is not available for this slot")
    source_routes = db.scalars(select(PlanRoute).where(PlanRoute.plan_version_id == source_plan.id)).all()
    turnaround = timedelta(minutes=settings.rider_turnaround_minutes)
    for other in source_routes:
        if other.id == source_route.id or other.rider_id != replacement.id:
            continue
        if other.slot_id == source_route.slot_id:
            raise HTTPException(409, "Replacement rider already has a route in this delivery slot")
        if not (source_route.return_local + turnaround <= other.departure_local
                or other.return_local + turnaround <= source_route.departure_local):
            raise HTTPException(409, "Replacement rider has another route that overlaps or lacks turnaround time")
    version_number = (db.scalar(select(func.max(PlanVersion.version_number)).where(
        PlanVersion.delivery_date == source_plan.delivery_date)) or source_plan.version_number) + 1
    job = PlanningJob(delivery_date=source_plan.delivery_date, requested_by_user_id=actor.id,
        status="succeeded", travel_provider=source_plan.travel_provider,
        started_at=datetime.now(timezone.utc), completed_at=datetime.now(timezone.utc))
    db.add(job)
    db.flush()
    plan = PlanVersion(planning_job_id=job.id, delivery_date=source_plan.delivery_date,
        version_number=version_number, status="draft", solver_status="MANUAL_RIDER_REASSIGNMENT",
        travel_provider=source_plan.travel_provider, distance_unit=source_plan.distance_unit,
        total_distance_units=source_plan.total_distance_units, total_route_minutes=source_plan.total_route_minutes,
        total_orders=source_plan.total_orders, assigned_orders=source_plan.assigned_orders,
        unassigned_orders=source_plan.unassigned_orders)
    db.add(plan)
    db.flush()
    for old_route in source_routes:
        new_route = PlanRoute(plan_version_id=plan.id, warehouse_id=old_route.warehouse_id,
            slot_id=old_route.slot_id, rider_id=(replacement.id if old_route.id == source_route.id else old_route.rider_id),
            departure_local=old_route.departure_local, return_local=old_route.return_local,
            total_distance_units=old_route.total_distance_units, route_duration_minutes=old_route.route_duration_minutes,
            stop_count=old_route.stop_count, total_weight_grams=old_route.total_weight_grams,
            total_volume_ml=old_route.total_volume_ml)
        db.add(new_route)
        db.flush()
        for old_stop in db.scalars(select(PlanStop).where(PlanStop.route_id == old_route.id).order_by(PlanStop.sequence)):
            db.add(PlanStop(plan_version_id=plan.id, route_id=new_route.id, order_id=old_stop.order_id,
                sequence=old_stop.sequence, planned_arrival=old_stop.planned_arrival,
                travel_from_previous_minutes=old_stop.travel_from_previous_minutes,
                distance_from_previous_units=old_stop.distance_from_previous_units,
                weight_grams=old_stop.weight_grams, volume_ml=old_stop.volume_ml))
    for old in db.scalars(select(PlanUnassigned).where(PlanUnassigned.plan_version_id == source_plan.id)):
        db.add(PlanUnassigned(plan_version_id=plan.id, order_id=old.order_id,
            reason_code=old.reason_code, explanation=old.explanation, details=old.details))
    job.result_plan_version_id = plan.id
    db.add(AuditEvent(actor_user_id=actor.id, action="planning.replacement_version_created",
        object_type="plan_version", object_id=str(plan.id), details={
        "source_plan_version_id": source_plan.id, "source_route_id": route_id,
        "absent_rider_id": source_route.rider_id, "replacement_rider_id": replacement.id,
        "completed_order_ids": [row.order_id for row in db.scalars(select(PlanStop).where(
            PlanStop.route_id == source_route.id)) if (db.get(Order, row.order_id) and db.get(Order, row.order_id).status == "completed")],
        "reason": payload.reason}))
    db.commit()
    return get_plan_detail(db, plan.id)


@router.post("/routes/{route_id}/rider-override", response_model=PlanVersionView)
def override_route_rider(route_id: int, payload: RiderOverrideInput, db: Session = Depends(get_db),
                         actor: User = Depends(require_roles("dispatcher"))):
    route = db.scalar(select(PlanRoute).where(PlanRoute.id == route_id).with_for_update())
    if route is None:
        raise HTTPException(404, "Plan route not found")
    plan = db.get(PlanVersion, route.plan_version_id)
    if plan is None:
        raise HTTPException(404, "Plan version not found")
    if plan.status != "draft":
        raise HTTPException(409, "Manual rider overrides are only allowed on draft plans")
    rider = db.get(Rider, payload.rider_id)
    if rider is None or not rider.active:
        raise HTTPException(422, "Replacement rider must exist and be active")
    if route.rider_id == rider.id:
        return get_plan_detail(db, plan.id)
    if route.total_weight_grams > rider.max_weight_grams or route.total_volume_ml > rider.max_volume_ml:
        raise HTTPException(409, "Replacement rider capacity is below the route load")
    if db.scalar(select(RiderAvailability.id).where(
        RiderAvailability.rider_id == rider.id, RiderAvailability.slot_id == route.slot_id,
        RiderAvailability.weekday == plan.delivery_date.weekday(), RiderAvailability.available.is_(True))) is None:
        raise HTTPException(409, "Replacement rider is not registered and available for this slot")
    other_routes = db.scalars(select(PlanRoute).where(
        PlanRoute.plan_version_id == plan.id, PlanRoute.rider_id == rider.id,
        PlanRoute.id != route.id)).all()
    turnaround = timedelta(minutes=settings.rider_turnaround_minutes)
    for other in other_routes:
        if other.slot_id == route.slot_id:
            raise HTTPException(409, "Replacement rider already has a route in this delivery slot")
        if not (route.return_local + turnaround <= other.departure_local
                or other.return_local + turnaround <= route.departure_local):
            raise HTTPException(409, "Replacement rider has another route that overlaps or lacks turnaround time")
    previous_rider_id = route.rider_id
    route.rider_id = rider.id
    db.add(AuditEvent(actor_user_id=actor.id, action="planning.rider_overridden", object_type="plan_route",
                      object_id=str(route.id), details={"plan_version_id": plan.id,
                                                       "previous_rider_id": previous_rider_id,
                                                       "rider_id": rider.id, "reason": payload.reason}))
    db.commit()
    return get_plan_detail(db, plan.id)


@router.post("/routes/{route_id}/absence-impact")
def report_rider_absence(route_id: int, payload: RiderAbsenceInput, db: Session = Depends(get_db),
                         actor: User = Depends(require_roles("dispatcher"))):
    route = db.get(PlanRoute, route_id)
    if route is None:
        raise HTTPException(404, "Plan route not found")
    plan = db.get(PlanVersion, route.plan_version_id)
    if plan is None or plan.status not in {"approved", "published"}:
        raise HTTPException(409, "Rider absence analysis requires an approved plan")
    rider = db.get(Rider, route.rider_id)
    stops = db.scalars(select(PlanStop).where(PlanStop.route_id == route.id).order_by(PlanStop.sequence)).all()
    completed = []
    affected = []
    for stop in stops:
        order = db.get(Order, stop.order_id)
        row = {"stop_id": stop.id, "order_id": stop.order_id, "sequence": stop.sequence,
               "status": order.status if order else "unknown"}
        (completed if order and order.status == "completed" else affected).append(row)
    db.add(AuditEvent(actor_user_id=actor.id, action="planning.rider_absence_reported",
        object_type="plan_route", object_id=str(route.id), details={"plan_version_id": plan.id,
        "rider_id": route.rider_id, "reason": payload.reason,
        "completed_order_ids": [row["order_id"] for row in completed],
        "affected_order_ids": [row["order_id"] for row in affected]}))
    db.commit()
    return {"route_id": route.id, "plan_version_id": plan.id,
        "rider": rider.display_name if rider else "", "reason": payload.reason,
        "completed_stops_preserved": completed, "stops_requiring_replan": affected,
        "replan_created": False}


def get_plan_detail(db: Session, plan_id: int) -> PlanVersionView:
    plan = db.get(PlanVersion, plan_id)
    if plan is None:
        raise HTTPException(404, "Plan version not found")
    routes = []
    route_rows = db.scalars(select(PlanRoute).where(PlanRoute.plan_version_id == plan.id).order_by(PlanRoute.slot_id, PlanRoute.id)).all()
    for route in route_rows:
        warehouse = db.get(Warehouse, route.warehouse_id)
        rider = db.get(Rider, route.rider_id)
        slot = db.get(DeliverySlot, route.slot_id)
        stops = []
        for stop in db.scalars(select(PlanStop).where(PlanStop.route_id == route.id).order_by(PlanStop.sequence)):
            order = db.get(Order, stop.order_id)
            address = db.get(Address, order.address_id) if order else None
            lines = db.scalars(select(OrderLine).where(OrderLine.order_id == stop.order_id).order_by(OrderLine.id)).all()
            stops.append(PlanStopView(
                order_id=stop.order_id, sequence=stop.sequence, planned_arrival=stop.planned_arrival,
                address=order.snapshot_address_text or address.address_text,
                area=order.snapshot_area_name, landmark=order.snapshot_landmark,
                travel_from_previous_minutes=stop.travel_from_previous_minutes,
                distance_from_previous_units=stop.distance_from_previous_units,
                items=[{"name": line.product_name_snapshot, "quantity": line.quantity, "unit": line.unit_snapshot} for line in lines]))
        routes.append(PlanRouteView(
            id=route.id, warehouse_id=route.warehouse_id, warehouse_name=warehouse.name if warehouse else "",
            rider_id=route.rider_id, rider_name=rider.display_name if rider else "", slot_id=route.slot_id,
            slot_name=slot.name if slot else "", departure_local=route.departure_local, return_local=route.return_local,
            total_distance_units=route.total_distance_units, route_duration_minutes=route.route_duration_minutes,
            stop_count=route.stop_count, total_weight_grams=route.total_weight_grams,
            total_volume_ml=route.total_volume_ml, stops=stops))
    unassigned = [PlanUnassignedView(order_id=row.order_id, reason_code=row.reason_code,
                                     explanation=row.explanation, details=row.details)
                  for row in db.scalars(select(PlanUnassigned).where(PlanUnassigned.plan_version_id == plan.id).order_by(PlanUnassigned.order_id))]
    return PlanVersionView(
        id=plan.id, delivery_date=plan.delivery_date, version_number=plan.version_number, status=plan.status,
        solver_status=plan.solver_status, travel_provider=plan.travel_provider, distance_unit=plan.distance_unit,
        total_distance_units=plan.total_distance_units, total_route_minutes=plan.total_route_minutes,
        total_orders=plan.total_orders, assigned_orders=plan.assigned_orders,
        unassigned_orders=plan.unassigned_orders, routes=routes, unassigned=unassigned)
