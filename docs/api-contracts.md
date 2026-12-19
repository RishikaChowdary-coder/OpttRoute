# OpttRoute API contracts

Base path: `/api/v1`. JSON requests and responses use UTF-8. Protected endpoints require `Authorization: Bearer <access_token>`. The live FastAPI OpenAPI document is served at `/docs` when the API runs.

## Authentication and identity

### `POST /auth/token`

Request: `{ "email": "name@example.com", "password": "..." }`

Response `200`: `{ "access_token": "...", "token_type": "bearer", "expires_in": 1800 }`

Invalid credentials return `401`; accounts are provisioned by an authenticated dispatcher or the one-time bootstrap command. There is no public registration endpoint.

### `GET /auth/me`

Requires bearer authentication. Returns the authenticated user's `id`, `email`, `full_name`, `role`, `is_active`, and `created_at`.

### `POST /users`

Dispatcher role only. Creates a user with one of `dispatcher`, `hub_inspector`, `rider`, or `customer`. Passwords must be at least 12 characters. Returns `201`; duplicate email returns `409`.

### `GET /health`

Checks database connectivity with `SELECT 1`; returns `503` when the database cannot be reached. This does not claim the schema has been migrated or that operational data exists.

## Role matrix

| Capability | Dispatcher | Hub inspector | Rider | Customer |
|---|---:|---:|---:|---:|
| Sign in / view own identity | Yes | Yes | Yes | Yes |
| Provision users | Yes | No | No | No |
| Manage operational records and plans | Yes | Yes | No | No |
| Read assigned runs / send GPS / confirm deliveries | No | No | Own assigned runs | No |
| Read customer order tracking | No | No | No | Own linked customer only |

Operational endpoints enforce role access and rider/customer record ownership.

## Persistence contracts

The additive dairy migrations extend the original identity, customer, order, route and delivery tables. The API uses stable daily orders and tasks, immutable snapshots, and versioned plan stops. Daily finalization accepts an idempotency key and creates immutable snapshot revisions; corrections create explicit correction batches. Plan-stop rows hold version-specific sequence and context, while delivery events and proof records remain attached to the stable task and retain plan context. GPS ingestion is idempotent per rider/device event. Delivery confirmation and proof upload also require idempotency keys.

## Operational endpoints

- `GET/POST /facilities`, `GET/POST /permanent-routes`, `POST /permanent-routes/{id}/polygons`
- `GET/POST /customers`, `POST /customers/{id}/route-assignment`, `POST /route-assignments/assign-by-polygon`
- `GET/POST /products`, `GET/POST /subscriptions`, `POST /subscriptions/{id}/revisions`
- `GET/POST /orders`, `POST /orders/finalize`, `GET /finalizations/{id}/snapshots`
- `GET /operational-settings`, `PUT /operational-settings/{key}`, `GET/POST /riders`, `PATCH /riders/{id}/availability`
- `POST /plans/optimize`, `POST /plans/{id}/approve`, `POST /plans/{id}/assignments`, `GET /plans`, `GET /delivery-runs`
- `GET /plans/{id}/manifests`, `POST /plans/{id}/runs/{run-id}/manifest`, `POST /packet-manifests/{id}/pickup`
- `GET /rider/assignments`, `GET /rider/tasks/{id}`, `POST /rider/runs/{id}/gps`, `POST /rider/tasks/{id}/confirm`, `POST /rider/tasks/{id}/proof`, `PUT /rider/tasks/{id}/proof-upload`
- `GET /delivery-tasks/{task_id}/proof/{proof_id}/content` (role and owner restricted)
- `GET /customer/orders/{id}/tracking`, `GET /dispatcher/overview`, `GET /dispatcher/positions`, `GET /exceptions`
- `POST /delivery-runs/{id}/recovery-proposals`, `POST /recovery-proposals/{id}/decision`
- `WS /ws?order_id=<owned-order>` for customer updates, or `WS /ws?delivery_run_id=<assigned-run>` for rider updates. Authenticate by sending `{"token":"<bearer-token>"}` as the first WebSocket frame; bearer credentials are not placed in the URL. The server closes the socket when the token expires.

Route optimization requires `ROAD_ROUTING_BASE_URL` (OSRM table API) and OR-Tools. It fails closed if road distances, coordinates, provider matrices, or the solver are unavailable; it does not fall back to straight-line distance. Optimization idempotency is scoped by `source_system` and `idempotency_key`: an exact retry returns the saved plan, while reuse for a different request returns `409`. Current normal planning creates one vehicle route per permanent route; multi-rider splitting during normal planning remains incomplete. The JSON proof endpoint records an external storage reference and content hash. The proof-upload endpoint accepts JPEG/PNG bytes up to `PROOF_UPLOAD_MAX_BYTES`, validates the image signature, and stores files under `PROOF_STORAGE_DIR`. This local disk storage is for the MVP; multi-instance deployments need shared object storage. GPS positions are accepted only through authenticated rider input and are never seeded.

The opt-in `python -m app.seed_demo` command creates clearly labelled `[DEMO ONLY]` master data and synthetic coordinates. It does not create riders, GPS points, delivery events, delivery statuses, or live tracking data. Subscription-generated orders inherit the customer's `is_demo_data` marker. The `optimization_constraints` operational setting supports adjustable packet capacity and service time; optimization requests can override capacity and delivery windows. `facility_coordinates:<facility-id>` stores explicitly configured depot coordinates.

