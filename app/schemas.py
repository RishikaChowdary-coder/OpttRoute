from datetime import date, time, datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field, model_validator


class TokenRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)


class UserView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    email: EmailStr
    role: str
    display_name: str


class TokenView(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserView


class HealthView(BaseModel):
    status: str
    app: str
    timezone: str
    locale: str
    currency: str
    order_cutoff_local: time


class AreaCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    city: str = Field(min_length=1, max_length=120)
    country_code: str = Field(default="IN", min_length=2, max_length=2)


class AreaView(BaseModel):
    id: int
    name: str
    city: str
    country_code: str
    active: bool


class WarehouseCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    address_label: str = Field(min_length=1, max_length=300)
    area_ids: list[int] = Field(min_length=1)
    loading_capacity_orders: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def unique_area_ids(self):
        if len(set(self.area_ids)) != len(self.area_ids):
            raise ValueError("area_ids must not contain duplicates")
        return self


class WarehouseView(BaseModel):
    id: int
    name: str
    address_label: str
    active: bool
    loading_capacity_orders: int | None
    area_ids: list[int]


class ProductCreate(BaseModel):
    sku: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=160)
    unit: str = Field(min_length=1, max_length=40)
    weight_grams: int = Field(default=0, ge=0)
    volume_ml: int = Field(default=0, ge=0)
    handling_class: str = Field(default="standard", min_length=1, max_length=60)


class ProductView(ProductCreate):
    id: int
    active: bool


class InventoryView(BaseModel):
    warehouse_id: int
    product_id: int
    on_hand: int
    reserved: int
    available: int


class InventoryUpdate(BaseModel):
    on_hand: int = Field(ge=0)


class CustomerCreate(BaseModel):
    display_name: str = Field(min_length=1, max_length=160)
    phone: str | None = Field(default=None, max_length=40)


class SubscriptionActiveUpdate(BaseModel):
    active: bool


class AddressCreate(BaseModel):
    area_id: int
    label: str = Field(min_length=1, max_length=80)
    address_text: str = Field(min_length=1, max_length=500)
    landmark: str | None = Field(default=None, max_length=240)
    instructions: str | None = Field(default=None, max_length=500)
    unattended_allowed: bool = False


class SlotCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    start_local: time
    end_local: time

    @model_validator(mode="after")
    def positive_duration(self):
        if self.start_local >= self.end_local:
            raise ValueError("end_local must be after start_local")
        if self.start_local.second or self.start_local.microsecond or self.end_local.second or self.end_local.microsecond:
            raise ValueError("delivery slot times must use whole-minute precision")
        return self


class SlotView(SlotCreate):
    id: int


class SubscriptionLineInput(BaseModel):
    product_id: int
    quantity: int = Field(gt=0)


class SubscriptionCreate(BaseModel):
    customer_id: int
    address_id: int
    slot_id: int
    weekdays: list[int] = Field(default_factory=lambda: list(range(7)))
    start_date: date
    end_date: date | None = None
    lines: list[SubscriptionLineInput] = Field(min_length=1)

    @model_validator(mode="after")
    def valid_dates_and_lines(self):
        if self.end_date is not None and self.end_date < self.start_date:
            raise ValueError("end_date must not precede start_date")
        ids = [line.product_id for line in self.lines]
        if len(ids) != len(set(ids)):
            raise ValueError("Each product may appear only once")
        if len(self.weekdays) != len(set(self.weekdays)) or any(day < 0 or day > 6 for day in self.weekdays):
            raise ValueError("weekdays must contain unique values from 0 (Monday) through 6 (Sunday)")
        if not self.weekdays:
            raise ValueError("At least one delivery weekday is required")
        return self


class SubscriptionView(BaseModel):
    id: int
    customer_id: int
    address_id: int
    slot_id: int
    active: bool
    weekdays: list[int]
    start_date: date
    end_date: date | None
    lines: list[SubscriptionLineInput]


