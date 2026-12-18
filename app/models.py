from datetime import date, datetime, time

from sqlalchemy import Boolean, CheckConstraint, Date, DateTime, ForeignKey, Index, Integer, JSON, String, Time, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class User(Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("role IN ('dispatcher','rider','customer')", name="ck_users_role"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(24))
    display_name: Mapped[str] = mapped_column(String(160))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Area(Base):
    __tablename__ = "areas"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    city: Mapped[str] = mapped_column(String(120))
    country_code: Mapped[str] = mapped_column(String(2), default="IN")
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Warehouse(Base):
    __tablename__ = "warehouses"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(160), unique=True)
    address_label: Mapped[str] = mapped_column(String(300))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    loading_capacity_orders: Mapped[int | None] = mapped_column(Integer, nullable=True)


class WarehouseArea(Base):
    __tablename__ = "warehouse_areas"
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id", ondelete="CASCADE"), primary_key=True)
    area_id: Mapped[int] = mapped_column(ForeignKey("areas.id", ondelete="CASCADE"), primary_key=True)


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (CheckConstraint("weight_grams >= 0 AND volume_ml >= 0", name="ck_products_nonnegative_capacity"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    sku: Mapped[str] = mapped_column(String(80), unique=True)
    name: Mapped[str] = mapped_column(String(160))
    unit: Mapped[str] = mapped_column(String(40))
    weight_grams: Mapped[int] = mapped_column(Integer, default=0)
    volume_ml: Mapped[int] = mapped_column(Integer, default=0)
    handling_class: Mapped[str] = mapped_column(String(60), default="standard")
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class InventoryBalance(Base):
    __tablename__ = "inventory_balances"
    __table_args__ = (
        UniqueConstraint("warehouse_id", "product_id", name="uq_inventory_warehouse_product"),
        CheckConstraint("on_hand >= 0 AND reserved >= 0 AND reserved <= on_hand", name="ck_inventory_valid_quantities"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id"))
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"))
    on_hand: Mapped[int] = mapped_column(Integer, default=0)
    reserved: Mapped[int] = mapped_column(Integer, default=0)


class Customer(Base):
    __tablename__ = "customers"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), unique=True, nullable=True)
    display_name: Mapped[str] = mapped_column(String(160))
    phone: Mapped[str | None] = mapped_column(String(40), nullable=True)


class Address(Base):
    __tablename__ = "addresses"
    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"))
    area_id: Mapped[int] = mapped_column(ForeignKey("areas.id"))
    label: Mapped[str] = mapped_column(String(80))
    address_text: Mapped[str] = mapped_column(String(500))
    landmark: Mapped[str | None] = mapped_column(String(240), nullable=True)
    instructions: Mapped[str | None] = mapped_column(String(500), nullable=True)
    unattended_allowed: Mapped[bool] = mapped_column(Boolean, default=False)


class DeliverySlot(Base):
    __tablename__ = "delivery_slots"
    __table_args__ = (CheckConstraint("start_local < end_local", name="ck_slot_positive_duration"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    start_local: Mapped[time] = mapped_column(Time)
    end_local: Mapped[time] = mapped_column(Time)


class Subscription(Base):
    __tablename__ = "subscriptions"
    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"))
    address_id: Mapped[int] = mapped_column(ForeignKey("addresses.id"))
    slot_id: Mapped[int] = mapped_column(ForeignKey("delivery_slots.id"))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    weekdays: Mapped[list[int]] = mapped_column(JSON, default=lambda: list(range(7)))
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True)


class SubscriptionLine(Base):
    __tablename__ = "subscription_lines"
    __table_args__ = (
        UniqueConstraint("subscription_id", "product_id", name="uq_subscription_product"),
        CheckConstraint("quantity > 0", name="ck_subscription_quantity_positive"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    subscription_id: Mapped[int] = mapped_column(ForeignKey("subscriptions.id", ondelete="CASCADE"))
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"))
    quantity: Mapped[int] = mapped_column(Integer)


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint("status IN ('draft','locked','planned','published','in_delivery','completed','failed','cancelled')", name="ck_order_status"),
        UniqueConstraint("source_subscription_id", "delivery_date", name="uq_order_subscription_delivery_date"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    source_subscription_id: Mapped[int | None] = mapped_column(ForeignKey("subscriptions.id"), nullable=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"))
    address_id: Mapped[int] = mapped_column(ForeignKey("addresses.id"))
    delivery_date: Mapped[date] = mapped_column(Date)
    slot_id: Mapped[int] = mapped_column(ForeignKey("delivery_slots.id"))
    assigned_warehouse_id: Mapped[int | None] = mapped_column(ForeignKey("warehouses.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="draft")
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    snapshot_area_id: Mapped[int | None] = mapped_column(ForeignKey("areas.id"), nullable=True)
    snapshot_area_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    snapshot_address_text: Mapped[str | None] = mapped_column(String(500), nullable=True)
    snapshot_landmark: Mapped[str | None] = mapped_column(String(240), nullable=True)
    snapshot_instructions: Mapped[str | None] = mapped_column(String(500), nullable=True)
    snapshot_unattended_allowed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class OrderLine(Base):
    __tablename__ = "order_lines"
    __table_args__ = (CheckConstraint("quantity > 0", name="ck_order_line_quantity_positive"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"))
    product_id: Mapped[int | None] = mapped_column(ForeignKey("products.id"), nullable=True)
    product_name_snapshot: Mapped[str] = mapped_column(String(160))
    quantity: Mapped[int] = mapped_column(Integer)
    unit_snapshot: Mapped[str] = mapped_column(String(40))


class Rider(Base):
    __tablename__ = "riders"
    __table_args__ = (CheckConstraint("max_weight_grams > 0 AND max_volume_ml > 0", name="ck_rider_capacity_positive"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), unique=True, nullable=True)
    display_name: Mapped[str] = mapped_column(String(160))
    max_weight_grams: Mapped[int] = mapped_column(Integer)
    max_volume_ml: Mapped[int] = mapped_column(Integer)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class RiderAvailability(Base):
    __tablename__ = "rider_availability"
    __table_args__ = (
        UniqueConstraint("rider_id", "slot_id", "weekday", name="uq_rider_slot_weekday"),
        CheckConstraint("weekday BETWEEN 0 AND 6", name="ck_rider_weekday"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    rider_id: Mapped[int] = mapped_column(ForeignKey("riders.id", ondelete="CASCADE"))
    slot_id: Mapped[int] = mapped_column(ForeignKey("delivery_slots.id"))
    weekday: Mapped[int] = mapped_column(Integer)
    available: Mapped[bool] = mapped_column(Boolean, default=True)


class InventoryReservation(Base):
    __tablename__ = "inventory_reservations"
    __table_args__ = (
        UniqueConstraint("order_id", "product_id", name="uq_reservation_order_product"),
        CheckConstraint("quantity > 0", name="ck_reservation_positive_quantity"),
        CheckConstraint("status IN ('reserved','released')", name="ck_reservation_status"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"))
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id"))
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"))
    quantity: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), default="reserved")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AuditEvent(Base):
    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    actor_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    action: Mapped[str] = mapped_column(String(100))
    object_type: Mapped[str] = mapped_column(String(60))
    object_id: Mapped[str] = mapped_column(String(80))
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PlanningJob(Base):
    __tablename__ = "planning_jobs"
    __table_args__ = (
        CheckConstraint("status IN ('pending','running','succeeded','failed')", name="ck_planning_job_status"),
        Index("uq_planning_job_active_delivery_date", "delivery_date", unique=True,
              postgresql_where=text("status IN ('pending','running')"),
              sqlite_where=text("status IN ('pending','running')")),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    delivery_date: Mapped[date] = mapped_column(Date, index=True)
    requested_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    status: Mapped[str] = mapped_column(String(20), default="pending")
    travel_provider: Mapped[str] = mapped_column(String(80))
    result_plan_version_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_detail: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PlanVersion(Base):
    __tablename__ = "plan_versions"
    __table_args__ = (
        UniqueConstraint("delivery_date", "version_number", name="uq_plan_date_version"),
        CheckConstraint("status IN ('draft','approved','published','superseded')", name="ck_plan_version_status"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    planning_job_id: Mapped[int] = mapped_column(ForeignKey("planning_jobs.id"), unique=True)
    delivery_date: Mapped[date] = mapped_column(Date)
    version_number: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), default="draft")
    solver_status: Mapped[str] = mapped_column(String(60))
    travel_provider: Mapped[str] = mapped_column(String(80))
    distance_unit: Mapped[str] = mapped_column(String(40))
    total_distance_units: Mapped[int] = mapped_column(Integer, default=0)
    total_route_minutes: Mapped[int] = mapped_column(Integer, default=0)
    total_orders: Mapped[int] = mapped_column(Integer, default=0)
    assigned_orders: Mapped[int] = mapped_column(Integer, default=0)
    unassigned_orders: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PlanRoute(Base):
    __tablename__ = "plan_routes"
    __table_args__ = (UniqueConstraint("plan_version_id", "slot_id", "rider_id", name="uq_plan_route_rider_slot"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    plan_version_id: Mapped[int] = mapped_column(ForeignKey("plan_versions.id", ondelete="CASCADE"))
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id"))
    slot_id: Mapped[int] = mapped_column(ForeignKey("delivery_slots.id"))
    rider_id: Mapped[int] = mapped_column(ForeignKey("riders.id"))
    departure_local: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    return_local: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    total_distance_units: Mapped[int] = mapped_column(Integer)
    route_duration_minutes: Mapped[int] = mapped_column(Integer)
    stop_count: Mapped[int] = mapped_column(Integer)
    total_weight_grams: Mapped[int] = mapped_column(Integer)
    total_volume_ml: Mapped[int] = mapped_column(Integer)


class PlanStop(Base):
    __tablename__ = "plan_stops"
    __table_args__ = (
        UniqueConstraint("plan_version_id", "order_id", name="uq_plan_order_once"),
        UniqueConstraint("route_id", "sequence", name="uq_route_stop_sequence"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    plan_version_id: Mapped[int] = mapped_column(ForeignKey("plan_versions.id", ondelete="CASCADE"))
    route_id: Mapped[int] = mapped_column(ForeignKey("plan_routes.id", ondelete="CASCADE"))
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"))
    sequence: Mapped[int] = mapped_column(Integer)
    planned_arrival: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    travel_from_previous_minutes: Mapped[int] = mapped_column(Integer)
    distance_from_previous_units: Mapped[int] = mapped_column(Integer)
    weight_grams: Mapped[int] = mapped_column(Integer)
    volume_ml: Mapped[int] = mapped_column(Integer)


class RiderStopEvent(Base):
    __tablename__ = "rider_stop_events"
    __table_args__ = (UniqueConstraint("client_event_id", name="uq_rider_stop_event_client_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    stop_id: Mapped[int] = mapped_column(ForeignKey("plan_stops.id"))
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"))
    rider_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    client_event_id: Mapped[str] = mapped_column(String(80))
    outcome: Mapped[str] = mapped_column(String(20))
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PlanUnassigned(Base):
    __tablename__ = "plan_unassigned"
    __table_args__ = (UniqueConstraint("plan_version_id", "order_id", name="uq_plan_unassigned_order_once"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    plan_version_id: Mapped[int] = mapped_column(ForeignKey("plan_versions.id", ondelete="CASCADE"))
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"))
    reason_code: Mapped[str] = mapped_column(String(80))
    explanation: Mapped[str] = mapped_column(String(500))
    details: Mapped[dict] = mapped_column(JSON, default=dict)
