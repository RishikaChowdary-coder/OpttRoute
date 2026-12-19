from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Record(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class FacilityCreate(BaseModel):
    facility_code: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=160)
    facility_type: Literal['plant', 'distribution_centre', 'dark_store']
    parent_facility_id: str | None = None


class FacilityOut(Record):
    id: str
    facility_code: str
    name: str
    facility_type: str
    parent_facility_id: str | None
    is_active: bool


class RouteCreate(BaseModel):
    route_code: str = Field(min_length=1, max_length=80)
    dark_store_id: str


class RouteOut(Record):
    id: str
    route_code: str
    dark_store_id: str
    is_active: bool
    active_polygon: dict[str, Any] | None = None
    active_polygon_version_id: str | None = None


class PolygonCreate(BaseModel):
    polygon_geojson: dict[str, Any]
    change_reason: str | None = Field(default=None, max_length=1000)

    @field_validator('polygon_geojson')
    @classmethod
    def polygon_only(cls, value):
        if value.get('type') != 'Polygon' or not isinstance(value.get('coordinates'), list):
            raise ValueError('Expected a GeoJSON Polygon')
        return value


class CustomerCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    phone: str | None = Field(default=None, max_length=32)
    address: str = Field(min_length=1)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    delivery_instructions: str | None = None
    user_id: str | None = None
    is_demo_data: bool = False


class CustomerOut(Record):
    id: str
    name: str
    phone: str | None
    address: str
    latitude: float | None
    longitude: float | None
    delivery_instructions: str | None
    is_demo_data: bool


class RouteAssignmentRequest(BaseModel):
    route_id: str
    polygon_version_id: str | None = None
    valid_from: date
    assignment_source: Literal['manual', 'polygon', 'correction'] = 'manual'


class RiderCreate(BaseModel):
    user_id: str
    availability: Literal['available', 'unavailable', 'unknown'] = 'unknown'
    capacity_config: dict[str, Any] = Field(default_factory=dict)


class RiderAvailabilityUpdate(BaseModel):
    availability: Literal['available', 'unavailable', 'unknown']
    capacity_config: dict[str, Any] | None = None


class ProductCreate(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=160)
    quantity_unit: str = Field(min_length=1, max_length=32)


class ProductOut(Record):
    id: str
    sku: str
    name: str
    quantity_unit: str
    is_active: bool


class SubscriptionLineInput(BaseModel):
    product_id: str
    quantity: Decimal = Field(gt=0, max_digits=12, decimal_places=3)
    quantity_unit: str = Field(min_length=1, max_length=32)
    packet_count: int = Field(ge=0)


class SubscriptionCreate(BaseModel):
    customer_id: str
    effective_from: date
    effective_to: date | None = None
    items: list[SubscriptionLineInput] = Field(min_length=1)


class SubscriptionOut(BaseModel):
    id: str
    customer_id: str
    status: str
    revision_id: str
    version_no: int


class OrderLineInput(BaseModel):
    product_id: str
    quantity: Decimal = Field(gt=0, max_digits=12, decimal_places=3)
    packet_count: int = Field(ge=0)


class OrderCreate(BaseModel):
    customer_id: str
    delivery_date: date
    address_snapshot: str = Field(min_length=1)
    window_start: str | None = Field(default=None, pattern=r'^([01]\d|2[0-3]):[0-5]\d$')
    window_end: str | None = Field(default=None, pattern=r'^([01]\d|2[0-3]):[0-5]\d$')
    items: list[OrderLineInput] = Field(min_length=1)

    @model_validator(mode="after")
    def ordered_window(self):
        if self.window_start and self.window_end and self.window_end < self.window_start:
            raise ValueError("window_end must follow window_start")
        return self


class FinalizationRequest(BaseModel):
    service_date: date
    source_system: str = Field(default='dispatcher-api', min_length=1, max_length=80)
    idempotency_key: str = Field(min_length=1, max_length=160)
    correction_of_batch_id: str | None = None


class SnapshotOut(BaseModel):
    id: str
    order_id: str
    revision_no: int
    customer_snapshot: dict[str, Any]
    route_snapshot: dict[str, Any]
    distribution_requirements: dict[str, Any]
    items: list[dict[str, Any]]


