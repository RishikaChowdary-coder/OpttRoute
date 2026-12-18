from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import get_db, require_roles
from app.config import settings
from app.models import (
    Address, Area, AuditEvent, Customer, DeliverySlot, InventoryBalance, InventoryReservation,
    Order, OrderLine, Product, Rider, RiderAvailability, Subscription, SubscriptionLine,
    User, Warehouse, WarehouseArea,
)
from app.schemas import (
    AddressCreate, AreaCreate, AreaView, AvailabilityInput, CustomerCreate,
    InventoryUpdate, InventoryView, OrderGenerateResult, OrderLineView, OrderLockBatchResult, OrderView,
    ProductCreate, ProductView, RiderAvailabilitySet, RiderCreate, RiderView,
    SlotCreate, SlotView, SubscriptionActiveUpdate, SubscriptionCreate, SubscriptionView, WarehouseAssignmentInput,
    WarehouseAssignmentView, WarehouseCreate, WarehouseView,
)

router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_roles("dispatcher"))])


def audit(db: Session, actor: User, action: str, object_type: str, object_id: int | str, details: dict) -> None:
    db.add(AuditEvent(actor_user_id=actor.id, action=action, object_type=object_type, object_id=str(object_id), details=details))


def order_to_view(db: Session, order: Order) -> OrderView:
    address = db.get(Address, order.address_id)
    area = db.get(Area, address.area_id) if address else None
    lines = db.scalars(select(OrderLine).where(OrderLine.order_id == order.id).order_by(OrderLine.id)).all()
    return OrderView(
        id=order.id,
        source_subscription_id=order.source_subscription_id,
        customer_id=order.customer_id,
        address_id=order.address_id,
        delivery_date=order.delivery_date,
        slot_id=order.slot_id,
        status=order.status,
        locked_at=order.locked_at,
        assigned_warehouse_id=order.assigned_warehouse_id,
        address_text=order.snapshot_address_text or (address.address_text if address else ""),
        area_name=order.snapshot_area_name or (area.name if area else None),
        landmark=order.snapshot_landmark if order.locked_at else (address.landmark if address else None),
        instructions=order.snapshot_instructions if order.locked_at else (address.instructions if address else None),
        unattended_allowed=order.snapshot_unattended_allowed if order.locked_at else (address.unattended_allowed if address else None),
        lines=[OrderLineView(product_id=x.product_id, product_name=x.product_name_snapshot, quantity=x.quantity, unit=x.unit_snapshot) for x in lines],
    )


@router.get("/areas", response_model=list[AreaView], tags=["operations"])
def list_areas(db: Session = Depends(get_db)):
    return db.scalars(select(Area).order_by(Area.name)).all()


@router.post("/areas", response_model=AreaView, status_code=201, tags=["operations"])
def create_area(payload: AreaCreate, db: Session = Depends(get_db), actor: User = Depends(require_roles("dispatcher"))):
    if db.scalar(select(Area.id).where(Area.name == payload.name)):
        raise HTTPException(409, "Area name already exists")
    area = Area(**payload.model_dump())
    db.add(area)
    db.flush()
    audit(db, actor, "area.created", "area", area.id, {"name": area.name})
    db.commit()
    db.refresh(area)
    return area


@router.get("/warehouses", response_model=list[WarehouseView], tags=["operations"])
def list_warehouses(db: Session = Depends(get_db)):
    out = []
    for warehouse in db.scalars(select(Warehouse).order_by(Warehouse.name)):
        area_ids = db.scalars(select(WarehouseArea.area_id).where(WarehouseArea.warehouse_id == warehouse.id)).all()
        out.append(WarehouseView(id=warehouse.id, name=warehouse.name, address_label=warehouse.address_label,
                                 active=warehouse.active, loading_capacity_orders=warehouse.loading_capacity_orders,
                                 area_ids=list(area_ids)))
    return out