class RiderCreate(BaseModel):
    display_name: str = Field(min_length=1, max_length=160)
    max_weight_grams: int = Field(gt=0)
    max_volume_ml: int = Field(gt=0)


class AvailabilityInput(BaseModel):
    slot_id: int
    weekday: int = Field(ge=0, le=6)
    available: bool = True


class RiderAvailabilitySet(BaseModel):
    availability: list[AvailabilityInput]

    @model_validator(mode="after")
    def unique_slot_weekday(self):
        keys = [(row.slot_id, row.weekday) for row in self.availability]
        if len(keys) != len(set(keys)):
            raise ValueError("Each slot and weekday pair may appear once")
        return self


class RiderView(BaseModel):
    id: int
    display_name: str
    max_weight_grams: int
    max_volume_ml: int
    active: bool
    availability: list[AvailabilityInput]


class RiderStopEventInput(BaseModel):
    client_event_id: str = Field(min_length=8, max_length=80)
    outcome: str = Field(pattern="^(completed|failed)$")
    note: str | None = Field(default=None, max_length=500)
    occurred_at: datetime


class OrderGenerateResult(BaseModel):
    delivery_date: date
    created: int
    skipped_existing: int
    order_ids: list[int]


class OrderLockBatchResult(BaseModel):
    delivery_date: date
    locked: int
    order_ids: list[int]


class OrderLineView(BaseModel):
    product_id: int | None
    product_name: str
    quantity: int
    unit: str


class OrderView(BaseModel):
    id: int
    source_subscription_id: int | None
    customer_id: int
    address_id: int
    delivery_date: date
    slot_id: int
    status: str
    locked_at: datetime | None
    assigned_warehouse_id: int | None
    address_text: str
    area_name: str | None
    landmark: str | None
    instructions: str | None
    unattended_allowed: bool | None
    lines: list[OrderLineView]


class WarehouseAssignmentInput(BaseModel):
    warehouse_id: int


class WarehouseAssignmentView(BaseModel):
    order_id: int
    warehouse_id: int
    status: str
    reserved_products: int


class PlanningJobCreate(BaseModel):
    delivery_date: date


class RiderOverrideInput(BaseModel):
    rider_id: int
    reason: str = Field(min_length=5, max_length=500)


class RiderAbsenceInput(BaseModel):
    reason: str = Field(min_length=5, max_length=500)


class RiderReplanInput(BaseModel):
    replacement_rider_id: int
    reason: str = Field(min_length=5, max_length=500)


class PlanningJobView(BaseModel):
    id: int
    delivery_date: date
    status: str
    travel_provider: str
    result_plan_version_id: int | None
    error_detail: str | None
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None


class PlanItemView(BaseModel):
    name: str
    quantity: int
    unit: str


class PlanStopView(BaseModel):
    order_id: int
    sequence: int
    planned_arrival: datetime
    address: str
    area: str | None
    landmark: str | None
    travel_from_previous_minutes: int
    distance_from_previous_units: int
    items: list[PlanItemView]


class PlanRouteView(BaseModel):
    id: int
    warehouse_id: int
    warehouse_name: str
    rider_id: int
    rider_name: str
    slot_id: int
    slot_name: str
    departure_local: datetime
    return_local: datetime
    total_distance_units: int
    route_duration_minutes: int
    stop_count: int
    total_weight_grams: int
    total_volume_ml: int
    stops: list[PlanStopView]


class PlanUnassignedView(BaseModel):
    order_id: int
    reason_code: str
    explanation: str
    details: dict


class PlanVersionView(BaseModel):
    id: int
    delivery_date: date
    version_number: int
    status: str
    solver_status: str
    travel_provider: str
    distance_unit: str
    total_distance_units: int
    total_route_minutes: int
    total_orders: int
    assigned_orders: int
    unassigned_orders: int
    routes: list[PlanRouteView]
    unassigned: list[PlanUnassignedView]