class FinalizationOut(BaseModel):
    id: str
    service_date: date
    revision_no: int
    status: str
    idempotent_replay: bool = False
    snapshot_count: int


class OptimizeRequest(BaseModel):
    distribution_centre_id: str
    service_date: date
    source_system: str = Field(default='dispatcher-api', min_length=1, max_length=80)
    idempotency_key: str = Field(min_length=1, max_length=160)
    packet_capacity: int | None = Field(default=None, ge=1, le=10000)
    delivery_window_start: str | None = Field(default=None, pattern=r'^([01]\d|2[0-3]):[0-5]\d$')
    delivery_window_end: str | None = Field(default=None, pattern=r'^([01]\d|2[0-3]):[0-5]\d$')

    @model_validator(mode="after")
    def ordered_window(self):
        if self.delivery_window_start and self.delivery_window_end and self.delivery_window_end < self.delivery_window_start:
            raise ValueError("delivery_window_end must follow delivery_window_start")
        return self


class PlanApproval(BaseModel):
    idempotency_key: str = Field(min_length=1, max_length=160)


class ManifestPickup(BaseModel):
    picked_packet_counts: dict[str, int] = Field(default_factory=dict)


class RiderAbsenceRequest(BaseModel):
    source_system: str = Field(default="dispatcher-api", min_length=1, max_length=80)
    idempotency_key: str = Field(min_length=1, max_length=160)
    absence_reason: str = Field(min_length=1, max_length=2000)


class RecoveryDecisionInput(BaseModel):
    decision: Literal['approved', 'rejected']
    alternative_id: str | None = None
    idempotency_key: str = Field(min_length=1, max_length=160)
    reason: str | None = Field(default=None, max_length=2000)


class GPSInput(BaseModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    accuracy_meters: float | None = Field(default=None, ge=0)
    recorded_at: datetime
    device_id: str = Field(min_length=1, max_length=100)
    device_event_id: str = Field(min_length=1, max_length=160)
    delivery_run_id: str | None = None

    @field_validator("recorded_at")
    @classmethod
    def require_timezone(cls, value):
        if value.tzinfo is None:
            raise ValueError("recorded_at must include a timezone")
        return value


class DeliveredItemInput(BaseModel):
    order_item_id: str
    delivered_quantity: Decimal = Field(gt=0, max_digits=12, decimal_places=3)
    delivered_packet_count: int = Field(ge=0)


class DeliveryConfirmation(BaseModel):
    idempotency_key: str = Field(min_length=1, max_length=160)
    occurred_at: datetime
    note: str | None = Field(default=None, max_length=2000)
    delivered_items: list[DeliveredItemInput] = Field(min_length=1)

    @field_validator("occurred_at")
    @classmethod
    def require_timezone(cls, value):
        if value.tzinfo is None:
            raise ValueError("occurred_at must include a timezone")
        return value


class DeliveryFailure(BaseModel):
    idempotency_key: str = Field(min_length=1, max_length=160)
    occurred_at: datetime
    reason: Literal["customer_unavailable", "address_issue", "access_issue", "customer_declined", "other"]
    note: str | None = Field(default=None, max_length=2000)

    @field_validator("occurred_at")
    @classmethod
    def require_timezone(cls, value):
        if value.tzinfo is None:
            raise ValueError("occurred_at must include a timezone")
        return value


class ProofInput(BaseModel):
    idempotency_key: str = Field(min_length=1, max_length=160)
    proof_type: Literal['photo', 'signature', 'recipient_confirmation', 'other']
    storage_reference: str = Field(min_length=1, max_length=2048)
    content_hash: str = Field(min_length=16, max_length=128)
    captured_at: datetime

    @field_validator("captured_at")
    @classmethod
    def require_timezone(cls, value):
        if value.tzinfo is None:
            raise ValueError("captured_at must include a timezone")
        return value


class OperationalSettingInput(BaseModel):
    value: dict[str, Any]
    description: str = Field(min_length=1)


class TrackingOut(BaseModel):
    order_id: str
    delivery_task_id: str
    status: str
    rider_name: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    position_recorded_at: datetime | None = None
    position_received_at: datetime | None = None
    gps_stale: bool | None = None
    eta: datetime | None = None
    is_demo_data: bool = False
