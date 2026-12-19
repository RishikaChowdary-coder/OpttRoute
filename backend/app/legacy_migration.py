"""Archive-first migration from OptRoute v1 into a separate OpttRoute database.

This process never writes to the legacy source. It archives every source row in the new
database, imports existing user rows with their original Argon2 hashes, and records ID
mappings. Operational rows remain available verbatim in the archive until facility,
permanent-route, product packet, and history mappings are explicitly approved.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import uuid
from datetime import date, datetime, time, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import make_url

from sqlalchemy import MetaData, Table, create_engine, func, inspect, insert, select, text, update
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError

from app.legacy_schema import LEGACY_COLUMNS, LEGACY_FOREIGN_KEYS, LEGACY_PRIMARY_KEYS, LEGACY_REVISION, LEGACY_TABLES
from app.models import LegacyIdMapping, LegacyMigrationRun, LegacyRecordArchive, User

logger = logging.getLogger("optroute.legacy_migration")
CURRENT_REVISION = "20261222_0008"
ROLE_MAP = {"dispatcher": "dispatcher", "rider": "rider", "customer": "customer"}


class LegacyMigrationError(RuntimeError):
    """A preflight, integrity, or migration-run failure safe for CLI display."""


def _typed(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, datetime):
        return {"__type__": "datetime", "value": value.isoformat()}
    if isinstance(value, date):
        return {"__type__": "date", "value": value.isoformat()}
    if isinstance(value, time):
        return {"__type__": "time", "value": value.isoformat()}
    if isinstance(value, Decimal):
        return {"__type__": "decimal", "value": str(value)}
    if isinstance(value, bytes):
        return {"__type__": "bytes_base64", "value": base64.b64encode(value).decode("ascii")}
    if isinstance(value, uuid.UUID):
        return {"__type__": "uuid", "value": str(value)}
    if isinstance(value, dict):
        return {str(key): _typed(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_typed(item) for item in value]
    raise LegacyMigrationError("Source contains a value type that has no lossless archive encoding")


def _json(value: Any) -> str:
    try:
        return json.dumps(_typed(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise LegacyMigrationError("Source contains a non-finite or unsupported value; archive would not be lossless.") from exc


def _schema_manifest(connection: Connection) -> tuple[dict[str, Any], dict[str, Table]]:
    metadata = MetaData()
    metadata.reflect(bind=connection)
    inspector = inspect(connection)
    manifest: dict[str, Any] = {}
    for table_name in sorted(metadata.tables):
        manifest[table_name] = {
            "columns": [
                {"name": col["name"], "type": str(col["type"]), "nullable": col["nullable"],
                 "default": str(col.get("default")) if col.get("default") is not None else None}
                for col in inspector.get_columns(table_name)
            ],
            "primary_key": inspector.get_pk_constraint(table_name).get("constrained_columns") or [],
            "foreign_keys": sorted(
                [{"columns": fk.get("constrained_columns"), "referred_table": fk.get("referred_table"),
                  "referred_columns": fk.get("referred_columns"), "options": fk.get("options", {})}
                 for fk in inspector.get_foreign_keys(table_name)],
                key=lambda item: _json(item),
            ),
            "unique_constraints": sorted(
                [{"name": item.get("name"), "columns": item.get("column_names")} for item in inspector.get_unique_constraints(table_name)],
                key=lambda item: _json(item),
            ),
            "indexes": sorted(
                [{"name": item.get("name"), "columns": item.get("column_names"), "unique": item.get("unique"),
                  "dialect_options": item.get("dialect_options", {})} for item in inspector.get_indexes(table_name)],
                key=lambda item: _json(item),
            ),
            "checks": sorted(
                [{"name": item.get("name"), "sqltext": item.get("sqltext")} for item in inspector.get_check_constraints(table_name)],
                key=lambda item: _json(item),
            ),
        }
    return manifest, metadata.tables


def _validate_legacy_source(connection: Connection, manifest: dict[str, Any]) -> str:
    actual_tables = set(manifest)
    if actual_tables != LEGACY_TABLES:
        missing = sorted(LEGACY_TABLES - actual_tables)
        extra = sorted(actual_tables - LEGACY_TABLES)
        raise LegacyMigrationError(
            f"Legacy table-set mismatch (missing={len(missing)}, unexpected={len(extra)}); "
            "review source schema drift before importing."
        )
    for table_name, expected_columns in LEGACY_COLUMNS.items():
        actual_columns = {item["name"] for item in manifest[table_name]["columns"]}
        if actual_columns != expected_columns:
            raise LegacyMigrationError(
                f"Legacy column signature mismatch in {table_name}; source migration is unsupported."
            )
        if set(manifest[table_name]["primary_key"]) != LEGACY_PRIMARY_KEYS[table_name]:
            raise LegacyMigrationError(f"Legacy primary key differs in {table_name}; refusing unsafe ID mapping.")
        for column in manifest[table_name]["columns"]:
            if column["name"] in LEGACY_PRIMARY_KEYS[table_name] and "INTEGER" not in column["type"].upper():
                raise LegacyMigrationError(f"Legacy primary key type differs in {table_name}; expected integer IDs.")
    actual_foreign_keys = {
        (table_name, local, fk["referred_table"], remote)
        for table_name, entry in manifest.items()
        for fk in entry["foreign_keys"]
        for local, remote in zip(fk["columns"] or [], fk["referred_columns"] or [])
    }
    if actual_foreign_keys != LEGACY_FOREIGN_KEYS:
        raise LegacyMigrationError("Legacy foreign-key graph differs from audited revision 0005.")
    version_table = manifest.get("alembic_version")
    if not version_table or {item["name"] for item in version_table["columns"]} != {"version_num"}:
        raise LegacyMigrationError("Legacy Alembic version table is absent or unexpected.")
    revision = connection.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
    if revision != [LEGACY_REVISION]:
        raise LegacyMigrationError("Legacy Alembic revision is not the audited OptRoute v1 head.")
    user_columns = {item["name"] for item in manifest["users"]["columns"]}
    if not {"id", "email", "password_hash", "role", "display_name", "active", "created_at"} <= user_columns:
        raise LegacyMigrationError("Legacy user identity columns differ from the audited source schema.")
    for child_table, local_col, parent_table, parent_col in sorted(LEGACY_FOREIGN_KEYS):
        query = text(
            f'SELECT 1 FROM "{child_table}" c LEFT JOIN "{parent_table}" p '
            f'ON c."{local_col}" = p."{parent_col}" '
            f'WHERE c."{local_col}" IS NOT NULL AND p."{parent_col}" IS NULL LIMIT 1'
        )
        if connection.execute(query).first() is not None:
            raise LegacyMigrationError(f"Legacy data has a broken foreign-key reference from {child_table}.{local_col}.")
    return revision[0]


def _source_snapshot(connection: Connection, tables: dict[str, Table]) -> tuple[str, dict[str, int]]:
    counts: dict[str, int] = {}
    sums: dict[str, int] = {}
    xors: dict[str, int] = {}
    for table_name in sorted(tables):
        table = tables[table_name]
        primary_key = list(table.primary_key.columns)
        if not primary_key:
            raise LegacyMigrationError(f"Legacy table {table_name} has no primary key.")
        count = 0
        result = connection.execute(select(table).order_by(*primary_key))
        for row in result.mappings():
            row_json = _json(dict(row))
            pk_json = _json({column.name: row[column.name] for column in primary_key})
            record_hash = int.from_bytes(hashlib.sha256(
                table_name.encode("utf-8") + b"\0" + pk_json.encode("utf-8") + b"\0" + row_json.encode("utf-8")
            ).digest(), "big")
            sums[table_name] = (sums.get(table_name, 0) + record_hash) % (1 << 256)
            xors[table_name] = xors.get(table_name, 0) ^ record_hash
            count += 1
        counts[table_name] = count
    return _finalize_fingerprint(counts, sums, xors), counts


def _finalize_fingerprint(counts: dict[str, int], sums: dict[str, int], xors: dict[str, int]) -> str:
    digest = hashlib.sha256()
    for table_name in sorted(counts):
        digest.update(table_name.encode("utf-8") + b"\0" + str(counts[table_name]).encode("ascii") + b"\0")
        digest.update(sums.get(table_name, 0).to_bytes(32, "big"))
        digest.update(xors.get(table_name, 0).to_bytes(32, "big"))
    return digest.hexdigest()


def _check_source_target_distinct(source: Engine, target: Engine) -> None:
    src, dst = source.url, target.url
    if src.get_backend_name() == dst.get_backend_name() and src.database == dst.database:
        raise LegacyMigrationError("Source and target resolve to the same database; refusing migration.")


def _check_stage_target(target: Engine) -> None:
    database_name = Path(target.url.database or "").stem.lower() if target.dialect.name == "sqlite" else (target.url.database or "").lower()
    if not (database_name.endswith("_migration_test") or database_name.endswith("_migration_stage")):
        raise LegacyMigrationError("Target database name must end with _migration_test or _migration_stage.")


def _target_revision(connection: Connection) -> str:
    if "alembic_version" not in inspect(connection).get_table_names():
        raise LegacyMigrationError("Target schema is not migrated; run Alembic upgrade on the staged target first.")
    revisions = connection.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
    if revisions != [CURRENT_REVISION]:
        raise LegacyMigrationError("Target schema must be at the current staged migration head.")
    return revisions[0]


def _target_archive_integrity(connection: Connection, migration_id: str, table_names: list[str]) -> tuple[dict[str, int], str]:
    counts: dict[str, int] = dict.fromkeys(table_names, 0)
    sums: dict[str, int] = dict.fromkeys(table_names, 0)
    xors: dict[str, int] = dict.fromkeys(table_names, 0)
    for table_name, pk_json, row_json, row_sha256 in connection.execute(text(
        "SELECT source_table, source_pk_json, row_json, row_sha256 FROM legacy_record_archive "
        "WHERE migration_run_id = :id"
    ), {"id": migration_id}):
        if hashlib.sha256(row_json.encode("utf-8")).hexdigest() != row_sha256:
            raise LegacyMigrationError("An archived row checksum is invalid.")
        record_hash = int.from_bytes(hashlib.sha256(
            table_name.encode("utf-8") + b"\0" + pk_json.encode("utf-8") + b"\0" + row_json.encode("utf-8")
        ).digest(), "big")
        counts[table_name] = counts.get(table_name, 0) + 1
        sums[table_name] = (sums.get(table_name, 0) + record_hash) % (1 << 256)
        xors[table_name] = xors.get(table_name, 0) ^ record_hash
    return counts, _finalize_fingerprint(counts, sums, xors)


def migrate_legacy_archive(source: Engine, target: Engine, migration_id: str) -> dict[str, Any]:
    """Archive all legacy rows and copy users into a staged target, atomically.

    Operational entities other than users are retained in the archive with source PK/FK
    values intact. Their active-schema conversion requires approved facility/route/product
    maps and is deliberately not guessed by this routine.
    """
    try:
        migration_id = str(uuid.UUID(migration_id))
    except (ValueError, TypeError, AttributeError) as exc:
        raise LegacyMigrationError("Migration ID must be a UUID.") from exc
    _check_source_target_distinct(source, target)
    _check_stage_target(target)

    with source.connect() as source_connection:
        if source.dialect.name == "postgresql":
            source_connection = source_connection.execution_options(isolation_level="REPEATABLE READ")
            source_connection.exec_driver_sql("SET TRANSACTION READ ONLY")
        schema, source_tables = _schema_manifest(source_connection)
        source_revision = _validate_legacy_source(source_connection, schema)
        fingerprint, row_counts = _source_snapshot(source_connection, source_tables)
        total_source_rows = sum(row_counts.values())
        schema_json = _json(schema)

        with target.connect() as target_connection:
            _target_revision(target_connection)
            existing = target_connection.execute(
                select(LegacyMigrationRun.__table__).where(LegacyMigrationRun.id == migration_id)
            ).mappings().first()
            if existing and existing.status == "completed":
                if existing.source_fingerprint != fingerprint:
                    raise LegacyMigrationError("Completed migration ID was retried with changed source data.")
                actual_counts, actual_fingerprint = _target_archive_integrity(
                    target_connection, migration_id, sorted(row_counts)
                )
                mapped_users = target_connection.execute(text(
                    "SELECT count(*) FROM legacy_id_mappings WHERE migration_run_id = :id AND target_table = 'users'"
                ), {"id": migration_id}).scalar_one()
                archive_maps = target_connection.execute(text(
                    "SELECT count(*) FROM legacy_id_mappings m WHERE m.migration_run_id = :id "
                    "AND m.target_table = 'legacy_record_archive' AND EXISTS "
                    "(SELECT 1 FROM legacy_record_archive a WHERE a.migration_run_id = m.migration_run_id "
                    "AND a.id = m.target_pk AND a.source_table = m.source_table AND a.source_pk_json = m.source_pk_json)"
                ), {"id": migration_id}).scalar_one()
                missing_users = target_connection.execute(text(
                    "SELECT count(*) FROM legacy_id_mappings m LEFT JOIN users u ON u.id = m.target_pk "
                    "WHERE m.migration_run_id = :id AND m.target_table = 'users' AND u.id IS NULL"
                ), {"id": migration_id}).scalar_one()
                if (actual_counts != row_counts or actual_fingerprint != fingerprint
                        or mapped_users != row_counts["users"] or archive_maps != total_source_rows or missing_users):
                    raise LegacyMigrationError("Completed archive rows fail count/fingerprint validation.")
                return {"migration_id": migration_id, "status": "already_completed", "row_counts": row_counts,
                        "total_rows": total_source_rows, "users_imported": row_counts["users"]}
            if existing and existing.source_fingerprint != fingerprint:
                raise LegacyMigrationError("Migration ID was retried with changed source data; use a new migration ID after review.")
            target_metadata = MetaData()
            target_metadata.reflect(bind=target_connection)
            for table_name in sorted(set(target_metadata.tables) - {"alembic_version"}):
                table = target_metadata.tables[table_name]
                if table_name == "legacy_migration_runs":
                    run_ids = target_connection.execute(select(table.c.id)).scalars().all()
                    if run_ids != ([migration_id] if existing else []):
                        raise LegacyMigrationError("Staged target already contains another migration run.")
                    continue
                count = target_connection.execute(select(func.count()).select_from(table)).scalar_one()
                if count:
                    if table_name in {"legacy_record_archive", "legacy_id_mappings"}:
                        raise LegacyMigrationError("A partial archive exists; restore the staged target backup before retrying.")
                    raise LegacyMigrationError("Staged target is not empty apart from its migration audit row; no import was performed.")

        with target.begin() as target_connection:
            run_table = LegacyMigrationRun.__table__
            existing_run = target_connection.execute(select(run_table).where(run_table.c.id == migration_id)).mappings().first()
            run_values = {"source_revision": source_revision, "source_fingerprint": fingerprint,
                          "source_schema_json": schema_json, "row_counts_json": _json(row_counts),
                          "status": "running", "error_code": None, "started_at": datetime.now(timezone.utc),
                          "completed_at": None}
            if existing_run:
                target_connection.execute(update(run_table).where(run_table.c.id == migration_id).values(**run_values))
            else:
                target_connection.execute(insert(run_table).values(id=migration_id, **run_values))

        try:
            with target.begin() as target_connection:
                target_user_table = User.__table__
                source_users = source_tables["users"]
                user_rows = list(source_connection.execute(select(source_users).order_by(source_users.c.id)).mappings())
                normalized_emails = [str(row["email"]).strip().casefold() for row in user_rows]
                if len(set(normalized_emails)) != len(normalized_emails):
                    raise LegacyMigrationError("Source users contain duplicate case-insensitive email addresses.")

                archive_table = LegacyRecordArchive.__table__
                mapping_table = LegacyIdMapping.__table__
                archive_batch: list[dict[str, Any]] = []
                mapping_batch: list[dict[str, Any]] = []
                batch_size = 500
                archived_count = 0
                for table_name in sorted(source_tables):
                    source_table = source_tables[table_name]
                    pk_columns = list(source_table.primary_key.columns)
                    records = source_connection.execute(select(source_table).order_by(*pk_columns)).mappings()
                    for row in records:
                        raw = dict(row)
                        pk_json = _json({column.name: raw[column.name] for column in pk_columns})
                        row_json = _json(raw)
                        archive_id = str(uuid.uuid4())
                        archive_batch.append({"id": archive_id, "migration_run_id": migration_id,
                            "source_table": table_name, "source_pk_json": pk_json, "row_json": row_json,
                            "row_sha256": hashlib.sha256(row_json.encode("utf-8")).hexdigest()})
                        mapping_batch.append({"id": str(uuid.uuid4()), "migration_run_id": migration_id,
                            "source_table": table_name, "source_pk_json": pk_json,
                            "target_table": "legacy_record_archive", "target_pk": archive_id,
                            "mapping_reason": "Exact source row retained as typed archive JSON"})
                        if table_name == "users":
                            if (isinstance(raw["id"], bool) or not isinstance(raw["id"], int)
                                    or not isinstance(raw["email"], str) or not raw["email"].strip()
                                    or not isinstance(raw["password_hash"], str) or not raw["password_hash"]
                                    or len(raw["password_hash"]) > 256
                                    or not isinstance(raw["display_name"], str)
                                    or not isinstance(raw["active"], bool)
                                    or not isinstance(raw["created_at"], datetime)):
                                raise LegacyMigrationError("A legacy user row has invalid identity field types or values.")
                            role = ROLE_MAP.get(str(raw["role"]))
                            if role is None:
                                raise LegacyMigrationError("Source contains a user role with no approved role mapping.")
                            user_id = str(raw["id"])
                            target_connection.execute(insert(target_user_table).values(
                                id=user_id, email=str(raw["email"]).strip(), full_name=str(raw["display_name"]),
                                password_hash=str(raw["password_hash"]), role=role,
                                is_active=bool(raw["active"]), created_at=raw["created_at"],
                            ))
                            mapping_batch.append({"id": str(uuid.uuid4()), "migration_run_id": migration_id,
                                "source_table": "users", "source_pk_json": pk_json,
                                "target_table": "users", "target_pk": user_id,
                                "mapping_reason": "Legacy integer user ID represented losslessly as its decimal string; password hash preserved"})
                        if len(archive_batch) >= batch_size:
                            target_connection.execute(insert(archive_table), archive_batch)
                            target_connection.execute(insert(mapping_table), mapping_batch)
                            archived_count += len(archive_batch)
                            archive_batch.clear()
                            mapping_batch.clear()
                    logger.info("Archived table %s with %d source rows", table_name, row_counts[table_name])
                if archive_batch:
                    target_connection.execute(insert(archive_table), archive_batch)
                    target_connection.execute(insert(mapping_table), mapping_batch)
                    archived_count += len(archive_batch)

                target_users = target_connection.execute(text("SELECT count(*) FROM users")).scalar_one()
                if archived_count != total_source_rows or target_users != row_counts["users"]:
                    raise LegacyMigrationError("Imported row counts failed the source-to-target integrity check.")
                archived_by_table = dict.fromkeys(row_counts, 0)
                archived_by_table.update(dict(target_connection.execute(text(
                    "SELECT source_table, count(*) FROM legacy_record_archive "
                    "WHERE migration_run_id = :id GROUP BY source_table"
                ), {"id": migration_id}).all()))
                if archived_by_table != row_counts:
                    raise LegacyMigrationError("Per-table archived row counts differ from the source snapshot.")
                archived_counts, archived_fingerprint = _target_archive_integrity(
                    target_connection, migration_id, sorted(row_counts)
                )
                if archived_fingerprint != fingerprint:
                    raise LegacyMigrationError("Archived content fingerprint differs from the source snapshot.")
                mappings_count = target_connection.execute(text(
                    "SELECT count(*) FROM legacy_id_mappings WHERE migration_run_id = :id"
                ), {"id": migration_id}).scalar_one()
                if mappings_count != total_source_rows + row_counts["users"]:
                    raise LegacyMigrationError("Legacy ID mapping count is inconsistent with source rows/users.")
                archive_maps = target_connection.execute(text(
                    "SELECT count(*) FROM legacy_id_mappings m WHERE m.migration_run_id = :id "
                    "AND m.target_table = 'legacy_record_archive' AND EXISTS "
                    "(SELECT 1 FROM legacy_record_archive a WHERE a.migration_run_id = m.migration_run_id "
                    "AND a.id = m.target_pk AND a.source_table = m.source_table AND a.source_pk_json = m.source_pk_json)"
                ), {"id": migration_id}).scalar_one()
                if archive_maps != total_source_rows:
                    raise LegacyMigrationError("Not every archived source row has a valid legacy-ID mapping.")
                mapped_users = target_connection.execute(text(
                    "SELECT count(*) FROM legacy_id_mappings WHERE migration_run_id = :id AND target_table = 'users'"
                ), {"id": migration_id}).scalar_one()
                if mapped_users != target_users:
                    raise LegacyMigrationError("Imported user ID mappings do not match target user rows.")
                target_connection.execute(update(run_table).where(run_table.c.id == migration_id).values(
                    status="completed", completed_at=datetime.now(timezone.utc), error_code=None,
                ))
        except Exception as exc:
            # The archive + users transaction rolls back as a unit. Keep a redacted failure marker.
            with target.begin() as target_connection:
                target_connection.execute(update(LegacyMigrationRun.__table__).where(
                    LegacyMigrationRun.id == migration_id
                ).values(status="failed", error_code=type(exc).__name__[:80]))
            if isinstance(exc, LegacyMigrationError):
                raise
            if isinstance(exc, IntegrityError):
                raise LegacyMigrationError("Target uniqueness or foreign-key constraint rejected the staged import; target rows were rolled back.") from exc
            raise LegacyMigrationError("Staged import failed and its data transaction was rolled back.") from exc

        logger.info("Migration %s completed: archived=%d users_imported=%d", migration_id, total_source_rows, row_counts["users"])
        return {"migration_id": migration_id, "status": "completed", "row_counts": row_counts,
                "total_rows": total_source_rows, "users_imported": row_counts["users"]}


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--migration-id", required=True, help="UUID used to audit and safely retry this import")
    parser.add_argument("--confirm-target-database", required=True, help="Must exactly match the staged target database name")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    source_url = os.getenv("LEGACY_DATABASE_URL")
    target_url = os.getenv("MIGRATION_TARGET_DATABASE_URL")
    if not source_url or not target_url:
        parser.error("Set LEGACY_DATABASE_URL and MIGRATION_TARGET_DATABASE_URL; values are never printed.")
    target_database = make_url(target_url).database or ""
    if target_database != args.confirm_target_database:
        parser.error("Confirmation does not match the target database name.")
    source = create_engine(source_url, pool_pre_ping=True)
    target = create_engine(target_url, pool_pre_ping=True)
    try:
        result = migrate_legacy_archive(source, target, args.migration_id)
    except LegacyMigrationError as exc:
        logger.error("Migration refused/failed: %s", exc)
        return 1
    except Exception as exc:
        # Driver exceptions can contain connection details; emit only the exception class.
        logger.error("Migration failed before completion (%s); connection details withheld.", type(exc).__name__)
        return 1
    finally:
        source.dispose()
        target.dispose()
    logger.info("Migration result: %s", json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
