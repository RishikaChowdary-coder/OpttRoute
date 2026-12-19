import pytest

from app.security import create_access_token, decode_access_token, hash_password, verify_password, verify_password_and_update


def test_password_hash_verifies_and_is_salted():
    first = hash_password("a-long-test-password")
    second = hash_password("a-long-test-password")

    assert first != second
    assert verify_password("a-long-test-password", first)
    assert not verify_password("incorrect-password", first)


def test_legacy_pwdlib_argon2_hash_verifies_and_is_upgraded():
    from pwdlib import PasswordHash

    legacy_hash = PasswordHash.recommended().hash("legacy-user-password")
    assert legacy_hash.startswith("$argon2id$")
    assert verify_password("legacy-user-password", legacy_hash)
    assert not verify_password("wrong-password", legacy_hash)

    valid, upgraded_hash = verify_password_and_update("legacy-user-password", legacy_hash)
    assert valid
    assert upgraded_hash is not None
    assert upgraded_hash.startswith("pbkdf2_sha256$")
    assert verify_password("legacy-user-password", upgraded_hash)


def test_invalid_legacy_hash_is_rejected():
    assert not verify_password("anything", "$argon2id$not-a-valid-hash")
    assert verify_password_and_update("anything", "$argon2id$not-a-valid-hash") == (False, None)


def test_pbkdf2_hash_with_unbounded_work_factor_is_rejected():
    # Stored hashes are data inputs; a corrupt value must not trigger unbounded CPU work.
    assert not verify_password("anything", "pbkdf2_sha256$999999999999$YWJj$YWJj")


def test_access_token_carries_subject_and_role():
    token, expires_in = create_access_token("user-123", "dispatcher")
    claims = decode_access_token(token)

    assert claims["sub"] == "user-123"
    assert claims["role"] == "dispatcher"
    assert expires_in > 0


def test_dispatcher_password_reset_updates_existing_user_only(tmp_path, monkeypatch):
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session, sessionmaker

    from app.database import Base
    from app.models import User
    import app.reset_dispatcher_password as reset_cli

    engine = create_engine(f"sqlite:///{tmp_path / 'password-reset.db'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    with sessions.begin() as db:
        dispatcher = User(email="dispatcher@example.com", full_name="Dispatcher",
            password_hash=hash_password("old-dispatcher-password"), role="dispatcher")
        other_user = User(email="rider@example.com", full_name="Rider",
            password_hash=hash_password("old-rider-password"), role="rider")
        db.add_all([dispatcher, other_user])
        db.flush()
        dispatcher_id, other_id = dispatcher.id, other_user.id
        previous_other_hash = other_user.password_hash

    monkeypatch.setattr(reset_cli, "SessionLocal", sessions)
    with pytest.raises(RuntimeError, match="requires the API's PostgreSQL"):
        reset_cli.reset_password("Dispatcher@Example.com", "new-dispatcher-password")
    reset_cli.reset_password("Dispatcher@Example.com", "new-dispatcher-password", required_dialect="sqlite")

    with Session(engine) as db:
        dispatcher = db.scalar(select(User).where(User.id == dispatcher_id))
        other_user = db.scalar(select(User).where(User.id == other_id))
        assert verify_password("new-dispatcher-password", dispatcher.password_hash)
        assert other_user.password_hash == previous_other_hash
        assert db.query(User).count() == 2

    with pytest.raises(LookupError):
        reset_cli.reset_password("missing@example.com", "new-dispatcher-password", required_dialect="sqlite")
    engine.dispose()

