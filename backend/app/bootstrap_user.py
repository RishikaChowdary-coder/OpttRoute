"""Create the first dispatcher account after applying database migrations."""

import argparse
import getpass

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models import User, UserRole
from app.security import hash_password


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email", required=True)
    parser.add_argument("--name", required=True)
    args = parser.parse_args()
    password = getpass.getpass("Initial dispatcher password (12+ characters): ")
    if len(password) < 12:
        parser.error("Password must be at least 12 characters")
    with SessionLocal() as db:
        existing = db.query(User).filter(func.lower(User.email) == args.email.lower()).first()
        if existing:
            parser.error("That email already exists")
        db.add(User(
            email=args.email.lower(),
            full_name=args.name,
            password_hash=hash_password(password),
            role=UserRole.DISPATCHER.value,
        ))
        db.commit()
    print("Dispatcher account created.")


if __name__ == "__main__":
    main()

