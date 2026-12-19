# Legacy OptRoute PostgreSQL Migration Plan

## Decision

Do **not** apply the OpttRoute Alembic history in place to the old OptRoute database. The two histories are unrelated, and eight table names overlap with different columns and key types. The safe strategy implemented here is a staged import into a newly created OpttRoute database:

1. Keep the old database and API running as the rollback source.
2. Take and verify a PostgreSQL backup, restore it to an isolated staging database, and run the importer against that restored copy as a read-only source.
3. Apply the current OpttRoute migrations only to an empty target database whose name ends in `_migration_stage` or `_migration_test`.
4. Archive every legacy row and its schema/foreign-key metadata with typed JSON and SHA-256 row checksums. Write a source-to-archive ID map for every row.
5. Copy legacy users to the target `users` table, retaining the decimal text form of each integer ID, original email/name/role/activity/creation time, and exact password hash. Add a second ID mapping to the normalized `users` row.
6. Validate source and archive row counts, per-table counts, FK references, archive hashes, global fingerprint, mapping counts, and target user count in one target transaction.
7. Keep every other operational row in the archive until explicit facility, route, product/packet, and delivery-history crosswalks are approved. Do not infer them.

The archive is reversible in the sense that the legacy data and its original relationships can be reconstructed from the stored schema manifest, row JSON, and mappings. It is not a finished operational-data conversion. Cutover is blocked until the remaining mappings are implemented and tested.

## Audited source and target histories

The source model and migration files were read from the safe copy’s `origin/feature/full-platform` Git objects. Its head is `0005_active_planning_job_guard`; the source has 23 application tables and integer identity keys. Its user roles are constrained to `dispatcher`, `rider`, and `customer`.

The current target keeps the Phase 1 history and continues through `20261220_0006`; revisions `20261221_0007` and `20261222_0008` add archive/ID mapping and operational-conversion audit tables. The target has UUID-like `VARCHAR(36)` primary keys, separate operational entities, and a four-role check. The migration environment rejects the known legacy `users` signature and distinctive legacy-only planning tables rather than running current migrations against it.

Seven names overlap: `users`, `customers`, `products`, `orders`, `subscriptions`, `riders`, and `audit_events`. These are not compatible in place. For example, `users.id` is integer in legacy and `VARCHAR(36)` in current; legacy has `display_name`/`active`, current has `full_name`/`is_active`. The current `Order` and `Subscription` meanings also differ.

## Table-by-table disposition

Every source row is archived. Only `users` is also imported into an active target entity in the implemented stage.

