# OptRoute

Hackathon foundation for a multi-area, multi-warehouse delivery planning platform. The initial demo context is Hyderabad, India (INR, `Asia/Kolkata`). All seed data is synthetic and has no real map coordinates.

## Run locally with Docker

1. Copy `.env.example` to `.env` and replace `JWT_SECRET` with a long random value before sharing the app.
2. Start the API and PostgreSQL: `docker compose up --build`.
3. Open [http://localhost:8000/docs](http://localhost:8000/docs) for the API, or [http://localhost:8000/health](http://localhost:8000/health) for service status.

The API container runs Alembic migrations and inserts deterministic demo records on startup. PostgreSQL data is stored in the `optroute_db` Docker volume. `docker compose down -v` deletes that local database volume and resets demo data.

## Demo accounts

All demo accounts use the password `DemoOnly!234` by default. Override it with `DEMO_PASSWORD` in `.env` before first startup. Accounts are explicitly synthetic; change secrets before exposing this application beyond a private local demo.

| Role | Email |
|---|---|
| Dispatcher | `dispatcher@optroute.demo` |
| Riders | `rider1@optroute.demo` through `rider4@optroute.demo` |
| Customers | `customer1@optroute.demo` through `customer4@optroute.demo` |

Authenticate at `POST /api/v1/auth/token` with JSON `{"email":"dispatcher@optroute.demo","password":"DemoOnly!234"}`. Use the returned bearer token for `GET /api/v1/me` and role-scoped routes.

## Dispatcher workspace

Start the Docker stack, then open [http://localhost:8000/dispatcher](http://localhost:8000/dispatcher) and sign in with the dispatcher demo account above. The workspace shows orders, warehouse coverage and stock, rider capacity/availability, saved plan versions, route stops, and infeasibility reasons. Generate a plan after the order cutoff; inspect exceptions, optionally assign a different eligible rider with a required reason, then approve a complete draft plan.

Riders sign in at [http://localhost:8000/rider](http://localhost:8000/rider) using one of the seeded rider accounts. The rider workspace only returns routes assigned to that rider on approved or published plans. It includes stop details and a navigation handoff, plus delivered/failed actions. Stop events require a client event ID and are safely replayable; failed delivery requires a note.

Customers sign in at [http://localhost:8000/customer](http://localhost:8000/customer) using their seeded customer account to see only their own order statuses. ETA ranges are indicative, fixed-width estimates from the synthetic demo route and are not live traffic predictions. On an approved dispatcher plan, select an eligible rider and use **Create replacement version** to record the absence reason and create a new draft plan. The replacement version preserves every stop, including completed stops, and changes the absent rider assignment. Review and approve it to supersede the prior active plan. This recovery flow retains the original stop order and ETA estimates; it does not rerun route optimization or use live traffic.

## Generate a demo plan

1. Sign in as the demo dispatcher in `/docs` and authorize with the returned bearer token.
2. After the configured 22:00 local cutoff, lock the next day's draft orders with `POST /api/v1/orders/lock?delivery_date=YYYY-MM-DD`.
3. Start optimization with `POST /api/v1/planning/jobs` and JSON `{"delivery_date":"YYYY-MM-DD"}`.
4. Poll `GET /api/v1/planning/jobs/{job_id}`. On success, open `GET /api/v1/planning/plans/{plan_version_id}` from the job response.

The current engine optimizes weighted provider distance/time costs plus a route activation penalty, subject to stock, warehouse coverage/loading capacity, rider availability and weight/volume, and slot time constraints. The synthetic provider is not geographically meaningful and the resulting arrival times are test values. Tune `OPTIMIZATION_DISTANCE_WEIGHT`, `OPTIMIZATION_TIME_WEIGHT`, and `ROUTE_ACTIVATION_PENALTY` in `.env` for the selected provider's units.

## Current scope and limitations

Phase 1 provides the API/database foundation, core entities, authentication, role guard example, and synthetic seed. Phase 2 adds dispatcher-only operational APIs for areas, warehouse coverage, products, inventory, customers/addresses, delivery slots, rider capacity and weekly availability, subscriptions, order generation, cutoff locking with address snapshots, and stock-backed warehouse assignment. Phase 3 adds background planning jobs, OR-Tools multi-depot route construction, rider weight/volume and availability constraints, shared stock/loading constraints, slot time windows, persisted plan versions/stops, and per-order infeasibility diagnostics. Phase 4 adds a mobile-friendly dispatcher workspace for operational overview, plan comparison, route inspection, exceptions, draft approval, and audited rider overrides. Phase 5 adds an authenticated rider workspace, per-rider approved route view, stop navigation handoff, and idempotent delivery outcome events. The workspace uses a labelled synthetic travel matrix and does not show a real map.

The current routing provider is `synthetic_test_matrix_v1`. It generates deterministic virtual distance/time values that represent no real roads, geographic distances, or live ETAs. The plan reports `synthetic_distance_units`; use this provider only for test/demo operations. A production road-routing provider is not integrated. The job runner is an in-process FastAPI background task, not a durable queue. Plan publication and dynamic route re-optimization remain future work. The current planner uses slot bounds as customer windows, does not model warehouse load time or product-specific rider restrictions, and treats a warehouse's order loading limit per slot.

## Development without Docker

Requires Python 3.12+. Create a virtual environment, install `'.[dev]'`, configure a PostgreSQL URL in `.env`, run `alembic upgrade head`, then `python -m app.seed` and `uvicorn app.main:app --reload`. Run tests with `pytest`. With Docker, start the normal stack, then run `docker compose --profile test run --rm test` for the suite.

## Deployment and recovery

The supported environment remains a local Docker hackathon demo. See the [deployment and recovery runbook](docs/deployment-runbook.md) for a database backup/restore rehearsal and the decisions required before hosting. Production mode currently refuses example secrets, demo seeding, and synthetic travel data. The GitHub Actions workflow compiles Python and runs the existing test suite; it does not deploy.