@router.post("/warehouses", response_model=WarehouseView, status_code=201, tags=["operations"])
def create_warehouse(payload: WarehouseCreate, db: Session = Depends(get_db), actor: User = Depends(require_roles("dispatcher"))):
    if db.scalar(select(Warehouse.id).where(Warehouse.name == payload.name)):
        raise HTTPException(409, "Warehouse name already exists")
    areas = db.scalars(select(Area).where(Area.id.in_(payload.area_ids), Area.active.is_(True))).all()
    if len(areas) != len(payload.area_ids):
        raise HTTPException(422, "Every area_id must reference an active area")
    warehouse = Warehouse(name=payload.name, address_label=payload.address_label,
                          loading_capacity_orders=payload.loading_capacity_orders)
    db.add(warehouse)
    db.flush()
    db.add_all([WarehouseArea(warehouse_id=warehouse.id, area_id=area_id) for area_id in payload.area_ids])
    audit(db, actor, "warehouse.created", "warehouse", warehouse.id, {"area_ids": payload.area_ids})
    db.commit()
    return WarehouseView(id=warehouse.id, name=warehouse.name, address_label=warehouse.address_label,
                         active=warehouse.active, loading_capacity_orders=warehouse.loading_capacity_orders,
                         area_ids=payload.area_ids)


@router.get("/products", response_model=list[ProductView], tags=["operations"])
def list_products(db: Session = Depends(get_db)):
    return db.scalars(select(Product).order_by(Product.name)).all()


@router.post("/products", response_model=ProductView, status_code=201, tags=["operations"])
def create_product(payload: ProductCreate, db: Session = Depends(get_db), actor: User = Depends(require_roles("dispatcher"))):
    if db.scalar(select(Product.id).where(Product.sku == payload.sku)):
        raise HTTPException(409, "SKU already exists")
    product = Product(**payload.model_dump())
    db.add(product)
    db.flush()
    audit(db, actor, "product.created", "product", product.id, {"sku": product.sku})
    db.commit()
    db.refresh(product)
    return product


@router.get("/inventory", response_model=list[InventoryView], tags=["inventory"])
def list_inventory(warehouse_id: int | None = None, db: Session = Depends(get_db)):
    query = select(InventoryBalance)
    if warehouse_id is not None:
        query = query.where(InventoryBalance.warehouse_id == warehouse_id)
    return [InventoryView(warehouse_id=row.warehouse_id, product_id=row.product_id, on_hand=row.on_hand,
                          reserved=row.reserved, available=row.on_hand - row.reserved)
            for row in db.scalars(query.order_by(InventoryBalance.warehouse_id, InventoryBalance.product_id))]


@router.put("/inventory/{warehouse_id}/{product_id}", response_model=InventoryView, tags=["inventory"])
def set_inventory(warehouse_id: int, product_id: int, payload: InventoryUpdate,
                  db: Session = Depends(get_db), actor: User = Depends(require_roles("dispatcher"))):
    if db.get(Warehouse, warehouse_id) is None or db.get(Product, product_id) is None:
        raise HTTPException(404, "Warehouse or product not found")
    row = db.scalar(select(InventoryBalance).where(InventoryBalance.warehouse_id == warehouse_id,
                                                   InventoryBalance.product_id == product_id).with_for_update())
    if row is None:
        row = InventoryBalance(warehouse_id=warehouse_id, product_id=product_id, on_hand=payload.on_hand, reserved=0)
        db.add(row)
    else:
        if payload.on_hand < row.reserved:
            raise HTTPException(409, f"on_hand cannot be below reserved quantity ({row.reserved})")
        row.on_hand = payload.on_hand
    audit(db, actor, "inventory.on_hand_set", "inventory_balance", f"{warehouse_id}:{product_id}",
          {"on_hand": payload.on_hand})
    db.commit()
    return InventoryView(warehouse_id=warehouse_id, product_id=product_id, on_hand=row.on_hand,
                         reserved=row.reserved, available=row.on_hand - row.reserved)


@router.post("/customers", status_code=201, tags=["customers"])
def create_customer(payload: CustomerCreate, db: Session = Depends(get_db), actor: User = Depends(require_roles("dispatcher"))):
    customer = Customer(**payload.model_dump())
    db.add(customer)
    db.flush()
    audit(db, actor, "customer.created", "customer", customer.id, {})
    db.commit()
    return {"id": customer.id, "display_name": customer.display_name, "phone": customer.phone}


@router.get("/customers", tags=["customers"])
def list_customers(db: Session = Depends(get_db)):
    return [{"id": row.id, "display_name": row.display_name, "phone": row.phone}
            for row in db.scalars(select(Customer).order_by(Customer.id))]


