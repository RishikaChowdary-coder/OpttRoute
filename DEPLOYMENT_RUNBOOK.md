# Controlled Deployment Rehearsal Runbook

**Do not run against production from this working copy.** This runbook describes a rehearsal against a restored, isolated database copy and separate staging services only. No deployment or live connection was performed.

## Preconditions

- Supported Linux/WSL 2 host with Python 3.12, Node 18+, PostgreSQL client/server, and Podman or Docker.
- A disposable restored copy of the legacy database. Keep its user read-only for import.
- Separate empty target database named `*_migration_stage`; do not reuse the source or any live project database.
- Approved facility/DC/dark-store, address-selection, product-unit and route crosswalk decisions. Until these are provided, conversion leaves operational rows blocked/unassigned.
- Working OSRM-compatible road table provider and authoritative depot/customer coordinates before route planning tests.
- Private proof storage with backup/retention, exact frontend CORS origin, TLS, secret manager, and operator accounts created through reviewed provisioning.

## 1. Backup rehearsal source

Run these commands only against the isolated restored legacy copy, never the production connection string:

```bash
export LEGACY_STAGE_URL='postgresql://READ_ONLY_USER:REDACTED@STAGE_HOST:5432/RESTORED_LEGACY_COPY'
export BACKUP_FILE="/secure/staging-backups/legacy-rehearsal-$(date -u +%Y%m%dT%H%M%SZ).dump"
pg_dump --format=custom --no-owner --file="$BACKUP_FILE" "$LEGACY_STAGE_URL"
pg_restore --list "$BACKUP_FILE" >/dev/null
```

Restore only to a newly created disposable database (substitute an isolated staging host and credentials):

```bash
createdb --host=STAGE_HOST --username=STAGE_ADMIN restored_legacy_copy_qa
export RESTORED_LEGACY_ADMIN_URL='postgresql://STAGE_ADMIN:REDACTED@STAGE_HOST:5432/restored_legacy_copy_qa'
pg_restore --no-owner --dbname="$RESTORED_LEGACY_ADMIN_URL" "$BACKUP_FILE"
createdb --host=STAGE_HOST --username=STAGE_ADMIN optroute_migration_stage
```

Create/grant a migration source role with SELECT-only access to the restored copy and set `LEGACY_DATABASE_URL` to that role. Copy the backup to a protected location and verify its checksum/restore before testing. Keep a separate backup of the empty target before conversion. Do not drop or downgrade databases as a recovery technique.

## 2. Environment checklist

Set in protected environment configuration (never commit secrets):

- `APP_ENV=production` for a rehearsal that tests production settings.
- `DATABASE_URL` to the isolated current target; PostgreSQL URL should use `postgresql+psycopg://`.
- `JWT_SECRET_KEY` to a unique random secret of at least 32 bytes.
- `CORS_ORIGINS` to exact rehearsal frontend origins.
- `ACCESS_TOKEN_EXPIRE_MINUTES` to approved duration.
- `ROAD_ROUTING_BASE_URL` to a reachable OSRM-compatible table service.
- `GPS_STALE_AFTER_SECONDS` to the operational policy.
- `PROOF_STORAGE_DIR` to a private persistent staging volume and `PROOF_UPLOAD_MAX_BYTES` to approved limit.
- Frontend `VITE_API_BASE_URL` to the staging API. Never use real customer GPS in synthetic UI tests.
- PostgreSQL credentials must be unique, least-privilege, TLS-protected where supported. Do not rely on Compose development defaults.

The repository Compose file is now isolated from the old `optroute_default` network and uses a uniquely named `optroute-safe-qa` project/database volume. For local-only QA startup, use a unique hex-only PostgreSQL password because it is interpolated into the URL:

```bash
cd /tmp/OpttRoute-safe-work
export POSTGRES_PASSWORD="$(openssl rand -hex 24)"
export JWT_SECRET="$(openssl rand -hex 32)"
podman compose up -d --build
podman compose exec api alembic upgrade head
```