| Legacy table | Primary key and important references | Implemented disposition | Active conversion still required |
|---|---|---|---|
| `users` | Integer `id`; email unique; role check; customer/rider/audit/planning/event references | Exact row archived; user imported with `str(id)`; hash preserved; role and user ID mapped | None for login identity; role-specific profiles still need conversion |
| `areas` | Integer `id`; unique name | Archived with keys and values | Geocoding/polygon crosswalk; legacy areas contain no route polygon coordinates |
| `warehouses` | Integer `id`; unique name | Archived | Operator mapping to plant, distribution centre, or dark store; do not infer facility type |
| `warehouse_areas` | Composite `(warehouse_id, area_id)`; cascading FKs | Archived; composite source key captured | Map warehouse and area to current facility/route service areas |
| `products` | Integer `id`; unique SKU; nonnegative weight/volume | Archived | Map units and packet conversion; map legacy dimensions to current operational product settings |
| `inventory_balances` | Integer `id`; unique warehouse/product; quantity check | Archived | Map warehouse/product IDs and reconcile stock semantics before operational import |
| `customers` | Integer `id`; optional unique `user_id` FK; `display_name`, phone | Archived, including user link; user ID mapping exists | Map addresses and customer profile. New model requires one address, legacy supports multiple |
| `addresses` | Integer `id`; customer and area FKs | Archived with text address/instructions | Select/map active address; no lat/lon exists, so no GPS or route coordinates can be derived |
| `delivery_slots` | Integer `id`; unique name; start/end time check | Archived | Map local delivery windows and timezone policy |
| `subscriptions` | Integer `id`; customer/address/slot FKs; weekdays/date range | Archived | Convert to versioned subscription revisions after address, window, and quantity-unit decisions |
| `subscription_lines` | Integer `id`; subscription/product FKs; unique product per subscription; positive quantity | Archived | Packet-count mapping and quantity conversion are required |
| `orders` | Integer `id`; customer/address/slot plus optional subscription/warehouse/area FKs; unique subscription/date; legacy status check | Archived verbatim, including original status and snapshots | Convert stable daily orders only after duplicate customer/date and status mapping review; current constraint is one order/customer/date |
| `order_lines` | Integer `id`; order FK; optional product FK; positive quantity; product/unit snapshots | Archived | Resolve null/unmatched product IDs and packet semantics; current order items require product FK |
| `riders` | Integer `id`; optional unique user FK; weight/volume capacity checks | Archived with user relationship | Map capacity units to current configurable capacity and link a current rider profile |
| `rider_availability` | Integer `id`; rider/slot FKs; unique rider/slot/weekday; weekday check | Archived | Map calendar/slot rules to current availability configuration |
| `inventory_reservations` | Integer `id`; order/warehouse/product FKs; unique order/product; status/quantity checks | Archived | Reconcile legacy reservation lifecycle with current fulfillment and manifest states |
| `audit_events` | Integer `id`; optional actor user FK; JSON details | Archived; actor IDs are resolvable through user map | Convert to current audit event only after action/entity mapping; source values remain intact |
| `planning_jobs` | Integer `id`; requested-user FK; status check; partial unique active date | Archived | Preserve as legacy planning history; map failures/provider semantics if needed |
| `plan_versions` | Integer `id`; unique planning job; unique date/version; status check | Archived | Cannot be made a current plan version without center, permanent-route, and stop crosswalks |
| `plan_routes` | Integer `id`; plan/warehouse/slot/rider FKs; unique plan/slot/rider | Archived as daily execution | Do not treat as permanent route ID. Needs an explicit route crosswalk |
| `plan_stops` | Integer `id`; plan/route/order FKs; unique plan/order and route/sequence | Archived with original sequence/timing | Map stable delivery tasks and exact plan-version context after route/order mappings |
| `rider_stop_events` | Integer `id`; stop/order/user FKs; unique client event ID | Archived; no event is synthesized | Convert only after stop/task/plan mappings; original event IDs/outcomes remain in archive |
| `plan_unassigned` | Integer `id`; plan/order FKs; unique plan/order | Archived | Map reason codes after plan/order mapping |

`alembic_version` is included in the archive manifest and must contain exactly the audited legacy head. Unknown tables, missing/extra columns, unexpected PK/FK graphs, changed integer key types, unsupported revision, and broken FK references cause refusal.

## Legacy constraints and relationships

The audited model has integer primary keys throughout, except composite `warehouse_areas(warehouse_id, area_id)`. Foreign-key chains include users→customers/riders/events/audit/planning; areas/warehouses/products→addresses, inventory, orders, and routes; customers→addresses/subscriptions/orders; subscriptions→lines/orders; plans→planning jobs/routes/stops/unassigned; and stops→rider stop events. The importer reflects this graph and checks each referenced row before reading data. It verifies the expected source PK and FK graph before import.

Notable legacy uniqueness/check rules include unique user email, area/warehouse name, product SKU, customer/rider user link, subscription-product, subscription-date order, plan date/version, plan/slot/rider, plan/order stop, route/sequence stop, rider client-event ID, and plan/order unassigned rows. Checks cover roles, order/planning/plan states, positive quantities, inventory balances, rider capacity, weekday ranges, and delivery-slot duration. The full reflected constraints and indexes are persisted in `source_schema_json` for review. Runtime preflight currently hard-checks table/column/PK/FK signatures and IDs; it does not hard-code every source check/index definition, which remains a documented drift-detection limitation.

## Target relationships and ID handling

