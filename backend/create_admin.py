"""Create the first administrator locally with python -m backend.create_admin."""

from getpass import getpass

from pydantic import EmailStr, TypeAdapter, ValidationError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from .auth import hasher
from .database import build_engine, check_schema, prompt_db_credentials


def has_admin(db):
    return bool(db.scalar(text("SELECT 1 FROM users WHERE user_role = 'ADMIN' LIMIT 1")))


def create_admin(engine, name: str, email: str, password: str):
    name = name.strip()
    if not 1 <= len(name) <= 150:
        raise ValueError("Enter a name with 1 to 150 characters.")
    try:
        email = TypeAdapter(EmailStr).validate_python(email.strip())
    except ValidationError:
        raise ValueError("Enter a valid email address.") from None
    if len(password) < 12:
        raise ValueError("Use at least 12 characters for the new application password.")

    password_hash = hasher.hash(password)
    with engine.begin() as db:
        if has_admin(db):
            raise ValueError("An admin account already exists. No changes made.")
        db.execute(text("""
            INSERT INTO users (full_name, email, password_hash, user_role)
            VALUES (:name, :email, :password_hash, 'ADMIN')
        """), {"name": name, "email": email, "password_hash": password_hash})


def main():
    prompt_db_credentials()
    engine = build_engine()
    try:
        check_schema(engine)
        with engine.connect() as db:
            if has_admin(db):
                print("An admin account already exists. No changes made.")
                return
        print(f"Create the first application admin in {engine.url.database}.")
        name = input("Full name: ")
        email = input("Admin email: ")
        password = getpass("New app password (at least 12 characters): ")
        if password != getpass("Confirm app password: "):
            raise ValueError("Passwords did not match. No changes made.")
        create_admin(engine, name, email, password)
        print("Admin account created.")
    finally:
        engine.dispose()


if __name__ == "__main__":
    try:
        main()
    except IntegrityError:
        raise SystemExit("Could not create the admin. Check whether the email is already in use.")
    except SQLAlchemyError:
        raise SystemExit("Check your MySQL connection and database permissions.")
    except (ValueError, RuntimeError) as exc:
        raise SystemExit(str(exc))
