"""Administrator-only batch assignments. Dates are inclusive."""

from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text

from .admin import DB, lock_row, write
from .admin_models import Assignment, TrainerAssignment, Transfer
from .auth import require_roles

router = APIRouter(prefix="/admin", tags=["Assignments"], dependencies=[Depends(require_roles("ADMIN"))])


def as_date(value):
    return value if isinstance(value, date) else date.fromisoformat(value)


def lock_batch(db, batch_id):
    return lock_row(db, """
        SELECT start_date, end_date, batch_status FROM batches WHERE batch_id=:id
    """, {"id": batch_id}, "Batch")


def check_target(batch, start):
    if batch["batch_status"] != "ACTIVE":
        raise HTTPException(409, "Select an active batch.")
    if not as_date(batch["start_date"]) <= start <= as_date(batch["end_date"]):
        raise HTTPException(422, "The assignment date must fall within the batch dates.")


def check_account(db, user_id, role):
    account = lock_row(db, """
        SELECT is_active FROM users WHERE user_id=:uid AND user_role=:role
    """, {"uid": user_id, "role": role}, role.title())
    if not account["is_active"]:
        raise HTTPException(409, "Activate the account before assigning a batch.")


def check_learner(db, learner_id, start):
    check_account(db, learner_id, "LEARNER")
    profile = lock_row(db, "SELECT joining_date FROM learners WHERE learner_id=:id",
                       {"id": learner_id}, "Learner")
    if start < as_date(profile["joining_date"]):
        raise HTTPException(422, "Enrollment cannot start before the learner joins.")


def insert_enrollment(db, learner_id, batch_id, start):
    values = {"learner_id": learner_id, "batch_id": batch_id, "start_date": start}
    # Use a locking read after acquiring the learner lock to see concurrent changes.
    suffix = " FOR UPDATE" if db.dialect.name == "mysql" else ""
    if db.scalar(text("""
        SELECT 1 FROM learner_batches WHERE learner_id=:learner_id
        AND (end_date IS NULL OR end_date >= :start_date) LIMIT 1
    """ + suffix), values):
        raise HTTPException(409, "Enrollment overlaps another batch. Use a transfer for a current learner.")
    result = db.execute(text("""
        INSERT INTO learner_batches (learner_id, batch_id, start_date)
        VALUES (:learner_id, :batch_id, :start_date)
    """), values)
    return {"enrollment_id": result.lastrowid, **values}


@router.post("/learners/{learner_id}/assignments", status_code=201)
def enroll(learner_id: int, body: Assignment, db: DB):
    with write(db):
        check_target(lock_batch(db, body.batch_id), body.start_date)
        check_learner(db, learner_id, body.start_date)
        return insert_enrollment(db, learner_id, body.batch_id, body.start_date)


@router.get("/learners/{learner_id}/assignments")
def enrollment_history(learner_id: int, db: DB):
    return db.execute(text("""
        SELECT l.enrollment_id, l.learner_id, l.batch_id, b.batch_name, l.start_date, l.end_date
        FROM learner_batches l JOIN batches b ON b.batch_id=l.batch_id
        WHERE l.learner_id=:id ORDER BY l.start_date, l.enrollment_id
    """), {"id": learner_id}).mappings().all()


@router.post("/learners/{learner_id}/transfer", status_code=201)
def transfer(learner_id: int, body: Transfer, db: DB):
    """Close the old enrollment and open its replacement as one transaction."""
    if body.from_batch_id == body.to_batch_id:
        raise HTTPException(422, "Select a different destination batch.")
    start = body.effective_date
    with write(db):
        # Lock both batches in a stable order for simultaneous transfers.
        batches = {i: lock_batch(db, i) for i in sorted([body.from_batch_id, body.to_batch_id])}
        check_target(batches[body.to_batch_id], start)
        check_learner(db, learner_id, start)
        current = lock_row(db, """
            SELECT enrollment_id, start_date FROM learner_batches
            WHERE learner_id=:learner AND batch_id=:batch AND end_date IS NULL
        """, {"learner": learner_id, "batch": body.from_batch_id}, "Open enrollment in source batch")
        if start <= as_date(current["start_date"]):
            raise HTTPException(422, "Transfer must follow the original enrollment date.")
        params = {"id": current["enrollment_id"], "start": start}
        if db.scalar(text("""
            SELECT 1 FROM attendance WHERE enrollment_id=:id AND attendance_date >= :start LIMIT 1
        """), params) or db.scalar(text("""
            SELECT 1 FROM leave_applications WHERE enrollment_id=:id
            AND leave_status IN ('PENDING','APPROVED') AND to_date >= :start LIMIT 1
        """), params):
            raise HTTPException(409, "Attendance or leave in the old batch conflicts with this transfer date.")
        end = min(start - timedelta(days=1), as_date(batches[body.from_batch_id]["end_date"]))
        db.execute(text("UPDATE learner_batches SET end_date=:end WHERE enrollment_id=:id"),
                   {"id": current["enrollment_id"], "end": end})
        return insert_enrollment(db, learner_id, body.to_batch_id, start)


@router.post("/trainers/{trainer_id}/assignments", status_code=201)
def assign_trainer(trainer_id: int, body: TrainerAssignment, db: DB):
    with write(db):
        batch = lock_batch(db, body.batch_id)
        check_target(batch, body.start_date)
        check_account(db, trainer_id, "TRAINER")
        end = body.end_date or as_date(batch["end_date"])
        if not body.start_date <= end <= as_date(batch["end_date"]):
            raise HTTPException(422, "End date must be within the assignment and batch dates.")
        values = {"trainer_id": trainer_id, **body.model_dump(), "end_date": end}
        suffix = " FOR UPDATE" if db.dialect.name == "mysql" else ""
        if db.scalar(text("""
            SELECT 1 FROM trainer_batches WHERE trainer_id=:trainer_id AND batch_id=:batch_id
            AND start_date <= :end_date AND (end_date IS NULL OR end_date >= :start_date) LIMIT 1
        """ + suffix), values):
            raise HTTPException(409, "This trainer already has an overlapping assignment in that batch.")
        db.execute(text("""
            INSERT INTO trainer_batches (trainer_id, batch_id, start_date, end_date)
            VALUES (:trainer_id, :batch_id, :start_date, :end_date)
        """), values)
        return values


@router.get("/trainers/{trainer_id}/assignments")
def trainer_history(trainer_id: int, db: DB):
    return db.execute(text("""
        SELECT t.trainer_id, t.batch_id, b.batch_name, t.start_date, t.end_date
        FROM trainer_batches t JOIN batches b ON b.batch_id=t.batch_id
        WHERE t.trainer_id=:id ORDER BY t.start_date, t.batch_id
    """), {"id": trainer_id}).mappings().all()
