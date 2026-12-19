# MVP Workflow Status

Status is based on source inspection and static checks in this safe copy. The current environment lacks Python project dependencies, PostgreSQL/Podman runtime access, and usable Node/npm; runtime claims below are not test claims.

## Implemented in source (runtime validation pending)

- FastAPI authentication, four-role authorization, dispatcher/hub-inspector endpoints, rider delivery endpoints, customer-owned order tracking endpoint, and CORS middleware.
- SQLAlchemy/Alembic current domain models for facilities, permanent routes/polygons, customer assignment, subscriptions, orders/snapshots, stable tasks, delivery runs, versioned plans/stops, rider assignment, manifests, events, proof records, GPS, exceptions and recovery proposals.
- Operational REST API for facilities/customers/products/subscriptions/orders, finalization, optimization, assignments/manifests, rider task delivery/failure/proof/GPS, customer tracking and dispatcher overview/positions/exceptions.
- OR-Tools route sequencing uses a road-matrix provider abstraction and OSRM-compatible provider. It fails closed if the provider URL, actual coordinates, or depot coordinates are unavailable; it does not use straight-line distance.
- GPS API accepts rider device updates with idempotency identity; customer tracking returns available last position/timestamps/staleness and does not synthesize positions.
- Archive migration verifies an audited legacy schema/revision and preserves all rows as typed checksummed JSON. It copies users with their integer identity represented as a string and preserves the password hash.
- New second-stage conversion supports active product/customer/rider/order/item/snapshot/task/event conversion with an explicit per-row converted/blocked ledger. The original archive stays immutable. This code has not been run in the current environment.
- React/Vite interface source contains dispatcher, hub inspector, rider and customer role views and calls the shared API client/WebSocket module.

## Partial or blocked

- Legacy orders can be promoted only when customer/address/product links are resolvable and no uniqueness conflict exists. Imported orders remain unassigned with null coordinates/packet counts where unknown.
- Legacy subscriptions, facilities, warehouse-area membership, permanent routes, polygon assignments, daily runs, versioned plan stops and plan unassigned rows remain archived pending business crosswalks.
- Legacy stop events are linked to a converted stable task and retain source plan/stop IDs in event details; they are not represented as current plan-stop events.
- Legacy schema has no GPS positions, proof-of-delivery records or exception rows. These are not invented. Current device GPS/proof APIs still require runtime and storage validation.
- Actual end-to-end browser/backend workflows, permissions, WebSocket delivery, proof upload, OSRM/OR-Tools optimization, and recovery approval are not validated here.
- No actual Sid's Farm facility, permanent route, customer coordinates, rider availability, product packet conversion, road provider, or live orders are supplied in the safe copy. No operational demo seed is treated as real.

## Current workflow readiness

| Workflow | Source status | Evidence status |
|---|---|---|
| Dispatcher overview and route/exception endpoints | Implemented in source | Not runtime-tested here |
| Dispatcher route optimization | Implemented with actual road-matrix provider requirement | Not runtime-tested; no configured provider/operational coordinates |
| Rider assigned tasks, confirm/fail, GPS, proof endpoints | Implemented in source | Not runtime-tested here |
| Customer-owned tracking and last-known GPS handling | Implemented in source | Not runtime-tested here; no real GPS supplied |
| WebSocket events | Implemented in source | Not runtime-tested here |
| Legacy-to-active subset conversion | Implemented in source and migration 0008 | Not executed against PostgreSQL or SQLite test DB here |
| Full legacy operational cutover | Incomplete | Blocked by source data ambiguity and absent disposable PostgreSQL validation |

The application and migration conversion are **not deployment-ready**. See `DEPLOYMENT_READINESS.md` for environment blockers and repeatable validation commands.
