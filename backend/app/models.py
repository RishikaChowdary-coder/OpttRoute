from datetime import datetime, timezone
from datetime import date as date_type
from decimal import Decimal
from enum import StrEnum
from uuid import uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def new_id() -> str:
    return str(uuid4())


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class UserRole(StrEnum):
    DISPATCHER = "dispatcher"
    HUB_INSPECTOR = "hub_inspector"
    RIDER = "rider"
    CUSTOMER = "customer"


class OrderStatus(StrEnum):
    RECEIVED = "received"
    PLANNED = "planned"
    OUT_FOR_DELIVERY = "out_for_delivery"
    DELIVERED = "delivered"
    EXCEPTION = "exception"
    CANCELLED = "cancelled"


class User(Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("role IN ('dispatcher','hub_inspector','rider','customer')", name="ck_users_role"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True, nullable=False)
    full_name: Mapped[str] = mapped_column(String(160), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(256), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class OperationalSetting(Base):
    """Versioned key/value configuration for constraints that must remain adjustable."""

    __tablename__ = "operational_settings"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    key: Mapped[str] = mapped_column(String(100), unique=True, index=True, nullable=False)
    value_json: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    updated_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class OperationalSettingRevision(Base):
    __tablename__ = "operational_setting_revisions"
    __table_args__ = (
        UniqueConstraint("setting_id", "version_no", name="uq_operational_setting_revisions_version"),
        CheckConstraint("version_no > 0", name="ck_operational_setting_revisions_positive_version"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    setting_id: Mapped[str] = mapped_column(ForeignKey("operational_settings.id", ondelete="RESTRICT"), nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    value_json: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    changed_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class Customer(Base):
    __tablename__ = "customers"
    __table_args__ = (
        CheckConstraint("latitude IS NULL OR latitude BETWEEN -90 AND 90", name="ck_customers_latitude_range"),
        CheckConstraint("longitude IS NULL OR longitude BETWEEN -180 AND 180", name="ck_customers_longitude_range"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), unique=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    phone: Mapped[str | None] = mapped_column(String(32))
    address: Mapped[str] = mapped_column(Text, nullable=False)
    latitude: Mapped[float | None] = mapped_column()
    longitude: Mapped[float | None] = mapped_column()
    delivery_instructions: Mapped[str | None] = mapped_column(Text)
    is_demo_data: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class Product(Base):
    __tablename__ = "products"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    sku: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    quantity_unit: Mapped[str] = mapped_column(String(32), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint("status IN ('received','planned','out_for_delivery','delivered','exception','cancelled')", name="ck_orders_status"),
        UniqueConstraint("customer_id", "delivery_date", name="uq_orders_customer_delivery_date"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default=OrderStatus.RECEIVED.value, index=True, nullable=False)
    delivery_date: Mapped[str] = mapped_column(String(10), index=True, nullable=False)
    window_start: Mapped[str | None] = mapped_column(String(5))
    window_end: Mapped[str | None] = mapped_column(String(5))
    address_snapshot: Mapped[str] = mapped_column(Text, nullable=False)
    is_demo_data: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    items: Mapped[list["OrderItem"]] = relationship(
        back_populates="order",
        cascade="all, delete-orphan",
        foreign_keys="OrderItem.order_id",
    )
    snapshots: Mapped[list["DailyOrderSnapshot"]] = relationship(back_populates="order")
    delivery_task: Mapped["DeliveryTask | None"] = relationship(back_populates="order", uselist=False)


class OrderItem(Base):
    __tablename__ = "order_items"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_order_items_positive_quantity"),
        CheckConstraint("quantity_amount IS NULL OR quantity_amount > 0", name="ck_order_items_positive_quantity_amount"),
        CheckConstraint("packet_count IS NULL OR packet_count >= 0", name="ck_order_items_nonnegative_packet_count"),
        UniqueConstraint("daily_order_snapshot_id", "line_number", name="uq_order_items_snapshot_line"),
        UniqueConstraint("id", "order_id", name="uq_order_items_id_order"),
        ForeignKeyConstraint(
            ["daily_order_snapshot_id", "order_id"],
            ["daily_order_snapshots.id", "daily_order_snapshots.order_id"],
            name="fk_order_items_snapshot_order",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), index=True, nullable=False)
    product_id: Mapped[str] = mapped_column(ForeignKey("products.id"), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    quantity_amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
    daily_order_snapshot_id: Mapped[str | None] = mapped_column(String(36))
    line_number: Mapped[int | None] = mapped_column(Integer)
    product_name_snapshot: Mapped[str | None] = mapped_column(String(160))
    quantity_unit_snapshot: Mapped[str | None] = mapped_column(String(32))
    packet_count: Mapped[int | None] = mapped_column(Integer)
    order: Mapped[Order] = relationship(back_populates="items", foreign_keys=[order_id])
    daily_order_snapshot: Mapped["DailyOrderSnapshot | None"] = relationship(
        back_populates="items",
        foreign_keys=[daily_order_snapshot_id, order_id],
        overlaps="items,order",
    )


class OrderFinalizationBatch(Base):
    __tablename__ = "order_finalization_batches"
    __table_args__ = (
        UniqueConstraint("service_date", "revision_no", name="uq_finalization_batches_date_revision"),
        UniqueConstraint("source_system", "idempotency_key", name="uq_finalization_batches_idempotency"),
        UniqueConstraint("supersedes_batch_id", name="uq_finalization_batches_supersedes"),
        CheckConstraint("revision_no > 0", name="ck_finalization_batches_positive_revision"),
        CheckConstraint("status IN ('draft','finalized')", name="ck_finalization_batches_status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    service_date: Mapped[date_type] = mapped_column(Date, nullable=False, index=True)
    revision_no: Mapped[int] = mapped_column(Integer, nullable=False)
    source_system: Mapped[str] = mapped_column(String(80), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    supersedes_batch_id: Mapped[str | None] = mapped_column(ForeignKey("order_finalization_batches.id", ondelete="RESTRICT"))
    status: Mapped[str] = mapped_column(String(16), default="draft", nullable=False)
    created_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    finalized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    snapshots: Mapped[list["DailyOrderSnapshot"]] = relationship(back_populates="finalization_batch")


class DailyOrderSnapshot(Base):
    __tablename__ = "daily_order_snapshots"
    __table_args__ = (
        UniqueConstraint("order_id", "revision_no", name="uq_daily_order_snapshots_order_revision"),
        UniqueConstraint("finalization_batch_id", "order_id", name="uq_daily_order_snapshots_batch_order"),
        UniqueConstraint("id", "order_id", name="uq_daily_order_snapshots_id_order"),
        CheckConstraint("revision_no > 0", name="ck_daily_order_snapshots_positive_revision"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id", ondelete="RESTRICT"), nullable=False)
    finalization_batch_id: Mapped[str] = mapped_column(ForeignKey("order_finalization_batches.id", ondelete="RESTRICT"), nullable=False)
    revision_no: Mapped[int] = mapped_column(Integer, nullable=False)
    subscription_revision_id: Mapped[str | None] = mapped_column(ForeignKey("subscription_revisions.id", ondelete="RESTRICT"))
    customer_route_assignment_id: Mapped[str | None] = mapped_column(ForeignKey("customer_route_assignments.id", ondelete="RESTRICT"))
    permanent_route_id: Mapped[str | None] = mapped_column(ForeignKey("permanent_routes.id", ondelete="RESTRICT"))
    polygon_version_id: Mapped[str | None] = mapped_column(ForeignKey("route_polygon_versions.id", ondelete="RESTRICT"))
    customer_snapshot_json: Mapped[str] = mapped_column(Text, nullable=False)
    route_snapshot_json: Mapped[str] = mapped_column(Text, nullable=False)
    distribution_requirements_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    order: Mapped[Order] = relationship(back_populates="snapshots")
    finalization_batch: Mapped[OrderFinalizationBatch] = relationship(back_populates="snapshots")
    items: Mapped[list[OrderItem]] = relationship(
        back_populates="daily_order_snapshot",
        foreign_keys="[OrderItem.daily_order_snapshot_id, OrderItem.order_id]",
        overlaps="items,order",
    )


class DistributionFacility(Base):
    __tablename__ = "distribution_facilities"
    __table_args__ = (
        CheckConstraint("facility_type IN ('plant','distribution_centre','dark_store')", name="ck_distribution_facilities_type"),
        CheckConstraint("parent_facility_id IS NULL OR parent_facility_id <> id", name="ck_distribution_facilities_not_own_parent"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    facility_code: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    facility_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    parent_facility_id: Mapped[str | None] = mapped_column(ForeignKey("distribution_facilities.id", ondelete="RESTRICT"), index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    parent: Mapped["DistributionFacility | None"] = relationship(remote_side="DistributionFacility.id", back_populates="children")
    children: Mapped[list["DistributionFacility"]] = relationship(back_populates="parent")
    routes: Mapped[list["PermanentRoute"]] = relationship(back_populates="dark_store")


class PermanentRoute(Base):
    __tablename__ = "permanent_routes"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    route_code: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    dark_store_id: Mapped[str] = mapped_column(ForeignKey("distribution_facilities.id", ondelete="RESTRICT"), index=True, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    dark_store: Mapped[DistributionFacility] = relationship(back_populates="routes")
    polygon_versions: Mapped[list["RoutePolygonVersion"]] = relationship(back_populates="route", order_by="RoutePolygonVersion.version_no")
    customer_assignments: Mapped[list["CustomerRouteAssignment"]] = relationship(back_populates="route")
    delivery_runs: Mapped[list["DeliveryRun"]] = relationship(back_populates="route")


class RoutePolygonVersion(Base):
    __tablename__ = "route_polygon_versions"
    __table_args__ = (
        UniqueConstraint("route_id", "version_no", name="uq_route_polygon_versions_route_version"),
        CheckConstraint("version_no > 0", name="ck_route_polygon_versions_positive_version"),
        Index("uq_route_polygon_versions_active", "route_id", unique=True, sqlite_where=text("is_active = 1"), postgresql_where=text("is_active")),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    route_id: Mapped[str] = mapped_column(ForeignKey("permanent_routes.id", ondelete="RESTRICT"), index=True, nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    polygon_geojson: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    change_reason: Mapped[str | None] = mapped_column(Text)
    created_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    approved_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    route: Mapped[PermanentRoute] = relationship(back_populates="polygon_versions")


class CustomerRouteAssignment(Base):
    __tablename__ = "customer_route_assignments"
    __table_args__ = (
        CheckConstraint("valid_to IS NULL OR valid_to >= valid_from", name="ck_customer_route_assignments_validity"),
        Index("uq_customer_route_assignments_current", "customer_id", unique=True, sqlite_where=text("valid_to IS NULL"), postgresql_where=text("valid_to IS NULL")),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id", ondelete="RESTRICT"), index=True, nullable=False)
    route_id: Mapped[str] = mapped_column(ForeignKey("permanent_routes.id", ondelete="RESTRICT"), index=True, nullable=False)
    polygon_version_id: Mapped[str] = mapped_column(ForeignKey("route_polygon_versions.id", ondelete="RESTRICT"), nullable=False)
    assignment_source: Mapped[str] = mapped_column(String(24), nullable=False)
    valid_from: Mapped[date_type] = mapped_column(Date, nullable=False)
    valid_to: Mapped[date_type | None] = mapped_column(Date)
    assigned_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    route: Mapped[PermanentRoute] = relationship(back_populates="customer_assignments")


class Subscription(Base):
    __tablename__ = "subscriptions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id", ondelete="RESTRICT"), index=True, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    revisions: Mapped[list["SubscriptionRevision"]] = relationship(back_populates="subscription", order_by="SubscriptionRevision.version_no")


class SubscriptionRevision(Base):
    __tablename__ = "subscription_revisions"
    __table_args__ = (
        UniqueConstraint("subscription_id", "version_no", name="uq_subscription_revisions_version"),
        CheckConstraint("version_no > 0", name="ck_subscription_revisions_positive_version"),
        CheckConstraint("effective_to IS NULL OR effective_to >= effective_from", name="ck_subscription_revisions_validity"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    subscription_id: Mapped[str] = mapped_column(ForeignKey("subscriptions.id", ondelete="RESTRICT"), index=True, nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    effective_from: Mapped[date_type] = mapped_column(Date, nullable=False)
    effective_to: Mapped[date_type | None] = mapped_column(Date)
    changed_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    subscription: Mapped[Subscription] = relationship(back_populates="revisions")
    items: Mapped[list["SubscriptionRevisionItem"]] = relationship(back_populates="revision", cascade="all, delete-orphan")


class SubscriptionRevisionItem(Base):
    __tablename__ = "subscription_revision_items"
    __table_args__ = (
        UniqueConstraint("revision_id", "line_no", name="uq_subscription_revision_items_line"),
        CheckConstraint("quantity > 0", name="ck_subscription_revision_items_positive_quantity"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    revision_id: Mapped[str] = mapped_column(ForeignKey("subscription_revisions.id", ondelete="RESTRICT"), index=True, nullable=False)
    product_id: Mapped[str] = mapped_column(ForeignKey("products.id", ondelete="RESTRICT"), nullable=False)
    line_no: Mapped[int] = mapped_column(Integer, nullable=False)
    quantity: Mapped[float] = mapped_column(Numeric(12, 3), nullable=False)
    quantity_unit: Mapped[str] = mapped_column(String(32), nullable=False)
    packet_count: Mapped[int] = mapped_column(Integer, nullable=False)
    revision: Mapped[SubscriptionRevision] = relationship(back_populates="items")


class DeliveryTask(Base):
    """Stable delivery obligation for one customer's daily order."""

    __tablename__ = "delivery_tasks"
    __table_args__ = (
        CheckConstraint("state IN ('pending','in_progress','completed','exception','cancelled')", name="ck_delivery_tasks_state"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id", ondelete="RESTRICT"), unique=True, nullable=False)
    state: Mapped[str] = mapped_column(String(24), default="pending", nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    order: Mapped[Order] = relationship(back_populates="delivery_task")
    events: Mapped[list["DeliveryEvent"]] = relationship(back_populates="delivery_task")


class DistributionReport(Base):
    __tablename__ = "distribution_reports"
    __table_args__ = (
        UniqueConstraint("finalization_batch_id", "revision_no", name="uq_distribution_reports_batch_revision"),
        CheckConstraint("revision_no > 0", name="ck_distribution_reports_positive_revision"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    finalization_batch_id: Mapped[str] = mapped_column(ForeignKey("order_finalization_batches.id", ondelete="RESTRICT"), index=True, nullable=False)
    revision_no: Mapped[int] = mapped_column(Integer, nullable=False)
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    created_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    lines: Mapped[list["DistributionReportLine"]] = relationship(back_populates="report")


class DistributionReportLine(Base):
    __tablename__ = "distribution_report_lines"
    __table_args__ = (
        UniqueConstraint("report_id", "route_id", "product_id", name="uq_distribution_report_lines_route_product"),
        CheckConstraint("quantity >= 0 AND packet_count >= 0", name="ck_distribution_report_lines_nonnegative"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    report_id: Mapped[str] = mapped_column(ForeignKey("distribution_reports.id", ondelete="RESTRICT"), index=True, nullable=False)
    route_id: Mapped[str] = mapped_column(ForeignKey("permanent_routes.id", ondelete="RESTRICT"), index=True, nullable=False)
    product_id: Mapped[str] = mapped_column(ForeignKey("products.id", ondelete="RESTRICT"), nullable=False)
    quantity: Mapped[float] = mapped_column(Numeric(12, 3), nullable=False)
    quantity_unit: Mapped[str] = mapped_column(String(32), nullable=False)
    packet_count: Mapped[int] = mapped_column(Integer, nullable=False)
    report: Mapped[DistributionReport] = relationship(back_populates="lines")


class DistributionMovement(Base):
    __tablename__ = "distribution_movements"
    __table_args__ = (
        UniqueConstraint("source_system", "idempotency_key", name="uq_distribution_movements_idempotency"),
        CheckConstraint("source_facility_id <> destination_facility_id", name="ck_distribution_movements_distinct_facilities"),
        CheckConstraint("status IN ('planned','dispatched','received','exception','cancelled')", name="ck_distribution_movements_status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    report_id: Mapped[str] = mapped_column(ForeignKey("distribution_reports.id", ondelete="RESTRICT"), index=True, nullable=False)
    source_facility_id: Mapped[str] = mapped_column(ForeignKey("distribution_facilities.id", ondelete="RESTRICT"), nullable=False)
    destination_facility_id: Mapped[str] = mapped_column(ForeignKey("distribution_facilities.id", ondelete="RESTRICT"), nullable=False)
    vehicle_id: Mapped[str | None] = mapped_column(ForeignKey("vehicles.id", ondelete="RESTRICT"))
    source_system: Mapped[str] = mapped_column(String(80), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="planned", nullable=False)
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    details_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)


class DeliveryRun(Base):
    __tablename__ = "delivery_runs"
    __table_args__ = (
        UniqueConstraint("route_id", "service_date", name="uq_delivery_runs_route_date"),
        CheckConstraint("status IN ('planned','ready','in_progress','completed','exception','cancelled')", name="ck_delivery_runs_status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    route_id: Mapped[str] = mapped_column(ForeignKey("permanent_routes.id", ondelete="RESTRICT"), nullable=False)
    distribution_centre_id: Mapped[str] = mapped_column(ForeignKey("distribution_facilities.id", ondelete="RESTRICT"), nullable=False)
    service_date: Mapped[date_type] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="planned", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    route: Mapped[PermanentRoute] = relationship(back_populates="delivery_runs")


class DeliveryPlanVersion(Base):
    __tablename__ = "delivery_plan_versions"
    __table_args__ = (
        UniqueConstraint("distribution_centre_id", "service_date", "version_no", name="uq_delivery_plan_versions_scope_version"),
        UniqueConstraint("id", "distribution_centre_id", "service_date", name="uq_delivery_plan_versions_id_scope"),
        Index("uq_delivery_plan_versions_optimization_idempotency", "optimization_source_system", "optimization_idempotency_key", unique=True),
        CheckConstraint("version_no > 0", name="ck_delivery_plan_versions_positive_version"),
        CheckConstraint("status IN ('proposed','approved','rejected','superseded')", name="ck_delivery_plan_versions_status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    distribution_centre_id: Mapped[str] = mapped_column(ForeignKey("distribution_facilities.id", ondelete="RESTRICT"), nullable=False)
    service_date: Mapped[date_type] = mapped_column(Date, nullable=False)
    finalization_batch_id: Mapped[str] = mapped_column(ForeignKey("order_finalization_batches.id", ondelete="RESTRICT"), nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="proposed", nullable=False)
    constraints_snapshot_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    evaluation_snapshot_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    optimization_source_system: Mapped[str | None] = mapped_column(String(80))
    optimization_idempotency_key: Mapped[str | None] = mapped_column(String(160))
    optimization_request_hash: Mapped[str | None] = mapped_column(String(64))
    created_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    stops: Mapped[list["DeliveryPlanStop"]] = relationship(back_populates="plan_version")
    rider_assignments: Mapped[list["PlanRiderAssignment"]] = relationship(back_populates="plan_version")


class DailyPlanHead(Base):
    __tablename__ = "daily_plan_heads"
    __table_args__ = (
        ForeignKeyConstraint(
            ["active_plan_version_id", "distribution_centre_id", "service_date"],
            ["delivery_plan_versions.id", "delivery_plan_versions.distribution_centre_id", "delivery_plan_versions.service_date"],
            name="fk_daily_plan_heads_active_scoped_version",
        ),
    )

    distribution_centre_id: Mapped[str] = mapped_column(ForeignKey("distribution_facilities.id", ondelete="RESTRICT"), primary_key=True)
    service_date: Mapped[date_type] = mapped_column(Date, primary_key=True)
    active_plan_version_id: Mapped[str | None] = mapped_column(String(36))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class DeliveryPlanActivationEvent(Base):
    __tablename__ = "delivery_plan_activation_events"
    __table_args__ = (
        UniqueConstraint("source_system", "idempotency_key", name="uq_delivery_plan_activation_idempotency"),
        UniqueConstraint("plan_version_id", "action", name="uq_delivery_plan_activation_action"),
        CheckConstraint("action IN ('activated','superseded')", name="ck_delivery_plan_activation_action"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    plan_version_id: Mapped[str] = mapped_column(ForeignKey("delivery_plan_versions.id", ondelete="RESTRICT"), index=True, nullable=False)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    source_system: Mapped[str] = mapped_column(String(80), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    actor_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class DeliveryPlanStop(Base):
    __tablename__ = "delivery_plan_stops"
    __table_args__ = (
        UniqueConstraint("plan_version_id", "delivery_task_id", name="uq_delivery_plan_stops_version_task"),
        UniqueConstraint("plan_version_id", "delivery_run_id", "sequence_no", name="uq_delivery_plan_stops_version_run_sequence"),
        UniqueConstraint("id", "delivery_task_id", "plan_version_id", name="uq_delivery_plan_stops_context"),
        CheckConstraint("sequence_no > 0", name="ck_delivery_plan_stops_positive_sequence"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    plan_version_id: Mapped[str] = mapped_column(ForeignKey("delivery_plan_versions.id", ondelete="RESTRICT"), nullable=False)
    delivery_task_id: Mapped[str] = mapped_column(ForeignKey("delivery_tasks.id", ondelete="RESTRICT"), index=True, nullable=False)
    delivery_run_id: Mapped[str] = mapped_column(ForeignKey("delivery_runs.id", ondelete="RESTRICT"), index=True, nullable=False)
    sequence_no: Mapped[int] = mapped_column(Integer, nullable=False)
    plan_snapshot_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    plan_version: Mapped[DeliveryPlanVersion] = relationship(back_populates="stops")


class PlanRiderAssignment(Base):
    __tablename__ = "plan_rider_assignments"
    __table_args__ = (
        UniqueConstraint("plan_version_id", "delivery_run_id", name="uq_plan_rider_assignments_version_run"),
        UniqueConstraint("source_system", "idempotency_key", name="uq_plan_rider_assignments_idempotency"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    plan_version_id: Mapped[str] = mapped_column(ForeignKey("delivery_plan_versions.id", ondelete="RESTRICT"), nullable=False)
    delivery_run_id: Mapped[str] = mapped_column(ForeignKey("delivery_runs.id", ondelete="RESTRICT"), nullable=False)
    rider_id: Mapped[str] = mapped_column(ForeignKey("riders.id", ondelete="RESTRICT"), nullable=False)
    vehicle_id: Mapped[str | None] = mapped_column(ForeignKey("vehicles.id", ondelete="RESTRICT"))
    source_system: Mapped[str] = mapped_column(String(80), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    assigned_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    assignment_reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    plan_version: Mapped[DeliveryPlanVersion] = relationship(back_populates="rider_assignments")


class PacketManifest(Base):
    __tablename__ = "packet_manifests"
    __table_args__ = (UniqueConstraint("plan_version_id", "delivery_run_id", name="uq_packet_manifests_version_run"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    plan_version_id: Mapped[str] = mapped_column(ForeignKey("delivery_plan_versions.id", ondelete="RESTRICT"), nullable=False)
    delivery_run_id: Mapped[str] = mapped_column(ForeignKey("delivery_runs.id", ondelete="RESTRICT"), nullable=False)
    rider_pickup_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pickup_confirmed_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    lines: Mapped[list["PacketManifestLine"]] = relationship(back_populates="manifest", cascade="all, delete-orphan")


class PacketManifestLine(Base):
    __tablename__ = "packet_manifest_lines"
    __table_args__ = (
        UniqueConstraint("manifest_id", "product_id", name="uq_packet_manifest_lines_manifest_product"),
        CheckConstraint("planned_packet_count >= 0 AND picked_packet_count >= 0", name="ck_packet_manifest_lines_nonnegative"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    manifest_id: Mapped[str] = mapped_column(ForeignKey("packet_manifests.id", ondelete="RESTRICT"), index=True, nullable=False)
    product_id: Mapped[str] = mapped_column(ForeignKey("products.id", ondelete="RESTRICT"), nullable=False)
    planned_quantity: Mapped[float] = mapped_column(Numeric(12, 3), nullable=False)
    quantity_unit: Mapped[str] = mapped_column(String(32), nullable=False)
    planned_packet_count: Mapped[int] = mapped_column(Integer, nullable=False)
    picked_packet_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    manifest: Mapped[PacketManifest] = relationship(back_populates="lines")


class Rider(Base):
    __tablename__ = "riders"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), unique=True, nullable=False)
    availability: Mapped[str] = mapped_column(String(32), default="unknown", nullable=False)
    capacity_config: Mapped[str] = mapped_column(Text, default="{}", nullable=False)


class GPSPosition(Base):
    """A position explicitly received from a rider device; never seeded as synthetic data."""

    __tablename__ = "gps_positions"
    __table_args__ = (
        CheckConstraint("latitude BETWEEN -90 AND 90", name="ck_gps_positions_latitude_range"),
        CheckConstraint("longitude BETWEEN -180 AND 180", name="ck_gps_positions_longitude_range"),
        Index(
            "uq_gps_positions_device_event",
            "rider_id",
            "device_id",
            "device_event_id",
            unique=True,
            sqlite_where=text("device_event_id IS NOT NULL"),
            postgresql_where=text("device_event_id IS NOT NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    rider_id: Mapped[str] = mapped_column(ForeignKey("riders.id", ondelete="CASCADE"), index=True, nullable=False)
    delivery_run_id: Mapped[str | None] = mapped_column(ForeignKey("delivery_runs.id", ondelete="RESTRICT"), index=True)
    device_id: Mapped[str | None] = mapped_column(String(100))
    device_event_id: Mapped[str | None] = mapped_column(String(160))
    source_system: Mapped[str | None] = mapped_column(String(80))
    latitude: Mapped[float] = mapped_column(nullable=False)
    longitude: Mapped[float] = mapped_column(nullable=False)
    accuracy_meters: Mapped[float | None] = mapped_column()
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class Vehicle(Base):
    __tablename__ = "vehicles"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    label: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    capacity_config: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class Route(Base):
    __tablename__ = "routes"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    delivery_date: Mapped[str] = mapped_column(String(10), index=True, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="proposed", nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    constraints_snapshot: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    assignments: Mapped[list["RouteAssignmentHistory"]] = relationship(back_populates="route", order_by="RouteAssignmentHistory.created_at")
    versions: Mapped[list["RouteVersion"]] = relationship(back_populates="route", order_by="RouteVersion.version")


class RouteVersion(Base):
    __tablename__ = "route_versions"
    __table_args__ = (
        CheckConstraint("version > 0", name="ck_route_versions_positive_version"),
        UniqueConstraint("route_id", "version", name="uq_route_versions_route_version"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    route_id: Mapped[str] = mapped_column(ForeignKey("routes.id"), index=True, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    route_snapshot: Mapped[str] = mapped_column(Text, nullable=False)
    change_reason: Mapped[str | None] = mapped_column(Text)
    changed_by_user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    route: Mapped[Route] = relationship(back_populates="versions")


class RouteAssignmentHistory(Base):
    __tablename__ = "route_assignment_history"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    route_id: Mapped[str] = mapped_column(ForeignKey("routes.id"), index=True, nullable=False)
    rider_id: Mapped[str | None] = mapped_column(ForeignKey("riders.id"))
    vehicle_id: Mapped[str | None] = mapped_column(ForeignKey("vehicles.id"))
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    changed_by_user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    route: Mapped[Route] = relationship(back_populates="assignments")


class RouteStop(Base):
    __tablename__ = "route_stops"
    __table_args__ = (CheckConstraint("sequence_number > 0", name="ck_route_stops_positive_sequence"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    route_id: Mapped[str] = mapped_column(ForeignKey("routes.id"), index=True, nullable=False)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"), nullable=False)
    sequence_number: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class RouteReassignmentProposal(Base):
    __tablename__ = "route_reassignment_proposals"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    route_id: Mapped[str] = mapped_column(ForeignKey("routes.id"), index=True, nullable=False)
    proposed_rider_id: Mapped[str | None] = mapped_column(ForeignKey("riders.id"))
    proposal_snapshot: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="pending_review", index=True, nullable=False)
    reviewed_by_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    review_reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DeliveryRecoveryProposal(Base):
    __tablename__ = "delivery_recovery_proposals"
    __table_args__ = (
        UniqueConstraint("source_system", "idempotency_key", name="uq_recovery_proposals_idempotency"),
        CheckConstraint("status IN ('pending_review','approved','rejected','committed','cancelled')", name="ck_recovery_proposals_status"),
        Index("ix_recovery_proposals_pending_run", "delivery_run_id", unique=True,
              sqlite_where=text("status = 'pending_review'"), postgresql_where=text("status = 'pending_review'")),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    delivery_run_id: Mapped[str] = mapped_column(ForeignKey("delivery_runs.id", ondelete="RESTRICT"), index=True, nullable=False)
    active_plan_version_id: Mapped[str] = mapped_column(ForeignKey("delivery_plan_versions.id", ondelete="RESTRICT"), nullable=False)
    absent_rider_id: Mapped[str] = mapped_column(ForeignKey("riders.id", ondelete="RESTRICT"), nullable=False)
    source_system: Mapped[str] = mapped_column(String(80), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    absence_reason: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="pending_review", nullable=False)
    proposed_by_user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    selected_alternative_id: Mapped[str | None] = mapped_column(String(36))
    resulting_plan_version_id: Mapped[str | None] = mapped_column(ForeignKey("delivery_plan_versions.id", ondelete="RESTRICT"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    alternatives: Mapped[list["DeliveryRecoveryAlternative"]] = relationship(back_populates="proposal", cascade="all, delete-orphan")


class DeliveryRecoveryAlternative(Base):
    __tablename__ = "delivery_recovery_alternatives"
    __table_args__ = (
        UniqueConstraint("proposal_id", "option_no", name="uq_recovery_alternatives_option"),
        CheckConstraint("strategy IN ('backup_rider','route_split')", name="ck_recovery_alternatives_strategy"),
        CheckConstraint("added_distance_meters >= 0 AND estimated_completion_seconds >= 0 AND packet_count >= 0", name="ck_recovery_alternatives_metrics"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    proposal_id: Mapped[str] = mapped_column(ForeignKey("delivery_recovery_proposals.id", ondelete="RESTRICT"), index=True, nullable=False)
    option_no: Mapped[int] = mapped_column(Integer, nullable=False)
    strategy: Mapped[str] = mapped_column(String(24), nullable=False)
    rider_id: Mapped[str | None] = mapped_column(ForeignKey("riders.id", ondelete="RESTRICT"))
    target_delivery_run_id: Mapped[str | None] = mapped_column(ForeignKey("delivery_runs.id", ondelete="RESTRICT"))
    feasible: Mapped[bool] = mapped_column(Boolean, nullable=False)
    added_distance_meters: Mapped[int] = mapped_column(Integer, nullable=False)
    packet_count: Mapped[int] = mapped_column(Integer, nullable=False)
    capacity_after_assignment: Mapped[int | None] = mapped_column(Integer)
    estimated_completion_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    details_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    proposal: Mapped[DeliveryRecoveryProposal] = relationship(back_populates="alternatives")
    allocations: Mapped[list["DeliveryRecoveryAllocation"]] = relationship(back_populates="alternative", cascade="all, delete-orphan")


class DeliveryRecoveryAllocation(Base):
    __tablename__ = "delivery_recovery_allocations"
    __table_args__ = (
        UniqueConstraint("alternative_id", "delivery_task_id", name="uq_recovery_allocations_task"),
        CheckConstraint("sequence_no > 0", name="ck_recovery_allocations_positive_sequence"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    alternative_id: Mapped[str] = mapped_column(ForeignKey("delivery_recovery_alternatives.id", ondelete="RESTRICT"), index=True, nullable=False)
    delivery_task_id: Mapped[str] = mapped_column(ForeignKey("delivery_tasks.id", ondelete="RESTRICT"), nullable=False)
    target_delivery_run_id: Mapped[str] = mapped_column(ForeignKey("delivery_runs.id", ondelete="RESTRICT"), nullable=False)
    sequence_no: Mapped[int] = mapped_column(Integer, nullable=False)
    alternative: Mapped[DeliveryRecoveryAlternative] = relationship(back_populates="allocations")


class DeliveryRecoveryDecision(Base):
    __tablename__ = "delivery_recovery_decisions"
    __table_args__ = (
        UniqueConstraint("proposal_id", name="uq_recovery_decisions_proposal"),
        UniqueConstraint("source_system", "idempotency_key", name="uq_recovery_decisions_idempotency"),
        CheckConstraint("decision IN ('approved','rejected')", name="ck_recovery_decisions_choice"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    proposal_id: Mapped[str] = mapped_column(ForeignKey("delivery_recovery_proposals.id", ondelete="RESTRICT"), index=True, nullable=False)
    alternative_id: Mapped[str | None] = mapped_column(ForeignKey("delivery_recovery_alternatives.id", ondelete="RESTRICT"))
    decision: Mapped[str] = mapped_column(String(16), nullable=False)
    reviewed_by_user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    source_system: Mapped[str] = mapped_column(String(80), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class DeliveryEvent(Base):
    __tablename__ = "delivery_events"
    __table_args__ = (
        UniqueConstraint("id", "delivery_task_id", "delivery_plan_version_id", "delivery_plan_stop_id", name="uq_delivery_events_context"),
        UniqueConstraint("id", "order_id", name="uq_delivery_events_id_order"),
        Index(
            "uq_delivery_events_idempotency",
            "source_system",
            "idempotency_key",
            unique=True,
            sqlite_where=text("idempotency_key IS NOT NULL"),
            postgresql_where=text("idempotency_key IS NOT NULL"),
        ),
        Index(
            "uq_delivery_events_task_completion",
            "delivery_task_id",
            unique=True,
            sqlite_where=text("delivery_plan_stop_id IS NOT NULL AND event_type = 'delivered'"),
            postgresql_where=text("delivery_plan_stop_id IS NOT NULL AND event_type = 'delivered'"),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"), index=True, nullable=False)
    delivery_task_id: Mapped[str | None] = mapped_column(ForeignKey("delivery_tasks.id", ondelete="RESTRICT"), index=True)
    delivery_plan_version_id: Mapped[str | None] = mapped_column(ForeignKey("delivery_plan_versions.id", ondelete="RESTRICT"))
    delivery_plan_stop_id: Mapped[str | None] = mapped_column(ForeignKey("delivery_plan_stops.id", ondelete="RESTRICT"))
    route_stop_id: Mapped[str | None] = mapped_column(ForeignKey("route_stops.id"))
    actor_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    event_type: Mapped[str] = mapped_column(String(48), nullable=False)
    source_system: Mapped[str | None] = mapped_column(String(80))
    idempotency_key: Mapped[str | None] = mapped_column(String(160))
    details: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    delivery_task: Mapped[DeliveryTask | None] = relationship(back_populates="events")


class DeliveryEventItem(Base):
    __tablename__ = "delivery_event_items"
    __table_args__ = (
        UniqueConstraint("delivery_event_id", "order_item_id", name="uq_delivery_event_items_event_order_item"),
        CheckConstraint("delivered_quantity >= 0 AND delivered_packet_count >= 0", name="ck_delivery_event_items_nonnegative"),
        ForeignKeyConstraint(["delivery_event_id", "order_id"], ["delivery_events.id", "delivery_events.order_id"], name="fk_delivery_event_items_event_order"),
        ForeignKeyConstraint(["order_item_id", "order_id"], ["order_items.id", "order_items.order_id"], name="fk_delivery_event_items_item_order"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    delivery_event_id: Mapped[str] = mapped_column(ForeignKey("delivery_events.id", ondelete="RESTRICT"), index=True, nullable=False)
    order_item_id: Mapped[str] = mapped_column(ForeignKey("order_items.id", ondelete="RESTRICT"), nullable=False)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id", ondelete="RESTRICT"), nullable=False)
    delivered_quantity: Mapped[float] = mapped_column(Numeric(12, 3), nullable=False)
    delivered_packet_count: Mapped[int] = mapped_column(Integer, nullable=False)


class ProofOfDelivery(Base):
    __tablename__ = "proof_of_delivery"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    route_stop_id: Mapped[str] = mapped_column(ForeignKey("route_stops.id"), index=True, nullable=False)
    delivery_task_id: Mapped[str | None] = mapped_column(ForeignKey("delivery_tasks.id", ondelete="RESTRICT"), index=True)
    captured_by_user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    proof_type: Mapped[str] = mapped_column(String(32), nullable=False)
    storage_reference: Mapped[str | None] = mapped_column(Text)
    details: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class DeliveryProofRecord(Base):
    """New proof records link stable task identity to the exact plan placement."""

    __tablename__ = "delivery_proof_records"
    __table_args__ = (
        ForeignKeyConstraint(
            ["delivery_event_id", "delivery_task_id", "delivery_plan_version_id", "delivery_plan_stop_id"],
            ["delivery_events.id", "delivery_events.delivery_task_id", "delivery_events.delivery_plan_version_id", "delivery_events.delivery_plan_stop_id"],
            name="fk_delivery_proof_records_event_context",
        ),
        UniqueConstraint("source_system", "idempotency_key", name="uq_delivery_proof_records_idempotency"),
        UniqueConstraint("delivery_event_id", "content_hash", name="uq_delivery_proof_records_event_hash"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    delivery_task_id: Mapped[str] = mapped_column(ForeignKey("delivery_tasks.id", ondelete="RESTRICT"), nullable=False)
    delivery_event_id: Mapped[str] = mapped_column(String(36), nullable=False)
    delivery_plan_version_id: Mapped[str] = mapped_column(String(36), nullable=False)
    delivery_plan_stop_id: Mapped[str] = mapped_column(String(36), nullable=False)
    captured_by_user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    proof_type: Mapped[str] = mapped_column(String(32), nullable=False)
    storage_reference: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    source_system: Mapped[str] = mapped_column(String(80), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class ExceptionRecord(Base):
    __tablename__ = "exceptions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    route_id: Mapped[str | None] = mapped_column(ForeignKey("routes.id"), index=True)
    order_id: Mapped[str | None] = mapped_column(ForeignKey("orders.id"), index=True)
    delivery_task_id: Mapped[str | None] = mapped_column(ForeignKey("delivery_tasks.id", ondelete="RESTRICT"), index=True)
    delivery_run_id: Mapped[str | None] = mapped_column(ForeignKey("delivery_runs.id", ondelete="RESTRICT"), index=True)
    rider_id: Mapped[str | None] = mapped_column(ForeignKey("riders.id"))
    exception_type: Mapped[str] = mapped_column(String(48), nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="open", index=True, nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    resolution: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AuditEvent(Base):
    __tablename__ = "audit_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    actor_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(80), nullable=False)
    entity_id: Mapped[str | None] = mapped_column(String(36))
    details: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class LegacyMigrationRun(Base):
    """Audit record for an archive-first import from the legacy OptRoute database."""

    __tablename__ = "legacy_migration_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    source_revision: Mapped[str] = mapped_column(String(100), nullable=False)
    source_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    source_schema_json: Mapped[str] = mapped_column(Text, nullable=False)
    row_counts_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(80))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LegacyRecordArchive(Base):
    """Lossless, typed JSON archive of one source row; source data is never deleted."""

    __tablename__ = "legacy_record_archive"
    __table_args__ = (
        UniqueConstraint("migration_run_id", "source_table", "source_pk_json", name="uq_legacy_archive_source_record"),
        Index("ix_legacy_record_archive_source", "migration_run_id", "source_table"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    migration_run_id: Mapped[str] = mapped_column(ForeignKey("legacy_migration_runs.id", ondelete="RESTRICT"), nullable=False)
    source_table: Mapped[str] = mapped_column(String(120), nullable=False)
    source_pk_json: Mapped[str] = mapped_column(Text, nullable=False)
    row_json: Mapped[str] = mapped_column(Text, nullable=False)
    row_sha256: Mapped[str] = mapped_column(String(64), nullable=False)


class LegacyIdMapping(Base):
    """Explicit mapping from a legacy table/key to an archived or normalized row."""

    __tablename__ = "legacy_id_mappings"
    __table_args__ = (
        UniqueConstraint("migration_run_id", "source_table", "source_pk_json", "target_table", name="uq_legacy_id_mapping_source_target"),
        Index("ix_legacy_id_mappings_target", "migration_run_id", "target_table", "target_pk"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    migration_run_id: Mapped[str] = mapped_column(ForeignKey("legacy_migration_runs.id", ondelete="RESTRICT"), nullable=False)
    source_table: Mapped[str] = mapped_column(String(120), nullable=False)
    source_pk_json: Mapped[str] = mapped_column(Text, nullable=False)
    target_table: Mapped[str] = mapped_column(String(120), nullable=False)
    target_pk: Mapped[str] = mapped_column(String(160), nullable=False)
    mapping_reason: Mapped[str] = mapped_column(String(240), nullable=False)


class LegacyOperationalConversionRun(Base):
    """Auditable second stage that promotes selected archived rows into active tables."""

    __tablename__ = "legacy_operational_conversion_runs"
    __table_args__ = (UniqueConstraint("migration_run_id", "mapping_fingerprint", name="uq_legacy_conversion_run_config"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    migration_run_id: Mapped[str] = mapped_column(ForeignKey("legacy_migration_runs.id", ondelete="RESTRICT"), nullable=False)
    mapping_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    summary_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LegacyOperationalConversionRecord(Base):
    """Per-archive-record outcome, retaining an explainable blocked state."""

    __tablename__ = "legacy_operational_conversion_records"
    __table_args__ = (
        UniqueConstraint("conversion_run_id", "source_table", "source_pk_json", name="uq_legacy_conversion_source_record"),
        Index("ix_legacy_conversion_status", "conversion_run_id", "conversion_status", "source_table"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    conversion_run_id: Mapped[str] = mapped_column(ForeignKey("legacy_operational_conversion_runs.id", ondelete="RESTRICT"), nullable=False)
    source_table: Mapped[str] = mapped_column(String(120), nullable=False)
    source_pk_json: Mapped[str] = mapped_column(Text, nullable=False)
    conversion_status: Mapped[str] = mapped_column(String(16), nullable=False)
    target_table: Mapped[str | None] = mapped_column(String(120))
    target_pk: Mapped[str | None] = mapped_column(String(160))
    reason: Mapped[str] = mapped_column(Text, nullable=False)

