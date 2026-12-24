"""Attendance policies shared by daily entry and learner history."""

from datetime import date, datetime, timedelta, timezone
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, PositiveInt, model_validator

IST = timezone(timedelta(hours=5, minutes=30))
Mark = Literal["PRESENT", "ABSENT", "LATE"]


def today() -> date:
    return datetime.now(IST).date()


class Correction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Mark


class Entry(Correction):
    learner_id: PositiveInt


class Submission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    batch_id: PositiveInt
    attendance_date: date
    records: list[Entry]

    @model_validator(mode="after")
    def unique_learners(self):
        if len({row.learner_id for row in self.records}) != len(self.records):
            raise ValueError("Only one mark per learner is allowed.")
        return self


def resolve_mark(row, mark):
    """Return the stored status, linked leave and mark for any remaining half."""
    decision = row["leave_status"]
    if decision == "PENDING" or (decision == "APPROVED" and row["duration"] == "FULL_DAY"):
        if mark is not None:
            raise HTTPException(409, "Omit learners on full-day or pending leave from records.")
        return ("PENDING" if decision == "PENDING" else "ON_LEAVE", row["application_id"], None)
    if mark is None:
        raise HTTPException(422, f"Missing attendance for learner {row['learner_id']}.")
    if decision == "APPROVED":
        return ("ON_LEAVE", row["application_id"], mark)
    return (mark, None, None)


def summary(records, *, grouped=False):
    """Use completed marks only. Unmarked dates are not assumed to be absences."""
    counts = {"PRESENT": 0, "LATE": 0, "ABSENT": 0, "ON_LEAVE": 0}
    pending = 0
    for row in records:
        # Dashboard queries combine identical marks before sending them to Python.
        weight = row["occurrences"] if grouped else 1
        status = row["attendance_status"]
        if status == "PENDING":
            pending += weight
        elif status == "ON_LEAVE" and row["duration"] == "HALF_DAY":
            counts["ON_LEAVE"] += weight * 0.5
            if row["other_half_status"]:
                counts[row["other_half_status"]] += weight * 0.5
        else:
            counts[status] += weight

    attended = counts["PRESENT"] + counts["LATE"]
    denominator = attended + counts["ABSENT"]
    return {
        "present_days": counts["PRESENT"],
        "late_days": counts["LATE"],
        "absent_days": counts["ABSENT"],
        "approved_leave_days": counts["ON_LEAVE"],
        "pending_days": pending,
        "countable_days": denominator,
        "attendance_percentage": round(attended * 100 / denominator, 2) if denominator else None,
    }
