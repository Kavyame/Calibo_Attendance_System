"""Read-only batch access for administrators, trainers and learners."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import Connection, text

from .attendance_rules import today
from .auth import User, current_user, require_roles
from .database import get_connection

router = APIRouter(prefix="/batches", tags=["Batches"])

# Alias b always refers to batches. Both assignment dates are inclusive.
SCOPES = {
    "ADMIN": "1 = 1",
    "TRAINER": """EXISTS (
        SELECT 1 FROM trainer_batches t
        WHERE t.batch_id = b.batch_id AND t.trainer_id = :uid
          AND t.start_date <= :today
          AND (t.end_date IS NULL OR t.end_date >= :today)
    )""",
    "LEARNER": """EXISTS (
        SELECT 1 FROM learner_batches l
        WHERE l.batch_id = b.batch_id AND l.learner_id = :uid
          AND l.start_date <= :today
          AND (l.end_date IS NULL OR l.end_date >= :today)
    )""",
}


@router.get("")
def list_batches(user: User = Depends(current_user), db: Connection = Depends(get_connection)):
    scope = SCOPES.get(user.user_role, "1 = 0")
    return db.execute(text(f"""
        SELECT b.batch_id, b.batch_name, b.start_date, b.end_date, b.batch_status,
               c.course_name
        FROM batches b JOIN courses c ON c.course_id = b.course_id
        WHERE {scope} AND (:admin=1 OR :today BETWEEN b.start_date AND b.end_date)
        ORDER BY b.batch_name, b.batch_id
    """), {"uid": user.user_id, "today": today(), "admin": int(user.user_role == "ADMIN")}).mappings().all()


@router.get("/{batch_id}/learners")
def roster(batch_id: int, user: User = Depends(require_roles("ADMIN", "TRAINER")),
           db: Connection = Depends(get_connection)):
    scope = SCOPES[user.user_role]
    params = {"batch": batch_id, "uid": user.user_id, "today": today()}
    allowed = db.scalar(text(f"""
        SELECT 1 FROM batches b WHERE b.batch_id = :batch AND {scope}
    """), params)
    if not allowed:
        raise HTTPException(404, "Batch unavailable.")
    return db.execute(text("""
        SELECT l.learner_id, l.learner_code, u.full_name, u.email
        FROM learner_batches lb
        JOIN batches b ON b.batch_id=lb.batch_id
        JOIN learners l ON l.learner_id = lb.learner_id
        JOIN users u ON u.user_id = l.learner_id
        WHERE lb.batch_id = :batch AND u.is_active = 1
          AND :today BETWEEN b.start_date AND b.end_date
          AND lb.start_date <= :today
          AND (lb.end_date IS NULL OR lb.end_date >= :today)
        ORDER BY u.full_name, l.learner_id
    """), params).mappings().all()