@router.post("/customers/{customer_id}/addresses", status_code=201, tags=["customers"])
def create_address(customer_id: int, payload: AddressCreate, db: Session = Depends(get_db), actor: User = Depends(require_roles("dispatcher"))):
    if db.get(Customer, customer_id) is None:
        raise HTTPException(404, "Customer not found")
    if db.get(Area, payload.area_id) is None:
        raise HTTPException(404, "Area not found")
    address = Address(customer_id=customer_id, **payload.model_dump())
    db.add(address)
    db.flush()
    audit(db, actor, "address.created", "address", address.id, {"customer_id": customer_id})
    db.commit()
    return {"id": address.id, "customer_id": customer_id, **payload.model_dump()}


@router.get("/customers/{customer_id}/addresses", tags=["customers"])
def list_customer_addresses(customer_id: int, db: Session = Depends(get_db)):
    if db.get(Customer, customer_id) is None:
        raise HTTPException(404, "Customer not found")
    rows = db.scalars(select(Address).where(Address.customer_id == customer_id).order_by(Address.id))
    return [{"id": row.id, "customer_id": row.customer_id, "area_id": row.area_id, "label": row.label,
             "address_text": row.address_text, "landmark": row.landmark, "instructions": row.instructions,
             "unattended_allowed": row.unattended_allowed} for row in rows]


@router.get("/delivery-slots", response_model=list[SlotView], tags=["operations"])
def list_slots(db: Session = Depends(get_db)):
    return db.scalars(select(DeliverySlot).order_by(DeliverySlot.start_local)).all()


@router.post("/delivery-slots", response_model=SlotView, status_code=201, tags=["operations"])
def create_slot(payload: SlotCreate, db: Session = Depends(get_db), actor: User = Depends(require_roles("dispatcher"))):
    if db.scalar(select(DeliverySlot.id).where(DeliverySlot.name == payload.name)):
        raise HTTPException(409, "Slot name already exists")
    slot = DeliverySlot(**payload.model_dump())
    db.add(slot)
    db.flush()
    audit(db, actor, "delivery_slot.created", "delivery_slot", slot.id, {})
    db.commit()
    db.refresh(slot)
    return slot


@router.post("/riders", response_model=RiderView, status_code=201, tags=["riders"])
def create_rider(payload: RiderCreate, db: Session = Depends(get_db), actor: User = Depends(require_roles("dispatcher"))):
    rider = Rider(**payload.model_dump())
    db.add(rider)
    db.flush()
    audit(db, actor, "rider.created", "rider", rider.id, {})
    db.commit()
    return RiderView(id=rider.id, display_name=rider.display_name, max_weight_grams=rider.max_weight_grams,
                     max_volume_ml=rider.max_volume_ml, active=rider.active, availability=[])


@router.put("/riders/{rider_id}/availability", response_model=RiderView, tags=["riders"])
def set_rider_availability(rider_id: int, payload: RiderAvailabilitySet, db: Session = Depends(get_db),
                           actor: User = Depends(require_roles("dispatcher"))):
    rider = db.get(Rider, rider_id)
    if rider is None:
        raise HTTPException(404, "Rider not found")
    slot_ids = {row.slot_id for row in payload.availability}
    if slot_ids and len(db.scalars(select(DeliverySlot.id).where(DeliverySlot.id.in_(slot_ids))).all()) != len(slot_ids):
        raise HTTPException(422, "Every slot_id must reference a delivery slot")
    db.query(RiderAvailability).filter(RiderAvailability.rider_id == rider_id).delete(synchronize_session=False)
    rows = [RiderAvailability(rider_id=rider_id, **entry.model_dump()) for entry in payload.availability]
    db.add_all(rows)
    audit(db, actor, "rider.availability_replaced", "rider", rider.id,
          {"availability": [entry.model_dump() for entry in payload.availability]})
    db.commit()
    return RiderView(id=rider.id, display_name=rider.display_name, max_weight_grams=rider.max_weight_grams,
                     max_volume_ml=rider.max_volume_ml, active=rider.active,
                     availability=[AvailabilityInput.model_validate(row, from_attributes=True) for row in rows])


@router.get("/riders", response_model=list[RiderView], tags=["riders"])
def list_riders(db: Session = Depends(get_db)):
    result = []
    for rider in db.scalars(select(Rider).order_by(Rider.id)):
        availability = db.scalars(select(RiderAvailability).where(RiderAvailability.rider_id == rider.id)).all()
        result.append(RiderView(id=rider.id, display_name=rider.display_name, max_weight_grams=rider.max_weight_grams,
                                max_volume_ml=rider.max_volume_ml, active=rider.active,
                                availability=[AvailabilityInput.model_validate(row, from_attributes=True) for row in availability]))
    return result


