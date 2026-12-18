# Implementation Plan

## Phase 0 — Discovery and design (complete)
Record repository baseline, requirements, proposed architecture/data model, assumptions, risks, and unresolved operational questions. No product code has been implemented.

## Phase 1 — Hackathon foundation (implemented and runtime-verified)
Create app skeleton, environment configuration, local run instructions, database and migrations, core entities, API validation, basic authentication/roles suitable for the demo, and a deterministic synthetic data seed. Keep synthetic credentials and data clearly marked.

## Phase 2 — Operational inputs (implemented; run Docker test profile)
Build area, warehouse, product/inventory, order snapshot/lock, slots, rider capacity, and date/slot availability workflows. Add constraints and business-rule tests.

## Phase 3 — Feasibility and planning (implemented; run Docker test profile)
Implement provider interface and labelled test travel matrix; warehouse/rider eligibility; capacity and time-window checks; route construction/optimization; explicit diagnostics; background planning job; plan versions and safe publication.

## Phase 4 — Dispatcher vertical slice (implemented; Docker runtime verification pending)
Show orders, warehouses, riders, plan state, assigned/unassigned counts and reasons, route details, constraint warnings, approval/publication, and audited manual overrides.

## Phase 5 — Rider delivery slice (implemented; Docker runtime verification pending)
Mobile-friendly route and stop details, next-stop navigation handoff, idempotent completion/failure events, and refreshed route state.

## Phase 6 — Re-planning and customer status (implemented; runtime verification pending)
Customer-owned order status includes explicitly indicative ETA ranges. Dispatchers can create an audited replacement plan version after a rider absence by selecting an eligible replacement rider; the version preserves every stop and its status, including completed stops, while applying the rider reassignment. Approval supersedes the previous active version. This recovery flow reuses the existing stop sequence and ETA estimates rather than re-optimizing road travel. Add real-time GPS/notifications only with real integrations and consent.

## Phase 7 — Hardening and deployment choice (local hardening implemented; hosted deployment remains undecided)
Added non-root API container, localhost-only Compose port bindings, API health check/restart policy, production startup checks for secret strength/demo seeding/synthetic travel, no-store API responses and baseline security headers, Docker build exclusions, CI for existing tests, a local backup/restore rehearsal guide, and a database uniqueness guard against concurrent planning jobs for one delivery date. Remaining before hosted production: select the environment, add a real travel provider and durable queue, perform load and privacy review, and configure external secret management, TLS, monitoring, and managed backups.

## Recommended hackathon order
Prioritize one end-to-end planning scenario before breadth: load seed data, generate a feasible plan, explain exceptions, inspect route, complete a stop, and verify plan history. Keep all test routing and demo accounts disclosed in the UI/docs.
