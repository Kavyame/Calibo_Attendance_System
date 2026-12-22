"""MySQL configuration and read-only startup checks."""

import os
from getpass import getpass
from pathlib import Path

from dotenv import load_dotenv
from fastapi import Request
from sqlalchemy import URL, Engine, create_engine, inspect

load_dotenv(Path(__file__).with_name(".env"), interpolate=False)

REQUIRED_TABLES = {
    "users", "learners", "trainers", "courses", "batches",
    "learner_batches", "trainer_batches", "attendance", "holidays",
    "leave_applications", "leave_approvals", "attendance_audit_logs",
    "notifications", "system_settings",
}


def prompt_db_credentials() -> None:
    if not os.getenv("DB_USER"):
        os.environ["DB_USER"] = input("MySQL username: ").strip()
    if not os.getenv("DB_PASSWORD"):
        os.environ["DB_PASSWORD"] = getpass("MySQL password: ")


def get_connection(request: Request):
    with request.app.state.engine.connect() as connection:
        yield connection


def build_engine() -> Engine:
    user = os.getenv("DB_USER")
    password = os.getenv("DB_PASSWORD")
    if not user or not password:
        raise ValueError("Set DB_USER and DB_PASSWORD or run python -m backend.")
    try:
        port = int(os.getenv("DB_PORT", "3306"))
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        raise ValueError("DB_PORT must be a number between 1 and 65535.") from None

    url = URL.create(
        "mysql+mysqlconnector",
        username=user,
        password=password,
        host=os.getenv("DB_HOST", "127.0.0.1"),
        port=port,
        database=os.getenv("DB_NAME", "calibo_attendance"),
        query={"charset": "utf8mb4"},
    )
    return create_engine(
        url, pool_pre_ping=True, pool_recycle=1800, hide_parameters=True,
        connect_args={"connection_timeout": 5},
    )


def check_schema(engine: Engine) -> None:
    missing = REQUIRED_TABLES.difference(inspect(engine).get_table_names())
    if missing:
        names = ", ".join(sorted(missing))
        raise RuntimeError(f"Missing or inaccessible tables: {names}. Check database/01_schema.sql.")
