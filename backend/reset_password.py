"""Local database operator tool for trainer and learner accounts. Stop the API first."""

import argparse
from getpass import getpass

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from .admin_models import AccountPassword
from .auth import hasher
from .database import build_engine, prompt_db_credentials


def reset_password(engine, email):
    with engine.connect() as db:
        account = db.execute(text("""
            SELECT user_id, full_name, email, user_role FROM users
            WHERE email=:email AND user_role IN ('TRAINER', 'LEARNER')
        """), {"email": email.strip()}).mappings().first()
    if not account:
        raise ValueError("No trainer or learner found with this email.")

    print(f"{account['user_role']} #{account['user_id']} - {account['full_name']} ({account['email']})")
    try:
        password = TypeAdapter(AccountPassword).validate_python(
            getpass("New application password (12 to 256 characters): ")
        ).get_secret_value()
    except ValidationError:
        raise ValueError("Choose a password of 12 to 256 characters. Avoid the sample placeholder.") from None
    if password != getpass("Confirm new application password: "):
        raise ValueError("Passwords did not match. No changes made.")

    with engine.begin() as db:
        result = db.execute(text("""
            UPDATE users SET password_hash=:new_hash
            WHERE user_id=:user_id AND email=:email AND user_role=:user_role
        """), {**account, "new_hash": hasher.hash(password)})
        if result.rowcount != 1:
            raise ValueError("Account changed. Check the email and try again.")
    print("Password updated.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("email", help="Trainer or learner email")
    args = parser.parse_args()
    prompt_db_credentials()
    engine = build_engine()
    try:
        reset_password(engine, args.email)
    finally:
        engine.dispose()


if __name__ == "__main__":
    try:
        main()
    except ValueError as exc:
        raise SystemExit(str(exc))
    except SQLAlchemyError:
        raise SystemExit("Check the MySQL connection and database permissions.")
