"""Opt-in destructive-schema tests. Both URLs must point to disposable databases."""

import os
from pathlib import Path
from urllib.parse import urlparse

import pytest
from sqlalchemy import create_engine, inspect, text


def _disposable_url(variable: str) -> str:
    url = os.getenv(variable)
    if not url:
        pytest.skip(f"Set {variable} to run this PostgreSQL integration test")
    parsed = urlparse(url)
    database_name = parsed.path.lstrip("/")
    if not parsed.scheme.startswith("postgresql") or not database_name.endswith("_compat_test"):
        pytest.fail(f"{variable} must target a PostgreSQL database ending in _compat_test")
    return url


def _staged_url(variable: str) -> str:
    url = os.getenv(variable)
    if not url:
        pytest.skip(f"Set {variable} to run this staged PostgreSQL import test")
    parsed = urlparse(url)
    if not parsed.scheme.startswith("postgresql") or not parsed.path.lstrip("/").endswith("_migration_test"):
        pytest.fail(f"{variable} must target a PostgreSQL database ending in _migration_test")
    return url


def test_legacy_postgres_database_is_preserved_and_migration_refused(monkeypatch):
    url = _disposable_url("OPTRoute_LEGACY_TEST_DATABASE_URL")
    engine = create_engine(url)
    with engine.begin() as connection:
        if inspect(connection).get_table_names():
            pytest.fail("Legacy compatibility test database must be empty before fixture setup")
        connection.execute(text("""
            CREATE TABLE users (
                id SERIAL PRIMARY KEY, email VARCHAR(320) UNIQUE NOT NULL,
                display_name VARCHAR(160) NOT NULL, password_hash VARCHAR(256) NOT NULL,
                role VARCHAR(32) NOT NULL, active BOOLEAN NOT NULL DEFAULT TRUE
            )
        """))
        connection.execute(text("CREATE TABLE customers (id SERIAL PRIMARY KEY, user_id INTEGER REFERENCES users(id))"))
        connection.execute(text("CREATE TABLE orders (id SERIAL PRIMARY KEY, customer_id INTEGER REFERENCES customers(id), status VARCHAR(32))"))
        connection.execute(text("INSERT INTO users(email, display_name, password_hash, role) VALUES ('dispatcher@example.com', 'Existing Dispatcher', 'legacy-hash-fixture', 'dispatcher')"))
        connection.execute(text("INSERT INTO customers DEFAULT VALUES"))
        connection.execute(text("INSERT INTO orders(customer_id, status) VALUES (1, 'planned')"))

    monkeypatch.setenv("DATABASE_URL", url)
    from app.config import get_settings
    get_settings.cache_clear()
    from alembic import command
    from alembic.config import Config

    config = Config(str(Path(__file__).parents[1] / "alembic.ini"))
    with pytest.raises(RuntimeError, match="Refusing to run OpttRoute migrations"):
        command.upgrade(config, "head")

    with engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM users")).scalar_one() == 1
        assert connection.execute(text("SELECT count(*) FROM orders WHERE status = 'planned'")).scalar_one() == 1
        assert "alembic_version" not in inspect(connection).get_table_names()
    get_settings.cache_clear()
    engine.dispose()


def test_clean_postgres_database_migrates_to_current_head(monkeypatch):
    url = _disposable_url("OPTRoute_CLEAN_TEST_DATABASE_URL")
    engine = create_engine(url)
    with engine.connect() as connection:
        if inspect(connection).get_table_names():
            pytest.fail("Clean migration test database must be empty")

    monkeypatch.setenv("DATABASE_URL", url)
    from app.config import get_settings
    get_settings.cache_clear()
    from alembic import command
    from alembic.config import Config

    config = Config(str(Path(__file__).parents[1] / "alembic.ini"))
    command.upgrade(config, "head")
    with engine.connect() as connection:
        inspector = inspect(connection)
        assert {"users", "orders", "delivery_tasks", "delivery_plan_stops"}.issubset(inspector.get_table_names())
        revision = connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        assert revision == "20261222_0008"
    get_settings.cache_clear()
    engine.dispose()


def test_disposable_postgres_legacy_archive_import_preserves_source_and_login(monkeypatch):
    source_url = _disposable_url("OPTRoute_IMPORT_SOURCE_DATABASE_URL")
    target_url = _staged_url("OPTRoute_IMPORT_TARGET_DATABASE_URL")
    source_engine = create_engine(source_url)
    target_engine = create_engine(target_url)
    with source_engine.connect() as connection:
        if inspect(connection).get_table_names():
            pytest.fail("Legacy import source database must be empty before fixture setup")
    with target_engine.connect() as connection:
        if inspect(connection).get_table_names():
            pytest.fail("Legacy import target database must be empty before migration setup")

    monkeypatch.setenv("DATABASE_URL", target_url)
    from app.config import get_settings
    get_settings.cache_clear()
    from alembic import command
    from alembic.config import Config
    from pwdlib import PasswordHash
    from app.legacy_migration import migrate_legacy_archive
    from app.legacy_conversion import convert_archived_operational_data
    from app.models import Customer, DailyOrderSnapshot, DeliveryTask, LegacyRecordArchive, Order, User
    from sqlalchemy.orm import Session
    from test_legacy_migration import make_source
    from app.security import verify_password
    from datetime import datetime, timezone
    import uuid

    config = Config(str(Path(__file__).parents[1] / "alembic.ini"))
    command.upgrade(config, "head")
    legacy_password_hash = PasswordHash.recommended().hash("migration-fixture-password")
    make_source(source_url, [{
        "id": 17, "email": "dispatcher@example.com", "password_hash": legacy_password_hash,
        "role": "dispatcher", "display_name": "Existing Dispatcher", "active": True,
        "created_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
    }])
    with source_engine.connect() as connection:
        counts_before = {
            name: connection.execute(text(f'SELECT count(*) FROM "{name}"')).scalar_one()
            for name in inspect(connection).get_table_names()
        }

    migration_id = str(uuid.uuid4())
    result = migrate_legacy_archive(source_engine, target_engine, migration_id)
    assert result["status"] == "completed"
    conversion = convert_archived_operational_data(target_engine, migration_id)
    assert conversion["status"] == "completed"
    assert conversion["by_source_table"]["orders"] == {"converted": 1, "blocked": 0}
    with Session(target_engine) as db:
        user = db.get(User, "17")
        assert user.email == "dispatcher@example.com"
        assert user.password_hash == legacy_password_hash
        assert verify_password("migration-fixture-password", user.password_hash)
        assert db.query(LegacyRecordArchive).filter_by(migration_run_id=migration_id).count() == result["total_rows"]
        assert db.get(Customer, "31").latitude is None
        assert db.get(Order, "41").status == "delivered"
        assert db.query(DeliveryTask).filter_by(order_id="41").one().state == "completed"
        assert db.query(DailyOrderSnapshot).filter_by(order_id="41").count() == 1
    with source_engine.connect() as connection:
        counts_after = {
            name: connection.execute(text(f'SELECT count(*) FROM "{name}"')).scalar_one()
            for name in inspect(connection).get_table_names()
        }
    assert counts_after == counts_before
    assert result["total_rows"] == sum(counts_before.values())
    get_settings.cache_clear()
    source_engine.dispose()
    target_engine.dispose()
