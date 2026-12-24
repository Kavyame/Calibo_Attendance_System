"""Daily attendance, corrections and personal history."""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import text

from .admin import DB, lock_row, write
from .assignments import as_date
from .attendance_rules import Correction, Submission, resolve_mark, summary, today
from .auth import User, require_roles
from .leave_attendance import with_pending

router = APIRouter(prefix="/attendance", tags=["Attendance"])
Staff = Annotated[User, Depends(require_roles("ADMIN", "TRAINER"))]
Learner = Annotated[User, Depends(require_roles("LEARNER"))]
Admin = Annotated[User, Depends(require_roles("ADMIN"))]


def check_day(db, user, batch_id, day, *, editing=False):
    params = {"batch": batch_id, "uid": user.user_id, "day": day, "today": today()}
    if user.user_role == "TRAINER":
        # Require current access as well as an assignment covering the selected date.
        for target in (params["today"], day):
            if not db.scalar(text("""
                SELECT 1 FROM trainer_batches WHERE trainer_id=:uid AND batch_id=:batch
                AND start_date <= :target AND (end_date IS NULL OR end_date >= :target) LIMIT 1
            """), {**params, "target": target}):
                raise HTTPException(403, "You are not assigned to this batch for the selected date.")
    query = "SELECT start_date, end_date, batch_status FROM batches WHERE batch_id=:batch"
    if editing:
        batch = lock_row(db, query, params, "Batch")
    else:
        batch = db.execute(text(query), params).mappings().first()
        if not batch:
            raise HTTPException(404, "Batch not found.")
    if day > params["today"] or not as_date(batch["start_date"]) <= day <= as_date(batch["end_date"]):
        raise HTTPException(422, "Choose a date in this batch up to today.")
    if editing and batch["batch_status"] != "ACTIVE" and user.user_role != "ADMIN":
        raise HTTPException(409, "Only an admin can edit attendance for a closed batch.")
    suffix = " FOR SHARE" if editing and db.dialect.name == "mysql" else ""
    if db.scalar(text("SELECT 1 FROM holidays WHERE holiday_date=:day" + suffix), params):
        raise HTTPException(409, "The selected date is a holiday or non-working day.")


def day_rows(db, batch_id, day, *, editing=False):
    # Read the roster as of the teaching day, including learners who later transferred.
    # Lock current rows on submission so two requests cannot silently overwrite marks.
    suffix = " FOR UPDATE" if editing and db.dialect.name == "mysql" else ""
    rows = db.execute(text("""
        SELECT lb.enrollment_id, l.learner_id, l.learner_code, u.full_name, u.is_active,
               a.attendance_id, a.attendance_status, a.leave_id, a.other_half_status,
               v.leave_id AS application_id, v.leave_status, v.duration
        FROM learner_batches lb
        JOIN learners l ON l.learner_id=lb.learner_id
        JOIN users u ON u.user_id=l.learner_id
        LEFT JOIN attendance a ON a.enrollment_id=lb.enrollment_id AND a.attendance_date=:day
        LEFT JOIN leave_applications v ON v.enrollment_id=lb.enrollment_id
            AND v.leave_status IN ('APPROVED', 'PENDING') AND :day BETWEEN v.from_date AND v.to_date
        WHERE lb.batch_id=:batch AND lb.start_date <= :day
          AND (lb.end_date IS NULL OR lb.end_date >= :day)
          AND (u.is_active=1 OR a.attendance_id IS NOT NULL)
        ORDER BY l.learner_id
    """ + suffix), {"batch": batch_id, "day": day}).mappings().all()
    if len({r["learner_id"] for r in rows}) != len(rows):
        raise HTTPException(409, "Resolve overlapping enrollments or leave applications before marking.")
    return rows


@router.get("/batches/{batch_id}")
def daily_roster(batch_id: int, attendance_date: date, user: Staff, db: DB):
    """Read the dated roster before submitting or correcting attendance."""
    check_day(db, user, batch_id, attendance_date)
    result = []
    for row in day_rows(db, batch_id, attendance_date):
        protected = row["leave_status"] == "PENDING" or (
            row["leave_status"] == "APPROVED" and row["duration"] == "FULL_DAY"
        )
        result.append({
            "learner_id": row["learner_id"], "learner_code": row["learner_code"],
            "full_name": row["full_name"], "attendance_id": row["attendance_id"],
            "attendance_status": "PENDING" if row["leave_status"] == "PENDING" else row["attendance_status"],
            "other_half_status": row["other_half_status"],
            "leave_status": row["leave_status"], "leave_duration": row["duration"],
            "needs_mark": bool(row["is_active"] and not protected and (
                row["attendance_id"] is None or
                (row["duration"] == "HALF_DAY" and row["other_half_status"] is None)
            )),
        })
    return result


def save_update(db, attendance_id, values, actor):
    # The log_attendance_correction trigger captures both versions and the actor.
    status, leave_id, other = values
    db.execute(text("""
        UPDATE attendance SET attendance_status=:status, leave_id=:leave_id,
            other_half_status=:other, marked_by=:actor WHERE attendance_id=:id
    """), dict(status=status, leave_id=leave_id, other=other, actor=actor, id=attendance_id))


