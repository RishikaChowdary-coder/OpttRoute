# Assumptions and Open Questions

## Working assumptions for the hackathon
- Initial demo geography is Hyderabad, India; the data model remains multi-area and multi-warehouse and does not hardcode city boundaries.
- Display currency is INR (₹). Store monetary amounts as decimal minor-unit-safe values with an explicit currency code; planning itself should not depend on currency.
- Use `Asia/Kolkata` as the initial demo timezone and `en-IN` locale. Keep timezone and locale configurable.
- Configure the initial order cutoff as 22:00 local time, per the brief; expose it through environment configuration and enforce the preceding-day cutoff when locking.
- No deployment environment is selected. Optimize for reproducible local development and portable environment configuration; do not assume a cloud provider.
- No real operations data, routing contract, or notification credentials are supplied. Use synthetic data and a clearly labelled test routing provider until integrations are chosen.
- Prefer deterministic, explainable constraints and optimization over machine learning.
- Initial optimizer objective weights are hackathon defaults and must be revisited when a real routing provider and operator priorities are known.

## Decisions to defer
- Cloud/on-prem hosting, database hosting, domain and TLS, secrets management, monitoring provider.
- Actual Hyderabad delivery areas, warehouse locations, coverage polygons, and road-routing provider.
- Production authentication, SMS/push provider, customer identity and payment integrations.
- Real order cutoff and its applicable days, slot schedule, holiday calendar, and amendment policy.
- Inventory source of truth, reservation rules, substitutions, split fulfillment, cold-chain handling.
- Rider employment model, vehicle types, breaks, exact capacity units, check-in and absence rules.
- Approval thresholds, manual override authority, proof requirements, photo/signature retention.
- GPS consent, update cadence, retention, access, and customer visibility window.
- Expected order volume, concurrency, uptime, recovery targets, and privacy/legal review.

## Risks
- Synthetic road matrices do not validate real route quality or Hyderabad provider coverage.
- Unconfirmed inventory and fulfillment rules can change assignment feasibility materially.
- Excessive feature breadth can prevent a complete demonstrated workflow within hackathon time.
- Customer addresses and rider location data need strict access boundaries before any real data is used.
- Optimization outcomes depend on realistic travel, service-time, and capacity inputs; avoid presenting demo metrics as business results.

## Questions for later product decisions
1. Can a single order be split across warehouses or riders?
2. What must happen when an order is infeasible: dispatcher exception, customer contact, substitution, or cancellation?
3. Which constraints are hard requirements versus configurable preferences?
4. What delivery proof and retry policy are needed for unattended doorstep drops?
5. Which deployment and external providers are available once the demo is accepted?