- Legacy integer user IDs are copied as decimal strings, for example `17` → current `users.id = "17"`. No new identity is generated for an existing user.
- Exact original password hashes are copied. The current login verifies legacy Argon2 using `pwdlib` and rehashes only after a successful login. A wrong password leaves the stored hash unchanged.
- `legacy_record_archive` has one row per source table/key and stores typed original row JSON plus a hash.
- `legacy_id_mappings` maps every `(run, source_table, source_pk)` to its archive row; user source keys also map to the normalized `users` row.
- Foreign-key IDs inside each archived row retain their original values, while the schema manifest states which columns referenced which parent keys. The archive IDs/mappings allow later normalized imports without overloading colliding integer IDs.
- Legacy customers, products, subscriptions, orders, riders, plans, route stops, reservations, and events are not yet inserted into active OpttRoute tables. They are preserved in the archive rather than misrepresented as current operational records.

## Import checks, rerun, failure, and recovery

- Source is opened in a repeatable-read, read-only PostgreSQL transaction. The importer issues no source DDL/DML.
- Source and target must be different databases. The target must be named `*_migration_test` or `*_migration_stage` and already at revision `20261222_0008`.
- The target users table must be empty. Case-insensitive duplicate email and unmapped roles abort.
- A migration UUID is unique. The source fingerprint covers every table/key/row. A completed rerun is a verified no-op. Reusing an ID after source changes is rejected.
- Archive rows, ID maps, and imported users share one target transaction. On error, those writes roll back; a separate redacted failure status is retained. A process interruption leaves `running`; a same-source retry can resume only when no archive rows were committed.
- Counts are checked per table and in total. Archive content and per-row hashes are checked, each archived row has an archive ID map, user maps match imported users, and source FK references are validated.
- Recovery is by restoring the staging target from its pre-import backup or recreating that **disposable/staging target only** and rerunning with a reviewed migration ID. The source is never rolled back because it is never changed.

## Unresolved blockers before operational cutover

1. Provide a verified database backup/restore and a read-only source account; the actual live schema has not been inspected in this environment.
2. Approve warehouse→plant/distribution-centre/dark-store hierarchy and legacy `plan_routes`→permanent-route crosswalks.
3. Define customer/address selection and obtain real coordinates from an authoritative source. Legacy addresses contain no GPS coordinates.
4. Define each product’s packet conversion and confirm capacity units.
5. Resolve legacy status semantics and duplicate customer/date orders before creating current `orders`.
6. Convert legacy plans/stops/events into stable tasks and versioned stops without losing completion/proof history. Current old source has stop events, but no GPS positions, proof-of-delivery, or exception table. Any extra live tables fail strict table-set validation until reviewed.
7. Import customer/rider profiles and relationships into current tables so those roles can use their role-specific APIs. The current staged importer only makes existing accounts/authentication available.
8. Test full source constraints/types/indexes on a representative PostgreSQL restore; the importer currently hard-checks columns, integer PKs, and FK graph, while persisting (but not enforcing) the rest of the source schema manifest.
9. Decide JWT signing-key continuity and session invalidation. Password hashes can continue; existing bearer tokens work only if the target validates with the legacy signing key and claim compatibility.

**Cutover remains prohibited until these items are resolved, the operational conversion is implemented, and all PostgreSQL integration/regression tests pass.**

## Conversion update (revision 0008)

The earlier “only users are imported” disposition describes the archive stage, not the second-stage converter. `backend/app/legacy_conversion.py` now promotes only products, customers with a valid selected address/account, rider profiles with rider accounts, non-conflicting orders/order items, immutable daily order snapshots, stable delivery tasks, and legacy rider stop events. Every archived row receives a converted or blocked outcome in `legacy_operational_conversion_records`. Archive rows are checksum-verified and left unchanged. The mapping/config fingerprint and deterministic identity make same-configuration retries no-ops; conflicting integrity writes roll back.

The converter does not create operational facilities, permanent routes, polygons, delivery runs or current plan stops. Old daily plan routes are not permanent routes. It does not create GPS, proof, or exception records; the audited source has no such rows/tables. Orders without valid address/customer/product data, customer/date duplicates, unresolved actor identities and incompatible quantities stay archived and are given a blocked reason. Historical nonterminal order states map to `received` while the exact old status stays in the snapshot/archive; completed/failed/cancelled remain terminal. Subscriptions remain archived because the current revision lacks legacy weekdays and packet conversions. The converter has not yet been executed against a disposable database in this environment, so its implementation is unverified.
