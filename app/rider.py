from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import get_db, require_roles
from app.config import settings
from app.models import (Address, Customer, DeliverySlot, Order, OrderLine, PlanRoute, PlanStop, PlanVersion,
                        Rider, RiderStopEvent, User, Warehouse)
from app.schemas import RiderStopEventInput

router = APIRouter(prefix="/api/v1/rider", tags=["rider"])
customer_router = APIRouter(prefix="/api/v1/customer", tags=["customer"])


def rider_for_user(db: Session, user: User) -> Rider:
    rider = db.scalar(select(Rider).where(Rider.user_id == user.id, Rider.active.is_(True)))
    if rider is None:
        raise HTTPException(403, "No active rider profile is linked to this account")
    return rider


@router.get("/route")
def assigned_route(delivery_date: date | None = None, db: Session = Depends(get_db),
                   user: User = Depends(require_roles("rider"))):
    rider = rider_for_user(db, user)
    query = (select(PlanRoute, PlanVersion).join(PlanVersion, PlanVersion.id == PlanRoute.plan_version_id)
             .where(PlanRoute.rider_id == rider.id, PlanVersion.status.in_(["approved", "published"])))
    if delivery_date is not None:
        query = query.where(PlanVersion.delivery_date == delivery_date)
    pairs = db.execute(query.order_by(PlanVersion.delivery_date, PlanRoute.departure_local)).all()
    routes = []
    for route, plan in pairs:
        warehouse = db.get(Warehouse, route.warehouse_id)
        slot = db.get(DeliverySlot, route.slot_id)
        stops = []
        for stop in db.scalars(select(PlanStop).where(PlanStop.route_id == route.id).order_by(PlanStop.sequence)):
            order = db.get(Order, stop.order_id)
            address = db.get(Address, order.address_id)
            lines = db.scalars(select(OrderLine).where(OrderLine.order_id == order.id).order_by(OrderLine.id)).all()
            event = db.scalar(select(RiderStopEvent).where(RiderStopEvent.stop_id == stop.id)
                              .order_by(RiderStopEvent.id.desc()).limit(1))
            address_text = order.snapshot_address_text or address.address_text
            stops.append({"stop_id": stop.id, "order_id": order.id, "sequence": stop.sequence,
                "status": order.status, "planned_arrival": stop.planned_arrival,
                "address": address_text, "navigation_url": "https://www.google.com/maps/search/?api=1&query=" + quote(address_text),
                "area": order.snapshot_area_name, "landmark": order.snapshot_landmark,
                "instructions": order.snapshot_instructions, "items": [{"name": line.product_name_snapshot,
                    "quantity": line.quantity, "unit": line.unit_snapshot} for line in lines],
                "outcome": event.outcome if event else None, "note": event.note if event else None})
        routes.append({"route_id": route.id, "delivery_date": plan.delivery_date, "plan_version": plan.version_number,
            "slot": slot.name if slot else "", "warehouse": warehouse.name if warehouse else "",
            "warehouse_address": warehouse.address_label if warehouse else "", "departure": route.departure_local,
            "return": route.return_local, "stops": stops})
    return {"rider": rider.display_name, "timezone": settings.default_timezone, "routes": routes}


@router.post("/stops/{stop_id}/events", status_code=201)
def record_stop_event(stop_id: int, payload: RiderStopEventInput, db: Session = Depends(get_db),
                      user: User = Depends(require_roles("rider"))):
    rider = rider_for_user(db, user)
    existing = db.scalar(select(RiderStopEvent).where(RiderStopEvent.client_event_id == payload.client_event_id))
    if existing:
        if (existing.rider_user_id != user.id or existing.stop_id != stop_id
                or existing.outcome != payload.outcome or existing.note != payload.note):
            raise HTTPException(409, "Event id has already been used")
        return {"id": existing.id, "stop_id": existing.stop_id, "order_id": existing.order_id,
                "outcome": existing.outcome, "idempotent_replay": True}
    stop = db.get(PlanStop, stop_id)
    route = db.get(PlanRoute, stop.route_id) if stop else None
    plan = db.get(PlanVersion, route.plan_version_id) if route else None
    if stop is None or route is None or plan is None or route.rider_id != rider.id or plan.status not in ["approved", "published"]:
        raise HTTPException(404, "Assigned stop not found")
    order = db.scalar(select(Order).where(Order.id == stop.order_id).with_for_update())
    if order.status in ["completed", "failed"]:
        raise HTTPException(409, "This stop already has a terminal delivery status")
    occurred = payload.occurred_at
    if occurred.tzinfo is None:
        raise HTTPException(422, "occurred_at must include a timezone offset")
    if payload.outcome == "failed" and not (payload.note and payload.note.strip()):
        raise HTTPException(422, "A failure note is required when delivery fails")
    event = RiderStopEvent(stop_id=stop.id, order_id=order.id, rider_user_id=user.id,
        client_event_id=payload.client_event_id, outcome=payload.outcome, note=payload.note,
        occurred_at=occurred.astimezone(timezone.utc))
    order.status = "completed" if payload.outcome == "completed" else "failed"
    db.add(event)
    db.commit()
    db.refresh(event)
    return {"id": event.id, "stop_id": event.stop_id, "order_id": event.order_id,
            "outcome": event.outcome, "idempotent_replay": False}


@customer_router.get("/orders")
def customer_orders(delivery_date: date | None = None, db: Session = Depends(get_db),
                    user: User = Depends(require_roles("customer"))):
    customer = db.scalar(select(Customer).where(Customer.user_id == user.id))
    if customer is None:
        raise HTTPException(403, "No customer profile is linked to this account")
    query = select(Order).where(Order.customer_id == customer.id).order_by(Order.delivery_date.desc(), Order.id)
    if delivery_date is not None:
        query = query.where(Order.delivery_date == delivery_date)
    result = []
    for order in db.scalars(query):
        stop = db.scalar(select(PlanStop).join(PlanVersion, PlanVersion.id == PlanStop.plan_version_id).where(
            PlanStop.order_id == order.id, PlanVersion.status.in_(["approved", "published"])).order_by(
                PlanVersion.version_number.desc()).limit(1))
        eta_from = eta_to = None
        if stop and order.status not in {"completed", "failed", "cancelled"}:
            eta_from = stop.planned_arrival - timedelta(minutes=10)
            eta_to = stop.planned_arrival + timedelta(minutes=10)
        slot = db.get(DeliverySlot, order.slot_id)
        lines = db.scalars(select(OrderLine).where(OrderLine.order_id == order.id).order_by(OrderLine.id)).all()
        result.append({"order_id": order.id, "delivery_date": order.delivery_date, "status": order.status,
            "slot": slot.name if slot else "", "eta_from": eta_from, "eta_to": eta_to,
            "eta_note": "Indicative range based on the synthetic demo travel matrix" if eta_from else None,
            "items": [{"name": line.product_name_snapshot, "quantity": line.quantity,
                       "unit": line.unit_snapshot} for line in lines]})
    return {"customer": customer.display_name, "timezone": settings.default_timezone, "orders": result}
