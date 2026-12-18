# Requirements

## Confirmed requirements from the project brief

### Planning and operations
- Support multiple operating areas and warehouses; one warehouse is a valid configuration.
- Assign orders only to feasible warehouses, considering stock and operational constraints.
- Support multiple delivery slots and customer time windows.
- Respect rider availability by slot and weight, volume, and product-specific carrying limits.
- Use road-network travel time and distance when an actual provider is configured. Clearly label test or synthetic routing.
- Run planning as a job with status, progress, failure details, and result retrieval.
- Surface every unassigned or infeasible order with an explanation.
- Version plans, audit operational changes, and do not reassign completed deliveries.
- Handle rider absence and route disruption with affected-order analysis and safe re-planning.

### Users
- Dispatcher can inspect plans, constraints, exceptions, approve changes, and perform permitted audited overrides.
- Rider can see their ordered stops, addresses, item quantities, instructions, navigation handoff, and record completion/failure.
- Customer can see order status and an ETA range; rider tracking is conditional on real location availability and permissions.

### Security and reliability
- Backend is authoritative; APIs validate input and enforce roles.
- Critical retryable actions are idempotent.
- Sensitive customer and rider data is access-controlled.

## Hackathon MVP scope proposal
Deliver a credible vertical slice: synthetic Hyderabad operating areas, warehouses, inventory, orders, riders, availability and slots; generate an explainable feasible plan; inspect plan and unassigned reasons in a dispatcher interface; view a rider route and record delivery outcomes. Keep map routing and tracking clearly labelled according to whether integrations are real or simulated.

Customer subscriptions, notifications, live GPS, rich map editing, advanced analytics, production identity integrations, and deployment automation should be staged after the planning workflow unless the hackathon explicitly prioritizes them.

## Acceptance criteria for the first planning slice
1. A plan cannot allocate more stock than available or exceed rider/vehicle limits.
2. A rider is only assigned within registered availability and applicable delivery windows.
3. Every input order appears in the plan as assigned or explicitly unassigned with a reason.
4. A failed planning job is visible and does not publish a partial plan as valid.
5. Plan generation and publication are versioned; delivery completion is idempotent.
6. Routing provider and data mode are visible (real road provider or labelled test provider).

## Not yet specified
Exact slot definitions, cutoff timezone, geography boundaries, inventory workflow, rider fleet and capacities, proof requirements, notification channels, volumes, hosting, and external provider choices remain configurable or open.