@router.post("/subscriptions", response_model=SubscriptionView, status_code=201, tags=["subscriptions"])
def create_subscription(payload: SubscriptionCreate, db: Session = Depends(get_db), actor: User = Depends(require_roles("dispatcher"))):
    customer = db.get(Customer, payload.customer_id)
    address = db.get(Address, payload.address_id)
    if customer is None or address is None or address.customer_id != payload.customer_id:
        raise HTTPException(422, "address_id must belong to customer_id")
    if db.get(DeliverySlot, payload.slot_id) is None:
        raise HTTPException(422, "Unknown delivery slot")
    product_ids = {line.product_id for line in payload.lines}
    if len(db.scalars(select(Product.id).where(Product.id.in_(product_ids), Product.active.is_(True))).all()) != len(product_ids):
        raise HTTPException(422, "Every product_id must reference an active product")
    subscription = Subscription(customer_id=payload.customer_id, address_id=payload.address_id,
                                slot_id=payload.slot_id, weekdays=payload.weekdays,
                                start_date=payload.start_date, end_date=payload.end_date)
    db.add(subscription)
    db.flush()
    lines = [SubscriptionLine(subscription_id=subscription.id, **line.model_dump()) for line in payload.lines]
    db.add_all(lines)
    audit(db, actor, "subscription.created", "subscription", subscription.id, {"line_count": len(lines)})
    db.commit()
    return SubscriptionView(id=subscription.id, customer_id=subscription.customer_id, address_id=subscription.address_id,
                            slot_id=subscription.slot_id, active=subscription.active, start_date=subscription.start_date,
                            weekdays=subscription.weekdays, end_date=subscription.end_date, lines=payload.lines)


@router.get("/subscriptions", response_model=list[SubscriptionView], tags=["subscriptions"])
def list_subscriptions(active: bool | None = None, db: Session = Depends(get_db)):
    query = select(Subscription).order_by(Subscription.id)
    if active is not None:
        query = query.where(Subscription.active.is_(active))
    result = []
    for subscription in db.scalars(query):
        lines = db.scalars(select(SubscriptionLine).where(
            SubscriptionLine.subscription_id == subscription.id).order_by(SubscriptionLine.id)).all()
        result.append(SubscriptionView(
            id=subscription.id, customer_id=subscription.customer_id, address_id=subscription.address_id,
            slot_id=subscription.slot_id, active=subscription.active, start_date=subscription.start_date,
            weekdays=subscription.weekdays, end_date=subscription.end_date,
            lines=[{"product_id": line.product_id, "quantity": line.quantity} for line in lines]))
    return result


@router.patch("/subscriptions/{subscription_id}", response_model=SubscriptionView, tags=["subscriptions"])
def set_subscription_active(subscription_id: int, payload: SubscriptionActiveUpdate,
                            db: Session = Depends(get_db), actor: User = Depends(require_roles("dispatcher"))):
    subscription = db.get(Subscription, subscription_id)
    if subscription is None:
        raise HTTPException(404, "Subscription not found")
    subscription.active = payload.active
    lines = db.scalars(select(SubscriptionLine).where(
        SubscriptionLine.subscription_id == subscription.id).order_by(SubscriptionLine.id)).all()
    audit(db, actor, "subscription.active_set", "subscription", subscription.id, {"active": payload.active})
    db.commit()
    return SubscriptionView(id=subscription.id, customer_id=subscription.customer_id, address_id=subscription.address_id,
                            slot_id=subscription.slot_id, active=subscription.active, start_date=subscription.start_date,
                            weekdays=subscription.weekdays, end_date=subscription.end_date,
                            lines=[{"product_id": line.product_id, "quantity": line.quantity} for line in lines])


