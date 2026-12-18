# Deployment and recovery runbook

## Current boundary

The supported setup is a local hackathon demo using Docker Compose. Hosting has not been selected, and the application intentionally refuses `APP_ENV=production` while using the synthetic travel provider. Do not expose this prototype to the public internet. Its routing matrix and ETA values are test data, the job runner is an in-process FastAPI task, and there is no TLS termination, durable queue, external secret manager, or production recovery target configured.

## Local Docker operation

Start with `docker compose up --build -d`. Check `docker compose ps` and `docker compose logs --tail=100 api`. The API health check includes a database query; wait until the API reports healthy before opening `http://localhost:8000/dispatcher`.

The API and database ports bind to `127.0.0.1`. Keep them that way for local demos. Do not change them to `0.0.0.0` to share a laptop service over a public or untrusted network. Use `.env` for local secrets and keep it untracked. The Compose defaults are only for development.

Planning requests are guarded twice: the API returns a conflict when a job is already active for a date, and a partial unique database index closes the simultaneous-request race across processes. The same index is present in PostgreSQL and SQLite test databases.

## Local backup and restore check (Windows Command Prompt)

Create a PostgreSQL custom-format backup in the project folder:

```cmd
docker compose exec -T db pg_dump -U optroute -d optroute -Fc > optroute-backup.dump
```

Check that the file exists and has non-zero size. For a restore rehearsal, copy it into the container and restore to a separate database so the working demo database remains untouched:

```cmd
docker compose cp optroute-backup.dump db:/tmp/optroute-backup.dump
docker compose exec -T db createdb -U optroute optroute_restore_check
docker compose exec -T db pg_restore -U optroute -d optroute_restore_check /tmp/optroute-backup.dump
docker compose exec -T db psql -U optroute -d optroute_restore_check -c "SELECT count(*) FROM users;"
```

Remove the rehearsal database only after confirming its name:

```cmd
docker compose exec -T db dropdb -U optroute optroute_restore_check
```

Keep backups outside the source repository, restrict access to them, and do not commit them. `docker compose down -v` deletes the live local database volume; it is not a backup operation.

## Before selecting a hosted environment

Decide these together before a deployment change:

1. Hosting provider, region, domain, TLS termination, and who can access the dispatcher, rider, and customer apps.
2. Managed PostgreSQL choice, connection pooling, migration release process, backup frequency, retention, restore target, and owner.
3. Real road-routing provider, commercial terms, map/geocoding coverage for Hyderabad, address handling, provider failure behavior, and ETA accuracy statement.
4. Durable background job queue and retry/idempotency policy; the current in-process job task can be lost on restart.
5. Secret manager, rotation procedure, production user provisioning, demo seed disabled, token lifetime, and login abuse protection.
6. Personal data collected, retention/deletion policy, operational audit access, and customer/rider support process.
7. Expected peak orders, riders, and planning latency, plus cost limits and alerting owner.

The deployment gate in `app/config.py` currently rejects production mode with a weak/example JWT secret, demo seeding enabled, or the synthetic travel provider. This is deliberate: select and configure real services before removing that gate.

## CI

GitHub Actions runs Python compilation and the existing pytest suite on pushes and pull requests. It does not publish an image or deploy the application.
