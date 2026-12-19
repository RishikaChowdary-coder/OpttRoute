# MVP Test Results

## Executed in this turn

| Check | Result |
|---|---|
| `python3 -m compileall -q backend/app backend/migrations backend/tests` | Passed before final QA edits; rerun after edits is pending below. |
| AST parse of backend app, migrations and tests | Passed before final QA edits; rerun after edits is pending below. |
| `git diff --check` | Passed before final QA edits; rerun after edits is pending below. |
| `python3 -m pytest -q` | **Not executed:** Python reports `No module named pytest`. |
| `npm run build` | **Not executed:** Windows npm launcher reports WSL 1 unsupported and cannot locate Node.js. |
| PostgreSQL disposable integration | **Not executed:** Podman runtime socket is not writable/available; `psql` is absent. |
| Live API, browser, device GPS, OSRM provider | **Not executed.** No live service was contacted. |

Static checks are not behavioral tests. No new or existing runtime test is reported as passing in this environment.

## Test inventory

The repository currently contains 50 `test_*` functions across backend test modules (including 3 opt-in PostgreSQL tests); OR-Tools cases skip if OR-Tools is missing. `test_end_to_end.py` marks its workflow test skipped on the documented Python 3.14 ASGI/threadpool issue. Test inventory is not test execution.

## Reproducible checks in supported environment

Use Python 3.12, Node 18+, and only disposable databases. Install backend dependencies from `backend/pyproject.toml`; then run:

```bash
cd /tmp/OpttRoute-safe-work/backend
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev,postgres]'
pytest -q
```

Without the four PostgreSQL test variables, PostgreSQL compatibility cases skip. To run those, create isolated empty databases with names ending `_compat_test` and a separate import target ending `_migration_test`, export the variable names found in `tests/test_postgres_compatibility.py`, and then run:

```bash
pytest -q tests/test_postgres_compatibility.py
```

Do not point those variables at any live, shared, or production database. The tests create fixture schema/data and require empty disposable databases.

Run frontend validation in WSL 2 or native Linux:

```bash
cd /tmp/OpttRoute-safe-work/frontend
npm ci
npm run build
```

PostgreSQL conversion needs additional tests after the archive-import test, including converter invocation, row-count/ledger comparison, archive checksum before/after, FK validation and same-config retry. The current added converter test is in `tests/test_legacy_migration.py` and can run against disposable SQLite; it is not yet proven by execution.
