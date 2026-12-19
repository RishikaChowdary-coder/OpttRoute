import asyncio

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.dependencies import require_roles
from app.main import app, create_user, health, login, me
from app.models import User, UserRole
from app.schemas import LoginRequest, UserCreate
from app.security import hash_password, verify_password

engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
Base.metadata.create_all(bind=engine)


@pytest.fixture(autouse=True)
def reset_database():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)


def test_health_checks_database():
    with TestingSession() as db:
        response = health(db)
    assert response.model_dump() == {"status": "ok", "database": "connected"}


def test_initial_api_contracts_are_registered():
    paths = app.openapi()["paths"]
    assert "/api/v1/health" in paths
    assert "/api/v1/auth/token" in paths
    assert "/api/v1/auth/me" in paths
    assert "/api/v1/users" in paths


def test_cors_preflight_allows_frontend_login_and_application_headers():
    async def send_preflight():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.options("/api/v1/auth/token", headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization,content-type,idempotency-key,x-proof-type,x-captured-at",
            })

    response = asyncio.run(send_preflight())
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert "POST" in response.headers["access-control-allow-methods"]
    allowed_headers = response.headers["access-control-allow-headers"].lower()
    for header in ("authorization", "content-type", "idempotency-key", "x-proof-type", "x-captured-at"):
        assert header in allowed_headers


def test_login_returns_bearer_token_and_identity():
    with TestingSession() as db:
        user = User(
            email="dispatch@example.com",
            full_name="Dispatch User",
            password_hash=hash_password("test-password-long-enough"),
            role=UserRole.DISPATCHER.value,
        )
        db.add(user)
        db.commit()
        db.refresh(user)

        token = login(LoginRequest(email="dispatch@example.com", password="test-password-long-enough"), db)
        identity = me(user)

    assert token.token_type == "bearer"
    assert token.expires_in > 0
    assert identity.role == UserRole.DISPATCHER
    assert identity.email == "dispatch@example.com"


def test_login_upgrades_legacy_argon2_hash_without_changing_user_identity():
    from pwdlib import PasswordHash

    with TestingSession() as db:
        user = User(email="legacy@example.com", full_name="Legacy User",
            password_hash=PasswordHash.recommended().hash("legacy-password-long"),
            role=UserRole.DISPATCHER.value)
        db.add(user)
        db.commit()
        user_id = user.id

        result = login(LoginRequest(email="legacy@example.com", password="legacy-password-long"), db)
        db.refresh(user)

        assert result.access_token
        assert user.id == user_id
        assert user.password_hash.startswith("pbkdf2_sha256$")
        assert verify_password("legacy-password-long", user.password_hash)


def test_login_with_wrong_legacy_password_does_not_rehash():
    from pwdlib import PasswordHash

    with TestingSession() as db:
        legacy_hash = PasswordHash.recommended().hash("correct-password-long")
        db.add(User(email="legacy@example.com", full_name="Legacy User", password_hash=legacy_hash,
                    role=UserRole.DISPATCHER.value))
        db.commit()
        with pytest.raises(HTTPException) as error:
            login(LoginRequest(email="legacy@example.com", password="incorrect-password"), db)
        assert error.value.status_code == 401
        assert db.query(User).filter_by(email="legacy@example.com").one().password_hash == legacy_hash


def test_login_rejects_invalid_password():
    with TestingSession() as db:
        db.add(User(
            email="dispatch@example.com",
            full_name="Dispatch User",
            password_hash=hash_password("test-password-long-enough"),
            role=UserRole.DISPATCHER.value,
        ))
        db.commit()
        with pytest.raises(HTTPException) as error:
            login(LoginRequest(email="dispatch@example.com", password="wrong-password"), db)
    assert error.value.status_code == 401


def test_dispatcher_role_guard_allows_dispatcher_and_rejects_rider():
    guard = require_roles(UserRole.DISPATCHER)
    dispatcher = User(email="dispatch@example.com", full_name="Dispatch", password_hash="x", role="dispatcher")
    rider = User(email="rider@example.com", full_name="Rider", password_hash="x", role="rider")

    assert guard(user=dispatcher) is dispatcher
    with pytest.raises(HTTPException) as error:
        guard(user=rider)
    assert error.value.status_code == 403


def test_dispatcher_can_provision_a_role_account():
    with TestingSession() as db:
        dispatcher = User(email="dispatch@example.com", full_name="Dispatch", password_hash="x", role="dispatcher")
        created = create_user(
            UserCreate(email="rider@example.com", full_name="Rider User", password="another-long-password", role=UserRole.RIDER),
            db,
            dispatcher,
        )
        assert created.role == UserRole.RIDER.value
        assert created.password_hash != "another-long-password"

