"""Column signature from origin/feature/full-platform revision 0005.

This is intentionally strict. A live database with drift or locally added objects must be
reviewed and explicitly supported before this importer is allowed to read it.
"""

LEGACY_REVISION = "0005_active_planning_job_guard"
LEGACY_COLUMNS = {
    "users": {"id", "email", "password_hash", "role", "display_name", "active", "created_at"},
    "areas": {"id", "name", "city", "country_code", "active"},
    "warehouses": {"id", "name", "address_label", "active", "loading_capacity_orders"},
    "warehouse_areas": {"warehouse_id", "area_id"},
    "products": {"id", "sku", "name", "unit", "weight_grams", "volume_ml", "handling_class", "active"},
    "inventory_balances": {"id", "warehouse_id", "product_id", "on_hand", "reserved"},
    "customers": {"id", "user_id", "display_name", "phone"},
    "addresses": {"id", "customer_id", "area_id", "label", "address_text", "landmark", "instructions", "unattended_allowed"},
    "delivery_slots": {"id", "name", "start_local", "end_local"},
    "subscriptions": {"id", "customer_id", "address_id", "slot_id", "active", "weekdays", "start_date", "end_date"},
    "subscription_lines": {"id", "subscription_id", "product_id", "quantity"},
    "orders": {"id", "source_subscription_id", "customer_id", "address_id", "delivery_date", "slot_id", "assigned_warehouse_id", "status", "locked_at", "snapshot_area_id", "snapshot_area_name", "snapshot_address_text", "snapshot_landmark", "snapshot_instructions", "snapshot_unattended_allowed", "created_at"},
    "order_lines": {"id", "order_id", "product_id", "product_name_snapshot", "quantity", "unit_snapshot"},
    "riders": {"id", "user_id", "display_name", "max_weight_grams", "max_volume_ml", "active"},
    "rider_availability": {"id", "rider_id", "slot_id", "weekday", "available"},
    "inventory_reservations": {"id", "order_id", "warehouse_id", "product_id", "quantity", "status", "created_at"},
    "audit_events": {"id", "actor_user_id", "action", "object_type", "object_id", "details", "created_at"},
    "planning_jobs": {"id", "delivery_date", "requested_by_user_id", "status", "travel_provider", "result_plan_version_id", "error_detail", "created_at", "started_at", "completed_at"},
    "plan_versions": {"id", "planning_job_id", "delivery_date", "version_number", "status", "solver_status", "travel_provider", "distance_unit", "total_distance_units", "total_route_minutes", "total_orders", "assigned_orders", "unassigned_orders", "created_at"},
    "plan_routes": {"id", "plan_version_id", "warehouse_id", "slot_id", "rider_id", "departure_local", "return_local", "total_distance_units", "route_duration_minutes", "stop_count", "total_weight_grams", "total_volume_ml"},
    "plan_stops": {"id", "plan_version_id", "route_id", "order_id", "sequence", "planned_arrival", "travel_from_previous_minutes", "distance_from_previous_units", "weight_grams", "volume_ml"},
    "rider_stop_events": {"id", "stop_id", "order_id", "rider_user_id", "client_event_id", "outcome", "note", "occurred_at", "created_at"},
    "plan_unassigned": {"id", "plan_version_id", "order_id", "reason_code", "explanation", "details"},
}

LEGACY_TABLES = frozenset(LEGACY_COLUMNS) | {"alembic_version"}

LEGACY_PRIMARY_KEYS = {
    **{table: {"id"} for table in LEGACY_COLUMNS if table != "warehouse_areas"},
    "warehouse_areas": {"warehouse_id", "area_id"},
}

LEGACY_FOREIGN_KEYS = {
    ("warehouse_areas", "warehouse_id", "warehouses", "id"),
    ("warehouse_areas", "area_id", "areas", "id"),
    ("inventory_balances", "warehouse_id", "warehouses", "id"),
    ("inventory_balances", "product_id", "products", "id"),
    ("customers", "user_id", "users", "id"),
    ("addresses", "customer_id", "customers", "id"),
    ("addresses", "area_id", "areas", "id"),
    ("subscriptions", "customer_id", "customers", "id"),
    ("subscriptions", "address_id", "addresses", "id"),
    ("subscriptions", "slot_id", "delivery_slots", "id"),
    ("subscription_lines", "subscription_id", "subscriptions", "id"),
    ("subscription_lines", "product_id", "products", "id"),
    ("orders", "source_subscription_id", "subscriptions", "id"),
    ("orders", "customer_id", "customers", "id"),
    ("orders", "address_id", "addresses", "id"),
    ("orders", "slot_id", "delivery_slots", "id"),
    ("orders", "assigned_warehouse_id", "warehouses", "id"),
    ("orders", "snapshot_area_id", "areas", "id"),
    ("order_lines", "order_id", "orders", "id"),
    ("order_lines", "product_id", "products", "id"),
    ("riders", "user_id", "users", "id"),
    ("rider_availability", "rider_id", "riders", "id"),
    ("rider_availability", "slot_id", "delivery_slots", "id"),
    ("inventory_reservations", "order_id", "orders", "id"),
    ("inventory_reservations", "warehouse_id", "warehouses", "id"),
    ("inventory_reservations", "product_id", "products", "id"),
    ("audit_events", "actor_user_id", "users", "id"),
    ("planning_jobs", "requested_by_user_id", "users", "id"),
    ("plan_versions", "planning_job_id", "planning_jobs", "id"),
    ("plan_routes", "plan_version_id", "plan_versions", "id"),
    ("plan_routes", "warehouse_id", "warehouses", "id"),
    ("plan_routes", "slot_id", "delivery_slots", "id"),
    ("plan_routes", "rider_id", "riders", "id"),
    ("plan_stops", "plan_version_id", "plan_versions", "id"),
    ("plan_stops", "route_id", "plan_routes", "id"),
    ("plan_stops", "order_id", "orders", "id"),
    ("rider_stop_events", "stop_id", "plan_stops", "id"),
    ("rider_stop_events", "order_id", "orders", "id"),
    ("rider_stop_events", "rider_user_id", "users", "id"),
    ("plan_unassigned", "plan_version_id", "plan_versions", "id"),
    ("plan_unassigned", "order_id", "orders", "id"),
}
