# Architecture Proposal

## Status
Proposed for a hackathon starting from an empty repository. Confirm choices as implementation begins; do not treat this proposal as an existing architecture.

## Shape
Use a modular monolith with a single backend API, relational database, and web client. Keep domain boundaries clean so planning can be moved into a separate worker later if scale requires it. Avoid microservices and heavyweight infrastructure without a demonstrated need.

The initial dispatcher client is dependency-free HTML, CSS, and JavaScript served by FastAPI. This avoids a frontend package toolchain in the hackathon environment; it can be replaced by React/TypeScript when a Node package manager is available and the workflow is validated.

## Suggested stack
- API: Python, FastAPI, Pydantic, SQLAlchemy.
- Database: PostgreSQL with PostGIS where available; use migrations.
- Planning: isolated optimization module using OR-Tools for multi-depot routing, weight/volume capacity, time windows, rider uniqueness, shared inventory, and warehouse throughput constraints.
- Background jobs: start with a simple worker/job mechanism; add a broker only if asynchronous workloads require it.
- Web: React and TypeScript, responsive dispatcher and rider views.
- Local development: document a portable local setup; Docker Compose is a candidate, not a hosting decision.

## Backend modules
Identity/access; customers/subscriptions/orders; geography; warehouses/inventory; riders/availability; planning/optimization; route execution/delivery events; exceptions; audit/reporting; notifications.

## Planning flow
1. Validate planning date, locked order snapshot, inventory, warehouses, areas, slots, and rider availability.
2. Build feasible warehouse/order and rider/route options; gather travel-time data through a provider interface.
3. Solve with explicit hard constraints and configurable objective weights.
4. Persist plan version, assignments, diagnostics, and job result atomically.
5. Require configured approval before publication; publish idempotently and notify affected interfaces.

## Routing and synthetic data
Use a provider abstraction. The configured `synthetic_test_matrix_v1` provider produces deterministic virtual values for test/demo planning only. It uses no coordinates and describes no actual roads, distances, or ETAs. The objective combines provider distance/time values and a configurable route activation penalty. Hyderabad is the initial demo region, not a hardcoded optimization boundary. Real road routing remains unintegrated; plans expose the provider name and distance unit. Never describe synthetic values as real routes or live GPS.

## Data consistency and security
Use transactions for stock reservations and plan publication, optimistic concurrency for dispatcher edits, role-scoped APIs, audit records, idempotency keys for retried actions, and minimal rider-location exposure. The current planning job runner uses an in-process background task and is not durable across process restarts. Backend owns assignments, statuses, and ETA ranges.

## Deployment
Unknown. Keep environment configuration external, document local startup first, and avoid coupling to a cloud provider. Production security, privacy, reliability, and operational acceptance are out of scope until a target environment and policies are chosen.
