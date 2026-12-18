import jwt
import pytest
from pydantic import ValidationError

from app.auth import create_access_token, hash_password, verify_password
from app.config import settings
from app.models import User
from app.schemas import TokenRequest


def test_password_hash_verifies_and_is_not_plaintext():
    encoded = hash_password("example-demo-password")
    assert encoded != "example-demo-password"
    assert verify_password("example-demo-password", encoded)
    assert not verify_password("wrong-password", encoded)


def test_token_contains_user_identity_and_expiry():
    token = create_access_token(User(id=42, role="dispatcher"))
    claims = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
    assert claims["sub"] == "42"
    assert claims["role"] == "dispatcher"
    assert claims["exp"] > claims["iat"]


def test_login_input_validates_email_and_password():
    assert TokenRequest(email="person@example.com", password="x").email == "person@example.com"
    with pytest.raises(ValidationError):
        TokenRequest(email="not-an-email", password="x")

