# Operational Data Conversion Plan

## Conversion boundary

Conversion is a second stage after the verified, read-only legacy archive import. It reads only `legacy_record_archive`, verifies each archived row SHA-256, and writes current entities plus a per-source-record outcome ledger in one target transaction. It never changes archive JSON, the legacy source, or production. Conversion requires a completed archive run and a target at Alembic head `20261222_0008`. A repeat with the same migration and mapping fingerprint is a verified no-op; target uniqueness/FK errors abort the transaction.

An optional reviewed JSON mapping file can select a customer's profile address when they have multiple addresses:

```json
{"customer_address_ids":{"31":32}}
```

With exactly one address the converter selects that address. Zero/multiple unresolved addresses block that customer. No coordinates, routes, facility types, packet counts or statuses are guessed.

## Legacy-to-current mapping inventory

| Legacy source | Current target/disposition | Key and relationship treatment | Transformation, validation and unresolved risk |
|---|---|---|---|
| `users` | `users` (archive stage) | Integer ID becomes its decimal string; role and exact password hash retained | Existing `LegacyIdMapping`; verified legacy Argon2 login path. Hub-inspector role does not exist in legacy. |
| `customers` | `customers` when valid address/account link exists | Source customer ID becomes string; `user_id` resolves to imported user | Exactly one address is automatic; multiple require explicit address map. No coordinates are set. Missing address or wrong-role linked user is blocked. |
| `addresses` | Selected address is represented in customer and per-order address snapshots; all rows remain archived | Source address IDs are retained in conversion audit and selection reason | Non-selected addresses remain blocked/archived. Address text is copied; no geocoding. |
| `products` | `products` | Integer ID becomes decimal string | SKU/name/unit/activity retained. Packet conversion is unknown; active order items have `packet_count=NULL`. SKU/ID conflicts abort the transaction. |
| `subscriptions`, `subscription_lines` | Archived, not active | Original IDs/FKs/checksum retained | Current subscription revision does not represent legacy weekdays; packet counts are required by its item schema. Needs approved calendar/unit conversion. |
| `areas`, `warehouses`, `warehouse_areas` | Archived, not active | Original integer/composite keys and FKs retained | No mapping to plant/DC/dark-store hierarchy or authoritative geographic service boundary. A warehouse is not assumed to be any facility type. |
| `riders` | `riders` when linked to an imported rider-role user | Source rider ID becomes decimal string; user FK maps to decimal string | Weight/volume capacities retained in `capacity_config`; availability is `unknown`. Rider without a matching account is blocked. |
| `rider_availability` | Archived, not active | Original rider/slot/weekday keys retained | Slot/timezone and availability calendar require explicit configuration. |
| `orders` | `orders`, `order_items`, `daily_order_snapshots`, `delivery_tasks` if all dependencies are valid | Source order/item IDs become decimal strings; stable task gets deterministic UUIDv5 ID | Historical draft/locked/planned/published/in_delivery states map to received because current route/run placement is unavailable; completed→delivered; failed→exception; cancelled→cancelled. Exact source status remains in immutable archive and snapshot requirements. Duplicate customer/date, invalid status, absent item/customer/product, fractional/nonpositive current-incompatible quantity, pre-existing target conflict or existing finalized date blocks the order. |
| `delivery_slots` | Archived | Source ID and local start/end retained | Current order window is not assigned because timezone/window policy is unresolved. |
| `plan_versions`, `plan_routes`, `plan_stops`, `plan_unassigned` | Archived | All source IDs and relationships remain recoverable | Legacy `plan_routes` are daily routes, not permanent Route IDs. No delivery run or plan-stop placement is generated without a permanent-route/DC crosswalk. |
| `rider_stop_events` | `delivery_events` when its order/task and actor were converted | Event ID retained as decimal string; stable task FK; original stop/order/outcome IDs retained in event details | Exact legacy plan context remains in details because current plan FKs cannot be resolved without route crosswalk. Unknown outcomes are namespaced `legacy:`. No event is created if its order or actor is unresolved. |
| `GPS positions` | No source table in audited legacy schema | N/A | No GPS rows are fabricated. |
| `proof of delivery` | No source table in audited legacy schema | N/A | No proof rows are fabricated. |
| `exceptions` | No source table in audited legacy schema | N/A | Failed order/event history is retained, but a new exception record is not invented. |
| `inventory_balances`, `inventory_reservations` | Archived | Source IDs, quantities, warehouse/product/order FKs retained | Inventory and reservation state semantics need reconciliation before active use. |
| `audit_events` | Archived | Source actor IDs remain linked through user mapping | Current action/entity vocabulary differs; raw audit details remain intact pending mapping. |
| `planning_jobs` | Archived | Source IDs and result references retained | Current optimizer provider/solver semantics differ; not recreated as current optimization jobs. |

## Conversion sequence and controls

1. Apply migrations only to a new `*_migration_stage` or `*_migration_test` target. Import and checksum the complete source archive first.
2. Review archive totals and construct address selections if needed. Never provide coordinates or facility/route assignments in this mapping file.
3. Run `python -m app.legacy_conversion` against the staged target. The converter verifies every archive checksum, creates the outcome ledger, converts in dependency order, and commits atomically.
4. Review `legacy_operational_conversion_records` by `conversion_status`, source table, and `reason`; compare counts with archive totals. “Blocked” means the row remains fully present in the archive.
5. Validate customers/products/orders/items/snapshots/tasks/events and foreign keys, then run API-level regression tests against the same disposable target.
6. A configuration change has a new fingerprint. Run it against a fresh staged target after review; do not try to merge a different mapping into a completed conversion.

## Active workflow boundary after this conversion

Converted orders can be inspected as orders with quantity and status history; snapshots and stable tasks are preserved. They are intentionally unassigned: there are no permanent routes, coordinates, DC/plant mappings, route polygons, delivery runs or plan-stop versions. The route optimizer therefore must refuse to plan these rows until authoritative facilities, coordinates, road-distance service and permanent route assignments are supplied through the dispatcher. Customer live position remains unavailable until actual device GPS is received. Legacy stop events are history only and do not imply proof of delivery.
