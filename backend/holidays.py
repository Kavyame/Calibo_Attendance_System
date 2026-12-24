"""Academy-wide holidays and other non-working days."""

from calendar import monthrange
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from .admin import DB, lock_row, write
from .auth import User, current_user, require_roles
from .leave_attendance import apply_approval

router = APIRouter(tags=["Holidays"])
Admin = Annotated[User, Depends(require_roles("ADMIN"))]
SignedIn = Annotated[User, Depends(current_user)]


class HolidayName(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    holiday_name: str = Field(min_length=1, max_length=150)


class Holiday(HolidayName):
    holiday_date: date = Field(ge=date(1000, 1, 1))


@router.get("/holidays", response_model=list[Holiday])
def list_holidays(db: DB, user: SignedIn, year: int | None = Query(None, ge=1000, le=9999),
                  month: int | None = Query(None, ge=1, le=12)):
    """List the academy calendar, optionally by year or by year and month."""
    if month is not None and year is None:
        raise HTTPException(422, "Supply a year when filtering by month.")
    query = "SELECT holiday_date, holiday_name FROM holidays"
    params = {}
    if year is not None:
        last_month = month or 12
        params = {"start": date(year, month or 1, 1),
                  "end": date(year, last_month, monthrange(year, last_month)[1])}
        query += " WHERE holiday_date BETWEEN :start AND :end"
    return db.execute(text(query + " ORDER BY holiday_date"), params).mappings().all()


@router.post("/admin/holidays", status_code=201)
def add_holiday(body: Holiday, db: DB, admin: Admin) -> Holiday:
    """Exclude this date from all batches without deleting existing marks."""
    with write(db):
        try:
            db.execute(text("""
                INSERT INTO holidays (holiday_date, holiday_name, created_by)
                VALUES (:holiday_date, :holiday_name, :actor)
            """), {**body.model_dump(), "actor": admin.user_id})
        except IntegrityError:
            raise HTTPException(409, "A holiday already exists on this date.") from None
    return body


def lock_holiday(db, day):
    return lock_row(db, "SELECT holiday_date, holiday_name FROM holidays WHERE holiday_date=:day",
                    {"day": day}, "Holiday")


@router.patch("/admin/holidays/{holiday_date}")
def rename_holiday(holiday_date: date, body: HolidayName, db: DB, admin: Admin) -> Holiday:
    with write(db):
        lock_holiday(db, holiday_date)
        db.execute(text("UPDATE holidays SET holiday_name=:name WHERE holiday_date=:day"),
                   {"name": body.holiday_name, "day": holiday_date})
    return Holiday(holiday_date=holiday_date, holiday_name=body.holiday_name)


@router.delete("/admin/holidays/{holiday_date}")
def remove_holiday(holiday_date: date, db: DB, admin: Admin):
    """Restore the working day, including leave approved while it was a holiday."""
    params = {"day": holiday_date}
    with write(db):
        # Lock leave before the calendar, in the same order as a leave decision.
        suffix = " FOR UPDATE" if db.dialect.name == "mysql" else ""
        approvals = db.execute(text("""
            SELECT v.leave_id, v.enrollment_id, v.duration, l.learner_id, l.batch_id
            FROM leave_applications v
            JOIN learner_batches l ON l.enrollment_id=v.enrollment_id
            WHERE v.leave_status='APPROVED' AND :day BETWEEN v.from_date AND v.to_date
        """ + suffix), params).mappings().all()
        lock_holiday(db, holiday_date)
        db.execute(text("DELETE FROM holidays WHERE holiday_date=:day"), params)
        restored = 0
        for row in approvals:
            # Reconcile this date only. Never replay the entire leave period.
            request = dict(row, from_date=holiday_date, to_date=holiday_date)
            restored += apply_approval(db, request, admin.user_id)
    return {"holiday_date": holiday_date, "attendance_days_updated": restored}
