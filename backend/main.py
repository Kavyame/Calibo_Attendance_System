"""Run from the project root with python -m backend."""

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from . import admin, assignments, attendance, auth, batches, dashboards, holidays, leaves, notifications, recovery, reports
from .database import REQUIRED_TABLES, build_engine, check_schema


@asynccontextmanager
async def lifespan(app: FastAPI):
    engine = build_engine()
    try:
        try:
            check_schema(engine)
        except SQLAlchemyError:
            raise RuntimeError(
                "Cannot open the MySQL database. Check the server, port, database "
                "name, username, password and access permissions."
            ) from None
        app.state.engine = engine
        app.state.sessions = auth.Sessions()
        app.state.recovery = recovery.Recovery()
        print(f"MySQL connected. All {len(REQUIRED_TABLES)} required tables found.")
        yield
    finally:
        engine.dispose()


app = FastAPI(title="Calibo Attendance API", lifespan=lifespan)
app.include_router(auth.router)
app.include_router(recovery.router)
app.include_router(batches.router)
app.include_router(admin.router)
app.include_router(assignments.router)
app.include_router(attendance.router)
app.include_router(leaves.router)
app.include_router(holidays.router)
app.include_router(notifications.router)
app.include_router(reports.router)
app.include_router(dashboards.router)


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, exc: RequestValidationError):
    # The default response can echo the submitted password or the entire form.
    detail = [
        {key: error[key] for key in ("loc", "msg", "type")}
        for error in exc.errors()
    ]
    return JSONResponse(status_code=422, content={"detail": detail})


@app.get("/health")
def health(request: Request):
    """Check the live database connection without reading learner data."""
    try:
        with request.app.state.engine.connect() as connection:
            connection.execute(text("SELECT 1")).scalar_one()
    except SQLAlchemyError:
        raise HTTPException(status_code=503, detail="Database unavailable") from None
    return {"status": "ok", "database": "connected"}


# Register the compiled client last so API endpoints and Swagger take priority.
frontend = Path(__file__).resolve().parents[1] / "frontend" / "dist"
if (frontend / "index.html").is_file():
    app.mount("/", StaticFiles(directory=frontend, html=True), name="frontend")