This command was not executed. It creates a new QA volume and must not be repointed at an existing database.

## 3. Migration and staged conversion

```bash
cd /tmp/OpttRoute-safe-work/backend
source .venv/bin/activate
export DATABASE_URL='postgresql+psycopg://STAGE_USER:REDACTED@STAGE_HOST:5432/optroute_migration_stage'
alembic upgrade head
```

Inspect Alembic head and target table counts. Import from the read-only restored source to this target using the archived-source importer, then inspect run counts/checksums and the preserved source row counts. After the archive stage completes, run the second-stage conversion only on this target:

```bash
export LEGACY_DATABASE_URL='postgresql+psycopg://READ_ONLY_USER:REDACTED@STAGE_HOST:5432/RESTORED_LEGACY_COPY'
export MIGRATION_TARGET_DATABASE_URL="$DATABASE_URL"
python -m app.legacy_migration \
  --migration-id 'REVIEWED-ARCHIVE-MIGRATION-UUID' \
  --confirm-target-database optroute_migration_stage

python -m app.legacy_conversion \
  --migration-id 'REVIEWED-ARCHIVE-MIGRATION-UUID' \
  --confirm-target-database optroute_migration_stage \
  --mapping-json /secure/staging-maps/reviewed-address-map.json
```

Review every row in `legacy_operational_conversion_records`, including blocked reasons. Compare active conversion counts and FKs with the archived checksums. Do not treat a completed conversion run with blocked rows as complete operational cutover.

## 4. Backend and frontend startup rehearsal

```bash
cd /tmp/OpttRoute-safe-work/backend
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

In a separate shell, after installing dependencies:

```bash
cd /tmp/OpttRoute-safe-work/frontend
npm ci
VITE_API_BASE_URL=http://127.0.0.1:8000 npm run dev -- --host 127.0.0.1
```

For the static frontend rehearsal, run `npm run build` and serve the generated `dist/` through the selected staging web server with SPA routing and TLS. Keep the API on a private network; do not publish local ports for production.

## 5. Health and workflow checks

1. `GET http://127.0.0.1:18000/api/v1/health` returns database-connected status.
2. Sign in as separately provisioned dispatcher, hub inspector, rider and customer; verify role navigation and access matrix.
3. Verify customer A cannot see customer B's order, task, proof or socket; rider A cannot read/update rider B's task/run.
4. Check dispatcher orders, routes, riders, facilities, run progress and exceptions against database records.
5. Create a plan using actual coordinates and reachable road matrix, inspect persisted plan/version/stops, approve and assign a rider; confirm packet capacity and windows.
6. Test rider delivery, failure, proof upload and GPS only with a real test device or explicitly labelled test device input. Confirm stale timestamps and unavailable GPS states.
7. Test customer tracking before GPS, with received GPS, and after stale threshold. Confirm no ETA/location is invented.
8. Exercise repeated finalization, delivery, GPS, proof, plan, and recovery requests with same and conflicting idempotency keys.
9. Verify WebSocket first-frame authentication, scope isolation, reconnect refresh and token expiry.
10. Review API/server logs for secrets, tokens, passwords, full proof bytes or unnecessary customer data.

## 6. Rollback/recovery

- Before conversion, preserve immutable source backup and clean target backup.
- If validation fails, stop staging services and preserve logs. Restore/recreate only the disposable staging target from its pre-migration backup and repeat after review; do not downgrade or mutate the legacy source.
- For a future production cutover, rollback would be an approved application/configuration switch to the untouched old API/database. This rehearsal does not authorize or provide a production cutover.

## Rehearsal exit criteria

All backend/SQLite tests pass; disposable PostgreSQL upgrade/archive/conversion tests preserve counts and FKs; frontend `tsc -b && vite build` succeeds; API role and workflow tests pass; browser workflows pass; road provider, actual coordinate provenance, proof storage and backup restoration are verified; security review accepts the remaining risks. Current status: these criteria have **not** been met.
