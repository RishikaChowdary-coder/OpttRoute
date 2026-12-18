# Data Model Proposal

This is a conceptual model for discussion, not a migration or finalized schema. Use stable IDs, timestamps, explicit statuses, and tenant/operator scope if multi-operator hosting becomes a requirement.

## Reference entities
- **Organization / OperatingConfig:** locale (initial demo `en-IN`), timezone (initial demo `Asia/Kolkata`), currency (INR), configurable cutoff, slots, objective weights, approval and proof policies.
- **Area:** name, geometry or external boundary reference, active status. Areas are operational planning units; city is descriptive metadata.
- **Warehouse:** location, status, operating hours, supported areas, loading/throughput constraints.
- **Product / InventoryBalance:** SKU, unit, weight, volume, handling constraints; warehouse on-hand, reserved, and available quantities.
- **Customer / Address:** contact reference, structured address, geocoding status/coordinates, delivery instructions, unattended-delivery preference. Restrict access to personal data.
- **Subscription / SubscriptionLine:** customer, products and quantities, selected weekdays, effective dates, preferred slot.
- **Order / OrderLine / OrderSnapshot:** delivery date, source subscription, address and area snapshot, requested slot/window, item quantities, lock timestamp, immutable locked inputs and status.
- **DeliverySlot:** configurable local start/end, service date and applicable policy.
- **Rider / VehicleCapacity / RiderAvailability:** active status, carrying limits and restrictions, declared availability by date/slot, absence status.
- **PlanningJob / PlanVersion:** inputs/config version, job state, diagnostics, objective metrics, created/approved/published timestamps and actor.
- **WarehouseAssignment / RiderAssignment / Route / RouteStop:** plan version, order, warehouse, rider, ordered stops, expected arrival ranges, feasibility evidence. Enforce no duplicate active assignment per order/plan.
- **PlanUnassigned:** plan version, order, stable reason code, and diagnostic detail for every infeasible or dropped order.
- **DeliveryEvent / Proof:** append-only outcome events with actor/time/reason and configured proof references.
- **AuditEvent / IdempotencyRecord / NotificationOutbox:** trace changes and support safe retries and eventual notifications.

## Key invariants
- Locked order inputs are immutable; post-lock changes are explicit amendments or later plan versions.
- Inventory reservation cannot exceed available stock.
- Subscription order generation is unique per source subscription and delivery date.
- A rider assignment is valid only for declared availability and capacity.
- Every plan input order is assigned or represented by an explicit unassigned diagnostic.
- Completed deliveries are immutable to re-optimization.
- Published plan versions are retained for history; changes create a new version.
- A plan job records the named routing provider; synthetic test distance units must never be interpreted as physical distance.
- Store event timestamps in UTC and interpret configured operating times in the organization's timezone.

## Open schema decisions
Whether orders can split between warehouses/riders, inventory reservation lifecycle, address geocoding source, proof retention, operator tenancy, and exact PostGIS deployment support.
