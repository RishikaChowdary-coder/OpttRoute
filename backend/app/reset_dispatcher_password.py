"""Safely reset the existing dispatcher@example.com account password."""

import getpass
import sys

from sqlalchemy import func, select

from app.database import SessionLocal
from app.models import User, UserRole
from app.security import hash_password


TARGET_EMAIL = "dispatcher@example.com"
MINIMUM_PASSWORD_LENGTH = 12


def reset_password(email: str, new_password: str, *, required_dialect: str = "postgresql") -> None:
    """Update only the password hash of an already-existing dispatcher."""
    if len(new_password) < MINIMUM_PASSWORD_LENGTH:
        raise ValueError(f"Password must be at least {MINIMUM_PASSWORD_LENGTH} characters")

    normalized_email = email.strip().lower()
    with SessionLocal.begin() as db:
        if db.get_bind().dialect.name != required_dialect:
            raise RuntimeError(
                "Refusing password reset: this CLI requires the API's PostgreSQL database. "
                "Run it inside the API container or configure DATABASE_URL to that database."
            )
        user = db.scalar(select(User).where(func.lower(User.email) == normalized_email))
        if user is None:
            raise LookupError(f"No existing account found for {normalized_email}")
        if user.role != UserRole.DISPATCHER.value:
            raise ValueError(f"{normalized_email} is not a dispatcher account")
        user.password_hash = hash_password(new_password)


def main() -> int:
    new_password = getpass.getpass(f"New password for {TARGET_EMAIL} (12+ characters): ")
    confirmation = getpass.getpass("Confirm new password: ")
    if new_password != confirmation:
        print("Passwords do not match. No changes were made.", file=sys.stderr)
        return 1

    try:
        reset_password(TARGET_EMAIL, new_password)
    except (LookupError, ValueError, RuntimeError) as exc:
        print(f"Password reset failed: {exc}", file=sys.stderr)
        return 1

    print(f"Password updated for existing dispatcher account {TARGET_EMAIL}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