@router.post("/orders/generate", response_model=OrderGenerateResult, tags=["orders"])
def generate_orders(delivery_date: date = Query(...), db: Session = Depends(get_db),
                    actor: User = Depends(require_roles("dispatcher"))):
    local_today = datetime.now(ZoneInfo(settings.default_timezone)).date()
    if delivery_date <= local_today:
        raise HTTPException(422, "delivery_date must be in the future")
    subscriptions = db.scalars(select(Subscription).where(
        Subscription.active.is_(True), Subscription.start_date <= delivery_date,
        (Subscription.end_date.is_(None) | (Subscription.end_date >= delivery_date)),
    ).order_by(Subscription.id).with_for_update()).all()
    created_ids: list[int] = []
    skipped = 0
    for subscription in subscriptions:
        if delivery_date.weekday() not in subscription.weekdays:
            continue
        exists = db.scalar(select(Order.id).where(Order.source_subscription_id == subscription.id,
                                                  Order.delivery_date == delivery_date))
        if exists:
            skipped += 1
            continue
        # Adopt the Phase 1 synthetic draft so migration from an earlier demo does not duplicate it.
        legacy = db.scalar(select(Order).where(
            Order.source_subscription_id.is_(None), Order.customer_id == subscription.customer_id,
            Order.address_id == subscription.address_id, Order.slot_id == subscription.slot_id,
            Order.delivery_date == delivery_date, Order.status == "draft").with_for_update())
        if legacy is not None:
            legacy.source_subscription_id = subscription.id
            audit(db, actor, "order.linked_to_subscription", "order", legacy.id,
                  {"subscription_id": subscription.id})
            skipped += 1
            continue
        subscription_lines = db.scalars(select(SubscriptionLine).where(
            SubscriptionLine.subscription_id == subscription.id).order_by(SubscriptionLine.id)).all()
        if not subscription_lines:
            continue
        order = Order(source_subscription_id=subscription.id, customer_id=subscription.customer_id,
                      address_id=subscription.address_id, delivery_date=delivery_date, slot_id=subscription.slot_id, status="draft")
        db.add(order)
        db.flush()
        for line in subscription_lines:
            product = db.get(Product, line.product_id)
            db.add(OrderLine(order_id=order.id, product_id=product.id, product_name_snapshot=product.name,
                             quantity=line.quantity, unit_snapshot=product.unit))
        created_ids.append(order.id)
        audit(db, actor, "order.generated", "order", order.id,
              {"subscription_id": subscription.id, "delivery_date": delivery_date.isoformat()})
    db.commit()
    return OrderGenerateResult(delivery_date=delivery_date, created=len(created_ids), skipped_existing=skipped,
                              order_ids=created_ids)


@router.get("/orders", response_model=list[OrderView], tags=["orders"])
def list_orders(delivery_date: date | None = None, db: Session = Depends(get_db)):
    query = select(Order).order_by(Order.delivery_date, Order.slot_id, Order.id)
    if delivery_date is not None:
        query = query.where(Order.delivery_date == delivery_date)
    return [order_to_view(db, order) for order in db.scalars(query)]


@router.post("/orders/{order_id}/lock", response_model=OrderView, tags=["orders"])
def lock_order(order_id: int, db: Session = Depends(get_db), actor: User = Depends(require_roles("dispatcher"))):
    order = db.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if order is None:
        raise HTTPException(404, "Order not found")
    if order.status == "locked":
        return order_to_view(db, order)
    if order.status != "draft":
        raise HTTPException(409, f"Only draft orders can be locked (current status: {order.status})")
    tz = ZoneInfo(settings.default_timezone)
    now = datetime.now(tz)
    cutoff_date = order.delivery_date - timedelta(days=1)
    cutoff = datetime.combine(cutoff_date, settings.order_cutoff_local, tzinfo=tz)
    if now < cutoff:
        raise HTTPException(409, f"Orders for this date lock at {cutoff.isoformat()}")
    address = db.get(Address, order.address_id)
    area = db.get(Area, address.area_id) if address else None
    if address is None or area is None:
        raise HTTPException(409, "Order address or area is unavailable")
    order.snapshot_area_name = area.name
    order.snapshot_area_id = area.id
    order.snapshot_address_text = address.address_text
    order.snapshot_landmark = address.landmark
    order.snapshot_instructions = address.instructions
    order.snapshot_unattended_allowed = address.unattended_allowed
    order.status = "locked"
    order.locked_at = now
    audit(db, actor, "order.locked", "order", order.id,
          {"delivery_date": order.delivery_date.isoformat(), "cutoff": settings.order_cutoff_local.isoformat()})
    db.commit()
    db.refresh(order)
    return order_to_view(db, order)


