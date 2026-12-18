# OptRoute Project Overview

## Purpose
OptRoute plans and monitors early-morning subscription deliveries across operational areas, warehouses, delivery slots, and riders. The system must make feasible assignments, explain exceptions, preserve plan history, and support delivery execution.

## Hackathon context
- Initial demonstration geography: Hyderabad, India.
- Currency display: Indian rupees (INR, ₹).
- Deployment target: undecided. Keep the app portable; target local development first and avoid provider-specific hosting assumptions.
- Business operating details are not yet known. Use clearly labelled synthetic data and configurable policies.

## Repository baseline
At Phase 0, the repository contained only this README. No application code, framework, database, migrations, tests, integrations, or deployment setup were present. No repository-specific AGENTS.md instructions were found.

## Product roles
- Dispatcher: inspect operations, generate and approve plans, manage exceptions.
- Rider: view assigned routes and stops, record delivery outcomes.
- Customer: view order status and delivery information with privacy controls.

## Core operating principles
Feasibility and traceability come before route score or visual polish. Do not hide unassigned orders, fabricate live tracking, or present simulated road data as real. Locked orders and completed deliveries must be preserved across plan changes.

## Current status
Phase 1 was runtime-verified by the user through Docker's `/health` endpoint; Phase 2's five-test suite passed in Docker. Phase 3's expanded suite passed after a compatibility fix for the OR-Tools 9.15 Python wrapper. Phase 4 adds a dispatcher web workspace, draft-plan approval, and audited rider overrides; Phase 4 runtime verification is pending. Real road routing, durable planning jobs, rider/customer interfaces, and production deployment are not implemented. This project is not production-ready.
