import base64
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

import jwt
from jwt import InvalidTokenError
from pwdlib import PasswordHash

from app.config import get_settings

ALGORITHM = "HS256"
HASH_ITERATIONS = 600_000
LEGACY_PASSWORD_HASHER = PasswordHash.recommended()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, HASH_ITERATIONS)
    return "pbkdf2_sha256${}${}${}".format(
        HASH_ITERATIONS,
        base64.urlsafe_b64encode(salt).decode(),
        base64.urlsafe_b64encode(digest).decode(),
    )


def verify_password(password: str, encoded: str) -> bool:
    """Verify current PBKDF2 and legacy pwdlib Argon2 hashes."""
    if encoded.startswith("pbkdf2_sha256$"):
        return _verify_pbkdf2(password, encoded)
    try:
        return LEGACY_PASSWORD_HASHER.verify(password, encoded)
    except Exception:
        # Malformed or unsupported legacy encodings must fail closed at login.
        return False


def verify_password_and_update(password: str, encoded: str) -> tuple[bool, str | None]:
    """Verify a password and return a replacement hash only when upgrade is needed."""
    if not verify_password(password, encoded):
        return False, None
    if encoded.startswith("pbkdf2_sha256$"):
        return True, None
    return True, hash_password(password)


def _verify_pbkdf2(password: str, encoded: str) -> bool:
    try:
        if len(encoded) > 256:
            return False
        scheme, iterations, salt_text, digest_text = encoded.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        rounds = int(iterations)
        if not 100_000 <= rounds <= 2_000_000:
            return False
        salt = base64.urlsafe_b64decode(salt_text.encode())
        expected = base64.urlsafe_b64decode(digest_text.encode())
        if not 16 <= len(salt) <= 64 or len(expected) != hashlib.sha256().digest_size:
            return False
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, rounds)
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError, OverflowError):
        return False


def create_access_token(user_id: str, role: str) -> tuple[str, int]:
    settings = get_settings()
    expires_in = settings.access_token_expire_minutes * 60
    now = datetime.now(timezone.utc)
    token = jwt.encode(
        {"sub": user_id, "role": role, "iat": now, "exp": now + timedelta(seconds=expires_in)},
        settings.jwt_secret_key,
        algorithm=ALGORITHM,
    )
    return token, expires_in


def decode_access_token(token: str) -> dict:
    try:
        return jwt.decode(token, get_settings().jwt_secret_key, algorithms=[ALGORITHM])
    except InvalidTokenError as exc:
        raise ValueError("Invalid or expired access token") from exc