@router.post("/orders/lock", response_model=OrderLockBatchResult, tags=["orders"])
def lock_delivery_date(delivery_date: date = Query(...), db: Session = Depends(get_db),
                       actor: User = Depends(require_roles("dispatcher"))):
    tz = ZoneInfo(settings.default_timezone)
    now = datetime.now(tz)
    cutoff_date = delivery_date - timedelta(days=1)
    cutoff = datetime.combine(cutoff_date, settings.order_cutoff_local, tzinfo=tz)
    if now < cutoff:
        raise HTTPException(409, f"Orders for this date lock at {cutoff.isoformat()}")
    pending = db.scalars(select(Order).where(Order.delivery_date == delivery_date, Order.status == "draft")
                         .order_by(Order.id).with_for_update()).all()
    locked_ids = []
    for order in pending:
        address = db.get(Address, order.address_id)
        area = db.get(Area, address.area_id) if address else None
        if address is None or area is None:
            raise HTTPException(409, f"Order {order.id} address or area is unavailable")
        order.snapshot_area_id = area.id
        order.snapshot_area_name = area.name
        order.snapshot_address_text = address.address_text
        order.snapshot_landmark = address.landmark
        order.snapshot_instructions = address.instructions
        order.snapshot_unattended_allowed = address.unattended_allowed
        order.status = "locked"
        order.locked_at = now
        locked_ids.append(order.id)
        audit(db, actor, "order.locked", "order", order.id,
              {"delivery_date": delivery_date.isoformat(), "cutoff": settings.order_cutoff_local.isoformat()})
    db.commit()
    return OrderLockBatchResult(delivery_date=delivery_date, locked=len(locked_ids), order_ids=locked_ids)


@router.post("/orders/{order_id}/warehouse-assignment", response_model=WarehouseAssignmentView, tags=["inventory"])
def assign_order_warehouse(order_id: int, payload: WarehouseAssignmentInput,
                           db: Session = Depends(get_db), actor: User = Depends(require_roles("dispatcher"))):
    order = db.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if order is None:
        raise HTTPException(404, "Order not found")
    if order.assigned_warehouse_id is not None:
        if order.assigned_warehouse_id != payload.warehouse_id:
            raise HTTPException(409, "Order already has a warehouse reservation")
        reservations = db.scalars(select(InventoryReservation).where(InventoryReservation.order_id == order.id,
                                                                        InventoryReservation.status == "reserved")).all()
        return WarehouseAssignmentView(order_id=order.id, warehouse_id=payload.warehouse_id,
                                       status="reserved", reserved_products=len(reservations))
    if order.status != "locked":
        raise HTTPException(409, "Only locked orders can be assigned to a warehouse")
    warehouse = db.get(Warehouse, payload.warehouse_id)
    if warehouse is None or not warehouse.active:
        raise HTTPException(422, "Warehouse must exist and be active")
    address = db.get(Address, order.address_id)
    serves_area = db.scalar(select(WarehouseArea.warehouse_id).where(
        WarehouseArea.warehouse_id == warehouse.id,
        WarehouseArea.area_id == (order.snapshot_area_id or address.area_id)))
    if not serves_area:
        raise HTTPException(409, "Warehouse does not serve the order's delivery area")
    lines = db.scalars(select(OrderLine).where(OrderLine.order_id == order.id).order_by(OrderLine.product_id)).all()
    needs: dict[int, int] = {}
    for line in lines:
        if line.product_id is None:
            raise HTTPException(409, "Order line has no product reference")
        needs[line.product_id] = needs.get(line.product_id, 0) + line.quantity
    balances: dict[int, InventoryBalance] = {}
    for product_id in needs:
        balance = db.scalar(select(InventoryBalance).where(
            InventoryBalance.warehouse_id == warehouse.id,
            InventoryBalance.product_id == product_id).with_for_update())
        if balance is None or balance.on_hand - balance.reserved < needs[product_id]:
            available = 0 if balance is None else balance.on_hand - balance.reserved
            product = db.get(Product, product_id)
            raise HTTPException(409, f"Insufficient stock for {product.name if product else product_id}: need {needs[product_id]}, available {available}")
        balances[product_id] = balance
    for product_id, quantity in needs.items():
        balances[product_id].reserved += quantity
        db.add(InventoryReservation(order_id=order.id, warehouse_id=warehouse.id, product_id=product_id,
                                    quantity=quantity, status="reserved"))
    order.assigned_warehouse_id = warehouse.id
    audit(db, actor, "order.warehouse_assigned", "order", order.id,
          {"warehouse_id": warehouse.id, "reserved_quantities": needs})
    db.commit()
    return WarehouseAssignmentView(order_id=order.id, warehouse_id=warehouse.id, status="reserved",
                                   reserved_products=len(needs))
