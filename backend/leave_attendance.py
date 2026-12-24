"""Keep reported attendance consistent with pending and approved applications."""

from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import text

from .assignments import as_date
from .attendance_rules import today


def working_dates(db, start, end, *, editing=False):
    """All dates except those explicitly recorded as non-working."""
    suffix = " FOR SHARE" if editing and db.dialect.name == "mysql" else ""
    excluded = {as_date(day) for day in db.scalars(text("""
        SELECT holiday_date FROM holidays WHERE holiday_date BETWEEN :start AND :end
    """ + suffix), {"start": start, "end": end})}
    for offset in range((end - start).days + 1):
        day = start + timedelta(days=offset)
        if day not in excluded:
            yield day


def with_pending(db, learner_id, rows, start=None, stop=None):
    """Display pending dates without overwriting any earlier trainer marks."""
    last = today()
    if stop:
        last = min(last, stop - timedelta(days=1))
    records = {(r["batch_id"], as_date(r["attendance_date"])): dict(r) for r in rows}
    requests = db.execute(text("""
        SELECT b.batch_id, b.batch_name, v.from_date, v.to_date, v.duration
        FROM leave_applications v
        JOIN learner_batches l ON l.enrollment_id=v.enrollment_id
        JOIN batches b ON b.batch_id=l.batch_id
        WHERE l.learner_id=:uid AND v.leave_status='PENDING'
          AND v.from_date <= :last AND v.to_date >= :first
    """), {"uid": learner_id, "first": start or as_date("1000-01-01"), "last": last}).mappings().all()
    for item in requests:
        first = as_date(item["from_date"])
        if start:
            first = max(first, start)
        for day in working_dates(db, first, min(last, as_date(item["to_date"]))):
            key = (item["batch_id"], day)
            records[key] = {
                "attendance_id": records.get(key, {}).get("attendance_id"),
                "attendance_date": day, "batch_id": key[0], "batch_name": item["batch_name"],
                "attendance_status": "PENDING", "other_half_status": None, "duration": item["duration"],
            }
    return sorted(records.values(), key=lambda row: as_date(row["attendance_date"]), reverse=True)


def apply_approval(db, request, reviewer_id):
    """Run inside the review transaction, retaining the attended half when known."""
    start, end = as_date(request["from_date"]), as_date(request["to_date"])
    days = list(working_dates(db, start, end, editing=True))
    if not days:
        raise HTTPException(409, "This request no longer contains any working days.")
    suffix = " FOR UPDATE" if db.dialect.name == "mysql" else ""
    existing = db.execute(text("""
        SELECT attendance_id, attendance_date, attendance_status, leave_id
        FROM attendance WHERE enrollment_id=:enrollment_id
          AND attendance_date BETWEEN :from_date AND :to_date
    """ + suffix), dict(request)).mappings().all()
    by_date = {as_date(row["attendance_date"]): row for row in existing}
    inserts, updates = [], []
    for day in days:
        row = by_date.get(day)
        params = dict(leave_id=request["leave_id"], actor=reviewer_id)
        if row:
            # A removed holiday can reveal an already completed half-day.
            if row["leave_id"] == request["leave_id"] and row["attendance_status"] == "ON_LEAVE":
                continue
            if row["leave_id"] not in (None, request["leave_id"]):
                raise HTTPException(409, "Another leave already covers this attendance record.")
            other = None
            if request["duration"] == "HALF_DAY" and row["attendance_status"] in ("PRESENT", "LATE", "ABSENT"):
                other = row["attendance_status"]
            updates.append(dict(params, other=other, id=row["attendance_id"]))
        else:
            inserts.append(dict(params, enrollment=request["enrollment_id"], learner=request["learner_id"],
                                batch=request["batch_id"], day=day))
    if inserts:
        db.execute(text("""
            INSERT INTO attendance (enrollment_id, learner_id, batch_id, attendance_date,
                                    attendance_status, leave_id, marked_by)
            VALUES (:enrollment, :learner, :batch, :day, 'ON_LEAVE', :leave_id, :actor)
        """), inserts)
    if updates:
        db.execute(text("""
            UPDATE attendance SET attendance_status='ON_LEAVE', other_half_status=:other,
                leave_id=:leave_id, marked_by=:actor WHERE attendance_id=:id
        """), updates)
    return len(inserts) + len(updates)
