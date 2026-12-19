# OpttRoute Deployment Readiness

**Decision: NOT READY for live deployment or for use against the old OptRoute PostgreSQL database.** No deployment or live database action has been performed.

## Implemented in the safe copy

- New OpttRoute API/database migrations remain separate from the legacy migration history. Alembic online migration refuses the known legacy `users(id INTEGER, display_name, active, ...)` signature and legacy-only planning table markers.
- Revision `20261221_0007` adds an import-run audit table, typed legacy-row archive, and explicit legacy-ID mapping table. Revision `20261222_0008` adds the operational-conversion run and per-row outcome ledger. Existing migrations were retained.
- `app.legacy_migration` implements a staged, read-only-source archive import. It strictly checks source migration revision, table set, column set, integer primary keys, expected foreign-key graph, and FK integrity. It requires a separately named staged/test target at the new Alembic head.
- Every legacy source row is copied to the archive, including source PK/FK values. Existing users are also imported with the exact ID converted to decimal text, original role/name/activity/email/timestamp, and unchanged password hash.
- Import checks duplicate case-insensitive user emails and unsupported roles. Archive/user/map insertion is transactional; failure rolls back those writes and records a redacted failed run. Counts, row hashes, full fingerprint, mappings, and rerun state are checked.
- Existing Argon2 hashes are verified by the API and upgraded to the current PBKDF2 hash only after successful login. Login and account provisioning now compare email case-insensitively.
- Test code exists for empty PostgreSQL migration, legacy schema refusal, PostgreSQL staged archive import, SQLite archive import, ID/hash preservation, FK values, role mapping, duplicate handling, transaction rollback, fingerprint/rerun behavior, and source immutability.

## Not implemented / not ready

- The second-stage converter now has source code for products, resolvable customer/rider profiles, orders, items, daily snapshots, stable tasks and actual legacy stop events. It records converted/blocked outcomes and preserves the archive. This conversion has not been executed or runtime-tested in this environment.
- The converter supports customers with a selected legacy address and riders linked to imported rider-role users, but it has not been executed; converted customers without real coordinates cannot be routed, and riders have no active legacy delivery-run assignment.
- There is no approved warehouse/facility or permanent-route crosswalk. A legacy daily `plan_route` is not assumed to be a permanent route.
- Legacy has no address coordinates, actual GPS position history, proof-of-delivery table, or exceptions table in the audited model. None are invented.
- Product packet conversion remains unknown; customer/date duplicates are explicitly blocked; historical nonterminal statuses map to received while source status remains preserved; legacy stop events can link to a stable task but retain source plan/stop context in event details. Facility/permanent-route/current-plan crosswalks remain blocked.
- The importer stores the full source schema manifest and strictly checks tables/columns, PK shape/type, FK graph and source FK references. It does not hard-enforce every legacy check/index/type definition. Full PostgreSQL verification remains required.
- Existing access tokens remain valid only if JWT key and claim behavior are deliberately kept compatible. Password login continuity is handled separately.

## Test results in this environment

No backend test or frontend build for the current changes has been reported as passed. In this environment:

- Python `compileall`, AST parsing of 39 Python files, `git diff --check`, and a YAML/isolation parse of Compose passed after the QA edits.
- A static AST cross-check against the old Git model passed: 23 tables, 168 columns, and 41 FK edges match the strict source signature.
- `pytest` is not installed. Installing dependencies failed because package index DNS/network access is unavailable.
- Podman cannot access its runtime socket (`/run/user/1000/libpod` is read-only); PostgreSQL and disposable database tests were not run.
- `psql` is unavailable.
- Node/npm cannot run in the current WSL 1 environment, and `frontend/node_modules` is absent. TypeScript/build checks were not run.
- No live API auth/CORS check or end-to-end UI workflow was performed.

## Safe local validation commands

Use a Python 3.12 environment with network/package access. These PostgreSQL tests use four new, empty disposable databases only; do not set their URLs to the live database.

```bash
# Start a separate temporary PostgreSQL test server.
podman run -d --name optroute-migration-test-pg \
  -e POSTGRES_USER=optroute_test \
  -e POSTGRES_PASSWORD=local_test_only \
  -e POSTGRES_DB=postgres \
  -p 127.0.0.1:55432:5432 postgres:16

until podman exec optroute-migration-test-pg pg_isready -U optroute_test; do sleep 1; done

podman exec optroute-migration-test-pg createdb -U optroute_test optroute_legacy_compat_test
podman exec optroute-migration-test-pg createdb -U optroute_test optroute_clean_compat_test
podman exec optroute-migration-test-pg createdb -U optroute_test optroute_import_source_compat_test
podman exec optroute-migration-test-pg createdb -U optroute_test optroute_import_target_migration_test

cd /tmp/OpttRoute-safe-work/backend
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev,postgres]'

export OPTRoute_LEGACY_TEST_DATABASE_URL='postgresql+psycopg://optroute_test:local_test_only@localhost:55432/optroute_legacy_compat_test'
export OPTRoute_CLEAN_TEST_DATABASE_URL='postgresql+psycopg://optroute_test:local_test_only@localhost:55432/optroute_clean_compat_test'
export OPTRoute_IMPORT_SOURCE_DATABASE_URL='postgresql+psycopg://optroute_test:local_test_only@localhost:55432/optroute_import_source_compat_test'
export OPTRoute_IMPORT_TARGET_DATABASE_URL='postgresql+psycopg://optroute_test:local_test_only@localhost:55432/optroute_import_target_migration_test'

pytest -q
```

