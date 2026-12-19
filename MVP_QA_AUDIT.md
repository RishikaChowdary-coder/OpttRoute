# OpttRoute MVP QA Audit

Audit date: 2026-12-19. Scope: current safe copy `/tmp/OpttRoute-safe-work`; source inspection only unless explicitly listed under executed checks. The original project and live PostgreSQL were not accessed.

## Repository and architecture

- Backend: FastAPI, SQLAlchemy 2, Alembic, Pydantic settings/schemas, SQLite and PostgreSQL URL support.
- Frontend: React 18, TypeScript, Vite, Tailwind, React Router, Leaflet/React-Leaflet.
- Optimization: OR-Tools solver with an OSRM table API road-distance/time provider; no straight-line fallback.
- Live updates: FastAPI WebSocket manager, currently process-local.
- Data migration: additive Alembic revisions through `20261222_0008`; immutable archived legacy source rows plus a staged conversion service and per-row audit ledger.
- Tests: backend unit/API/SQLite integration tests; opt-in disposable PostgreSQL compatibility tests; a shared workflow test is explicitly skipped because its ASGI sync threadpool hangs on Python 3.14.

## Current workflow assessment

| Role/workflow | Source evidence | QA conclusion |
|---|---|---|
| Dispatcher | Authenticated APIs for facilities, routes/polygons, customers, products, subscriptions, orders, finalization, optimization, plan activation/assignment, manifests, overview, GPS positions, exceptions and recovery | Implemented in source; no browser/API execution in this environment. Some write operations are restricted to dispatcher while hub inspector shares read/operational permissions. |
| Hub inspector | Shares manager dashboard and several operational APIs; can confirm packet pickup; recovery decision is dispatcher-only | Partial role-specific separation. Confirm Sid's Farm permission policy before operational use. |
| Rider | Role-authenticated assigned run/task endpoints, actual browser geolocation opt-in, confirmation/failure, image upload and proof references | Implemented in source; no actual device/API test. Multiple-run GPS UI currently starts sharing against the first assignment only. |
| Customer | Authenticated order tracking enforces customer ownership; UI shows task status and actual received GPS only | Implemented in source; no browser/API test. No ETA is calculated; location is clearly unavailable without GPS. |
| Plan optimization | Real task snapshots, configured packet capacity/time windows, OR-Tools, OSRM road matrix, persisted proposed version/stops | Source implementation only. Requires actual customer/depot coordinates and reachable configured OSRM provider; does not model live traffic. Normal planning creates one vehicle route per permanent route; multi-rider splitting is not implemented. |
| Absence recovery | Backup rider selection first, then feasible road-matrix route split proposal, dispatcher decision, versioned plan/task preservation | Source implementation only. Not independently executed. |
| Legacy conversion | Verified archived source converted only where current fields map; blocked row ledger | Code and tests added; no conversion test could be run. Routes/facilities/subscriptions/GPS/POD/exceptions remain blocked or absent. |

## Concrete fixes made during this QA pass

1. WebSocket bearer credentials moved from the URL to the first data frame; sockets are closed at JWT expiry. URL tokens can leak through reverse-proxy/access logs. Frontend now handles expired-session responses from the shared API and proof-upload path by clearing session state.
2. WebSocket regression test added for URL-token rejection and first-frame authentication.
3. PBKDF2 hash verification now rejects oversized encodings, malformed salt/digest sizes, and work factors outside 100,000–2,000,000 rounds to prevent corrupt stored values from causing unbounded CPU work. A regression test covers extreme iteration values.
4. GPS staleness calculation now normalizes timezone-aware device timestamps to UTC rather than replacing the timezone and changing the instant.
5. Idempotency key reuse now returns 409 when the key belongs to a different finalization, plan activation, rider assignment, delivery task/actor, proof payload/task/actor, recovery run, or recovery proposal. Regression tests added for finalization and delivery key reuse.
6. Compose no longer connects to the legacy external `optroute_default` network or its `db` service. It now defines a uniquely named QA Postgres service/volume and localhost API port to prevent accidental live database use.

## Data and migration risks

- The source migration is not a production-database migration; it requires a restored, read-only source copy and a separate empty target at current Alembic head.
- Migration `0008` and the conversion service have not run in this environment. SQLite/PostgreSQL behavior, foreign keys, and retry semantics remain unverified.
- Converted orders have no route assignment/coordinates/packet count where legacy lacks those facts. They are not ready for optimization or rider execution.
- Full legacy day plan, subscriptions, facility hierarchy, inventory, and rider availability remain in the archive with blocked reasons. Legacy source has no actual GPS, proof-of-delivery, or exceptions tables.
- Alembic downgrade intentionally refuses; recovery is restore/recreate of a disposable/staged target from backup, not destructive downgrade.

## Frontend and environment findings

- Frontend uses authenticated API requests, session-scoped token storage, loading/error/empty states, opt-in real device geolocation and Leaflet maps. The map requires OpenStreetMap tile network access. Session storage remains readable to same-origin JavaScript, so XSS prevention is important.
- No static mock API fallback was found in the role screens inspected. `seed_demo.py` explicitly labels its synthetic facility/customer/polygon/product records and does not create GPS or delivery status events.
- The repository Compose setup previously referenced the existing `optroute_default` network and development database credentials. It now declares a separate `optroute-safe-qa` PostgreSQL service/volume, has no external network, and binds API port 18000 on localhost; YAML isolation was parsed statically, but no container was started.
- Runtime rendering, TypeScript compilation, API connectivity and responsive browser behavior were not verified.
- Current container reports Python 3.14; pytest and project packages are absent. Podman cannot access its runtime socket, `psql` is absent, and Node/npm reports WSL 1 unsupported.

## QA verdict

The source contains a broad integrated MVP, but it is not demonstrated as an end-to-end usable application in this environment. It is **not ready for a controlled deployment rehearsal** until Python backend tests, disposable PostgreSQL migration/conversion tests, frontend type/build checks, and role workflows run successfully in a supported environment. See `MVP_TEST_RESULTS.md`, `SECURITY_AUDIT.md`, and `DEPLOYMENT_RUNBOOK.md`.