@router.post("/bulk")
def submit(body: Submission, user: Staff, db: DB):
    """Submit all missing marks. Omit pending and full-day leave. A matching retry is safe."""
    marks = {item.learner_id: item.status for item in body.records}
    batch, day = body.batch_id, body.attendance_date
    with write(db):
        check_day(db, user, batch, day, editing=True)
        roster = [r for r in day_rows(db, batch, day, editing=True) if r["is_active"]]
        if not roster:
            raise HTTPException(409, "No active learners found on this date.")
        if marks.keys() - {r["learner_id"] for r in roster}:
            raise HTTPException(422, "Records include an inactive or unassigned learner.")
        inserts = []
        filled = 0
        for row in roster:
            uid = row["learner_id"]
            existing = row["attendance_id"]
            half_unmarked = (row["attendance_status"] == "ON_LEAVE"
                             and row["duration"] == "HALF_DAY" and row["other_half_status"] is None)
            if existing and uid not in marks and not half_unmarked:
                continue
            values = resolve_mark(row, marks.get(uid))
            if values[0] == "PENDING":
                # The application supplies a temporary status until review.
                continue
            if existing:
                if half_unmarked and row["leave_id"] == values[1] and values[2]:
                    save_update(db, existing, values, user.user_id)
                    filled += 1
                elif values != (row["attendance_status"], row["leave_id"], row["other_half_status"]):
                    raise HTTPException(409, "Attendance already exists. Use the correction endpoint.")
                continue
            inserts.append(dict(enrollment_id=row["enrollment_id"], learner_id=uid,
                                batch_id=batch, day=day, status=values[0], leave_id=values[1],
                                other=values[2], actor=user.user_id))
        if inserts:
            db.execute(text("""
                INSERT INTO attendance (enrollment_id, learner_id, batch_id, attendance_date,
                    attendance_status, leave_id, other_half_status, marked_by)
                VALUES (:enrollment_id, :learner_id, :batch_id, :day, :status, :leave_id, :other, :actor)
            """), inserts)
    return {"batch_id": batch, "attendance_date": day, "created": len(inserts),
            "half_days_completed": filled, "unchanged": len(roster) - len(inserts) - filled}


@router.patch("/{attendance_id}")
def correct(attendance_id: int, body: Correction, user: Staff, db: DB):
    """Correct a mark. The trainer window defaults to the same calendar day in India."""
    with write(db):
        target = db.execute(text("""
            SELECT batch_id, attendance_date FROM attendance WHERE attendance_id=:id
        """), {"id": attendance_id}).mappings().first()
        if not target:
            raise HTTPException(404, "Attendance not found.")
        day, batch = as_date(target["attendance_date"]), target["batch_id"]
        check_day(db, user, batch, day, editing=True)
        if user.user_role == "TRAINER":
            days = db.scalar(text("""
                SELECT setting_value FROM system_settings WHERE setting_key='trainer_correction_days'
            """))
            if (today() - day).days > (int(days) if str(days).isdigit() else 0):
                raise HTTPException(403, "Trainer correction period ended. Contact an admin.")
        rows = day_rows(db, batch, day, editing=True)
        row = next((r for r in rows if r["attendance_id"] == attendance_id), None)
        if not row or not row["is_active"]:
            raise HTTPException(409, "The learner is inactive or no longer eligible for this date.")
        values = resolve_mark(row, body.status)
        if row["leave_id"] != values[1] or row["attendance_status"] == "PENDING":
            raise HTTPException(409, "Resolve the leave decision before correcting attendance.")
        changed = values != (row["attendance_status"], row["leave_id"], row["other_half_status"])
        if changed:
            save_update(db, attendance_id, values, user.user_id)
    return {"attendance_id": attendance_id, "attendance_status": values[0],
            "other_half_status": values[2], "changed": changed}


@router.get("/{attendance_id}/audit")
def audit_history(attendance_id: int, user: Admin, db: DB):
    return db.execute(text("""
        SELECT a.audit_id, a.old_status, a.new_status, a.old_other_half, a.new_other_half,
               a.changed_at, a.changed_by, u.full_name AS changed_by_name
        FROM attendance_audit_logs a JOIN users u ON u.user_id=a.changed_by
        WHERE a.attendance_id=:id ORDER BY a.audit_id
    """), {"id": attendance_id}).mappings().all()


@router.get("/me")
def my_history(user: Learner, db: DB, year: int | None = Query(None, ge=1000, le=9998),
               month: int | None = Query(None, ge=1, le=12)):
    """Personal attendance across transfers. Supply both year and month for a monthly view."""
    if (year is None) != (month is None):
        raise HTTPException(422, "Supply year and month together.")
    return personal_history(db, user.user_id, year, month)


def personal_history(db, learner_id, year=None, month=None):
    """Use the same attendance and pending-leave rules for history and dashboard."""
    params = {"uid": learner_id, "today": today()}
    period = ""
    if year is not None:
        params["start"] = date(year, month, 1)
        params["stop"] = date(year + int(month == 12), month % 12 + 1, 1)
        period = "AND a.attendance_date >= :start AND a.attendance_date < :stop"
    rows = db.execute(text("""
        SELECT a.attendance_id, a.batch_id, b.batch_name, a.attendance_date,
               a.attendance_status, a.other_half_status, v.duration
        FROM attendance a JOIN batches b ON b.batch_id=a.batch_id
        LEFT JOIN leave_applications v ON v.leave_id=a.leave_id
        LEFT JOIN holidays h ON h.holiday_date=a.attendance_date
        WHERE a.learner_id=:uid AND a.attendance_date <= :today AND h.holiday_date IS NULL
    """ + period + " ORDER BY a.attendance_date DESC"), params).mappings().all()
    records = with_pending(db, learner_id, rows, params.get("start"), params.get("stop"))
    return {"summary": summary(records), "records": records}