Run just the PostgreSQL migration cases:

```bash
pytest -q tests/test_postgres_compatibility.py
```

Run backend tests without PostgreSQL integration variables (the two PostgreSQL tests skip):

```bash
unset OPTRoute_LEGACY_TEST_DATABASE_URL OPTRoute_CLEAN_TEST_DATABASE_URL
unset OPTRoute_IMPORT_SOURCE_DATABASE_URL OPTRoute_IMPORT_TARGET_DATABASE_URL
pytest -q
```

Run frontend checks in WSL 2 with Node 18+:

```bash
cd /tmp/OpttRoute-safe-work/frontend
npm ci
npm run build
```

The import CLI is intentionally separate from normal app startup. After a verified backup has been restored to an isolated staging source and the staged target has been migrated to head, it is invoked as follows. The example variables must refer only to the restored source and a new `*_migration_stage` target:

```bash
cd /tmp/OpttRoute-safe-work/backend
export LEGACY_DATABASE_URL='postgresql+psycopg://READ_ONLY_USER:REDACTED@SOURCE_HOST:5432/RESTORED_LEGACY_COPY'
export MIGRATION_TARGET_DATABASE_URL='postgresql+psycopg://STAGE_USER:REDACTED@TARGET_HOST:5432/optroute_migration_stage'
export DATABASE_URL="$MIGRATION_TARGET_DATABASE_URL"
alembic upgrade head
python -m app.legacy_migration \
  --migration-id '11111111-1111-4111-8111-111111111111' \
  --confirm-target-database optroute_migration_stage
```

The command imports user identities and archives all legacy rows. It does **not** make legacy orders/routes/rider/customer profiles operational in the current UI. Do not switch the live API to this target based on this archive import alone.

## Backup, recovery, and eventual cutover precautions

1. Obtain written operational approval for a migration window and all unresolved crosswalks.
2. Take a custom-format `pg_dump` backup and verify it with `pg_restore --list`; store it outside the application/container volume.
3. Restore that backup to an isolated legacy staging database. Confirm source revision/schema and record counts. Grant the migration source role SELECT-only access.
4. Back up the empty/staged target before import. Apply current Alembic head only to that target.
5. Run import and regression validation; compare every source table count, archived checksum/fingerprint, FK graph, user count, normalized mappings, and operational-history totals.
6. Keep old API/database/volume unchanged through the observation period. Cut over only after profile/order/route/history conversion and all three roles are validated.
7. Rollback is an API/configuration switch back to the old API and old database. Never reverse-migrate or downgrade the legacy database. Keep the target and archive for investigation; restore/recreate only a disposable/staging target if validation fails.

Until these tests pass in PostgreSQL and remaining operational mappings are complete, the MVP is **not safe to deploy** to production or to the existing database.

## Latest conversion implementation status

The previous statement “only users are normalized” is superseded: migration `20261222_0008` and `app.legacy_conversion` add a staged, transactional conversion subset after the immutable archive. Products, customers with a reviewed address selection, linked rider profiles, non-conflicting orders/items, daily snapshots, stable delivery tasks, and actual legacy rider-stop events are represented in current tables with per-row outcomes. Subscriptions, facilities, routes, route runs/stops, reservations, GPS, proof, and exceptions remain archived or absent. See `OPERATIONAL_DATA_CONVERSION_PLAN.md` and `MVP_WORKFLOW_STATUS.md` for exact boundaries.

No new conversion, API, frontend, or migration test was executable during this turn: this environment has no SQLAlchemy/Alembic/pytest modules, no working Podman socket or `psql`, and no usable Node/npm runtime. Static compile/AST checks are the only executable validation available. The conversion and migration 0008 are therefore **unverified** and do not change the deployment decision: do not deploy or point the API at a converted target until disposable PostgreSQL conversion/regression tests and frontend builds pass, and facility/route/coordinate crosswalks exist.

For local staged conversion after restoring a source backup to a read-only isolated staging database and importing it to an empty `_migration_stage` database:

```bash
cd /tmp/OpttRoute-safe-work/backend
export MIGRATION_TARGET_DATABASE_URL='postgresql+psycopg://STAGE_USER:REDACTED@STAGE_HOST:5432/optroute_migration_stage'
python -m app.legacy_conversion \
  --migration-id '11111111-1111-4111-8111-111111111111' \
  --confirm-target-database optroute_migration_stage \
  --mapping-json /path/to/reviewed-address-map.json
```

Omit `--mapping-json` if each customer has exactly one source address. This command is staging-only; it is not a production deployment command.

The QA audit, security findings and controlled rehearsal steps are maintained in `MVP_QA_AUDIT.md`, `MVP_TEST_RESULTS.md`, `SECURITY_AUDIT.md` and `DEPLOYMENT_RUNBOOK.md`. The current evidence still does not meet rehearsal entry criteria: runtime backend/database/frontend verification was blocked.
