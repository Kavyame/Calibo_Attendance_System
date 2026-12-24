"""Read-only reports with a shared JSON, Excel and CSV access policy."""

from calendar import monthrange
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response

from .admin import DB
from .attendance_rules import today
from .auth import User, current_user, require_roles
from .report_data import read_roster
from .report_exports import DOWNLOADS, deliver

Staff = Annotated[User, Depends(require_roles("ADMIN", "TRAINER"))]
SignedIn = Annotated[User, Depends(current_user)]
Year = Annotated[int, Query(ge=1000, le=9999)]
Month = Annotated[int, Query(ge=1, le=12)]
BatchId = Annotated[int | None, Query(gt=0)]
Format = Annotated[Literal["json", "csv", "xlsx"], Query(alias="format")]


def private_report(response: Response):
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(prefix="/reports", tags=["Reports and analytics"],
                   dependencies=[Depends(private_report)], responses=DOWNLOADS)


def period(year, month):
    return date(year, month, 1), date(year, month, monthrange(year, month)[1])


def report(db, user, start, end, batch_id, kind, file_format, learner_id=None):
    data = read_roster(db, user, start, end, batch_id, learner_id)
    result = {
        "period": {"from_date": start, "to_date": min(end, today())},
        "summary": {"total_learners": len({uid for _, uid in data.people}), **data.totals(data.people)},
    }
    if kind == "daily":
        result["records"] = data.history()
    elif kind == "monthly":
        result["learners"] = data.learner_rows()
    elif kind == "batches":
        result["batches"] = data.batch_rows()
    else:
        result["enrollments"] = data.learner_rows()
        result["records"] = sorted(data.history(), key=lambda row: row["attendance_date"])
        result["leave_history"] = data.leaves
    label = start.isoformat() if kind == "daily" else start.strftime("%Y-%m")
    return deliver(result, file_format, f"attendance-{kind}-{label}")


@router.get("/daily")
def daily_attendance(attendance_date: date, db: DB, user: Staff,
                     batch_id: BatchId = None, file_format: Format = "json"):
    """Daily roster with half-day credits, pending, holiday and unmarked statuses."""
    return report(db, user, attendance_date, attendance_date, batch_id, "daily", file_format)


@router.get("/monthly")
def monthly_attendance(year: Year, month: Month, db: DB, user: Staff,
                       batch_id: BatchId = None, file_format: Format = "json"):
    """Learner totals by batch through today. Only completed attendance counts toward percentages."""
    return report(db, user, *period(year, month), batch_id, "monthly", file_format)


@router.get("/batches")
def batch_summary(year: Year, month: Month, db: DB, user: Staff,
                  batch_id: BatchId = None, file_format: Format = "json"):
    """Batch comparison with both the overall rate and the mean of individual learner rates."""
    return report(db, user, *period(year, month), batch_id, "batches", file_format)


@router.get("/learners/{learner_id}")
def learner_report(learner_id: int, year: Year, month: Month, db: DB, user: SignedIn,
                   batch_id: BatchId = None, file_format: Format = "json"):
    """Monthly totals, dated attendance and leave history. Learners can view only their own report."""
    return report(db, user, *period(year, month), batch_id, "learner", file_format, learner_id)
