"""Administrator-only course, batch and account management."""

from contextlib import contextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import Connection, text
from sqlalchemy.exc import IntegrityError

from .admin_models import AccountStatus, CorrectionPolicy, Batch, Course, Learner, NewLearner, NewTrainer, Trainer
from .attendance_rules import today
from .auth import User, current_user, hasher, require_roles
from .database import get_connection

DB = Annotated[Connection, Depends(get_connection)]
router = APIRouter(prefix="/admin", tags=["Admin"], dependencies=[Depends(require_roles("ADMIN"))])


@contextmanager
def write(db):
    # Authentication has already started a transaction on this request's connection.
    try:
        yield
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "A duplicate code, email or conflicting record exists.") from None
    except Exception:
        db.rollback()
        raise


def lock_row(db, query, params, label):
    suffix = " FOR UPDATE" if db.dialect.name == "mysql" else ""
    row = db.execute(text(query + suffix), params).mappings().first()
    if not row:
        raise HTTPException(404, f"{label} not found.")
    return row


@router.get("/courses")
def list_courses(db: DB):
    return db.execute(text("SELECT course_id, course_code, course_name FROM courses ORDER BY course_name")).mappings().all()


@router.post("/courses", status_code=201)
def create_course(body: Course, db: DB):
    with write(db):
        result = db.execute(text("""
            INSERT INTO courses (course_code, course_name) VALUES (:course_code, :course_name)
        """), body.model_dump())
        return {"course_id": result.lastrowid, **body.model_dump()}


@router.put("/courses/{course_id}")
def update_course(course_id: int, body: Course, db: DB):
    values = {"course_id": course_id, **body.model_dump()}
    with write(db):
        lock_row(db, "SELECT course_id FROM courses WHERE course_id=:id", {"id": course_id}, "Course")
        db.execute(text("""
            UPDATE courses SET course_code=:course_code, course_name=:course_name WHERE course_id=:course_id
        """), values)
    return values


@router.get("/batches")
def list_batches(db: DB):
    return db.execute(text("""
        SELECT b.batch_id, b.course_id, c.course_name, b.batch_name, b.start_date,
               b.end_date, b.batch_status
        FROM batches b JOIN courses c ON c.course_id=b.course_id
        ORDER BY b.start_date DESC, b.batch_id
    """)).mappings().all()


def check_course(db, body):
    lock_row(db, "SELECT course_id FROM courses WHERE course_id=:id", {"id": body.course_id}, "Course")


@router.post("/batches", status_code=201)
def create_batch(body: Batch, db: DB):
    with write(db):
        check_course(db, body)
        result = db.execute(text("""
            INSERT INTO batches (course_id, batch_name, start_date, end_date, batch_status)
            VALUES (:course_id, :batch_name, :start_date, :end_date, :batch_status)
        """), body.model_dump())
        return {"batch_id": result.lastrowid, **body.model_dump()}


@router.put("/batches/{batch_id}")
def update_batch(batch_id: int, body: Batch, db: DB):
    values = {"batch_id": batch_id, **body.model_dump()}
    with write(db):
        check_course(db, body)
        batch = lock_row(db, "SELECT course_id FROM batches WHERE batch_id=:id", {"id": batch_id}, "Batch")
        for table in ("learner_batches", "trainer_batches"):
            if db.scalar(text(f"""
                SELECT 1 FROM {table} WHERE batch_id=:batch_id AND
                (start_date < :start_date OR start_date > :end_date OR end_date > :end_date
                 OR :course_id <> :old_course) LIMIT 1
            """), {**values, "old_course": batch["course_id"]}):
                raise HTTPException(409, "The new course or dates conflict with existing assignments.")
        if db.scalar(text("""
            SELECT 1 FROM attendance WHERE batch_id=:batch_id
            AND attendance_date NOT BETWEEN :start_date AND :end_date LIMIT 1
        """), values) or db.scalar(text("""
            SELECT 1 FROM leave_applications a JOIN learner_batches l ON l.enrollment_id=a.enrollment_id
            WHERE l.batch_id=:batch_id AND (a.from_date < :start_date OR a.to_date > :end_date) LIMIT 1
        """), values):
            raise HTTPException(409, "The new dates would exclude attendance or leave history.")
        db.execute(text("""
            UPDATE batches SET course_id=:course_id, batch_name=:batch_name, start_date=:start_date,
                end_date=:end_date, batch_status=:batch_status WHERE batch_id=:batch_id
        """), values)
    return values


@router.get("/trainers")
def list_trainers(db: DB):
    return db.execute(text("""
        SELECT t.trainer_id, t.trainer_code, u.full_name, u.email, u.mobile, u.is_active
        FROM trainers t JOIN users u ON u.user_id=t.trainer_id ORDER BY u.full_name, t.trainer_id
    """)).mappings().all()


@router.get("/learners")
def list_learners(db: DB):
    return db.execute(text("""
        SELECT l.learner_id, l.learner_code, l.joining_date, u.full_name, u.email, u.mobile,
               u.is_active, b.batch_id, b.batch_name, c.course_name
        FROM learners l JOIN users u ON u.user_id=l.learner_id
        LEFT JOIN learner_batches lb ON lb.learner_id=l.learner_id
            AND lb.start_date <= :today AND (lb.end_date IS NULL OR lb.end_date >= :today)
        LEFT JOIN batches b ON b.batch_id=lb.batch_id AND :today BETWEEN b.start_date AND b.end_date
        LEFT JOIN courses c ON c.course_id=b.course_id
        ORDER BY u.full_name, l.learner_id
    """), {"today": today()}).mappings().all()


def save_profile(db, profile, user_id=None):
    role = "LEARNER" if isinstance(profile, Learner) else "TRAINER"
    values = profile.model_dump(exclude={"password"})
    with write(db):
        if user_id is None:
            result = db.execute(text("""
                INSERT INTO users(full_name, email, mobile, user_role, password_hash)
                VALUES (:full_name, :email, :mobile, :role, :hashed)
            """), {**values, "role": role, "hashed": hasher.hash(profile.password.get_secret_value())})
            user_id = result.lastrowid
            if role == "LEARNER":
                db.execute(text("""
                    INSERT INTO learners (learner_id, learner_code, joining_date) VALUES (:id, :learner_code, :joining_date)
                """), {"id": user_id, **values})
            else:
                db.execute(text("INSERT INTO trainers (trainer_id, trainer_code) VALUES (:id, :trainer_code)"),
                           {"id": user_id, **values})
        else:
            params = {"id": user_id, "role": role, **values}
            lock_row(db, "SELECT user_id FROM users WHERE user_id=:id AND user_role=:role", params, role.title())
            if role == "LEARNER":
                if db.scalar(text("""
                    SELECT 1 FROM learner_batches WHERE learner_id=:id AND start_date < :joining_date LIMIT 1
                """), params):
                    raise HTTPException(409, "Joining date cannot follow an existing enrollment.")
                db.execute(text("""
                    UPDATE learners SET learner_code=:learner_code, joining_date=:joining_date WHERE learner_id=:id
                """), params)
            else:
                db.execute(text("UPDATE trainers SET trainer_code=:trainer_code WHERE trainer_id=:id"), params)
            db.execute(text("""
                UPDATE users SET full_name=:full_name, email=:email, mobile=:mobile WHERE user_id=:id
            """), params)
    return {role.lower() + "_id": user_id, **values}


@router.post("/trainers", status_code=201)
def create_trainer(body: NewTrainer, db: DB):
    return save_profile(db, body)


@router.put("/trainers/{trainer_id}")
def update_trainer(trainer_id: int, body: Trainer, db: DB):
    return save_profile(db, body, trainer_id)


@router.post("/learners", status_code=201)
def create_learner(body: NewLearner, db: DB):
    return save_profile(db, body)


@router.put("/learners/{learner_id}")
def update_learner(learner_id: int, body: Learner, db: DB):
    return save_profile(db, body, learner_id)


@router.patch("/users/{user_id}/status")
def change_account_status(user_id: int, body: AccountStatus, db: DB):
    """Activate or deactivate a trainer or learner without deleting history."""
    with write(db):
        lock_row(db, """SELECT user_id FROM users WHERE user_id=:id
                 AND user_role IN ('TRAINER','LEARNER')""", {"id": user_id}, "Trainer or learner")
        db.execute(text("UPDATE users SET is_active=:active WHERE user_id=:id"),
                   {"id": user_id, "active": body.is_active})
    return {"user_id": user_id, "is_active": body.is_active}


def correction_days(db):
    value = db.scalar(text("""
        SELECT setting_value FROM system_settings WHERE setting_key='trainer_correction_days'
    """))
    return int(value) if str(value).isdigit() else 0


@router.get("/correction-policy")
def get_correction_policy(db: DB) -> CorrectionPolicy:
    """Zero means trainers may correct attendance only on the same day in India."""
    return CorrectionPolicy(trainer_correction_days=correction_days(db))


@router.put("/correction-policy")
def set_correction_policy(body: CorrectionPolicy, db: DB,
                          user: User = Depends(current_user)) -> CorrectionPolicy:
    """Set how many previous calendar days a trainer may correct in an assigned batch."""
    params = {"days": str(body.trainer_correction_days), "actor": user.user_id}
    with write(db):
        suffix = " FOR UPDATE" if db.dialect.name == "mysql" else ""
        exists = db.scalar(text("""
            SELECT 1 FROM system_settings WHERE setting_key='trainer_correction_days'
        """ + suffix))
        if exists:
            db.execute(text("""
                UPDATE system_settings SET setting_value=:days, updated_by=:actor
                WHERE setting_key='trainer_correction_days'
            """), params)
        else:
            db.execute(text("""
                INSERT INTO system_settings (setting_key, setting_value, updated_by)
                VALUES ('trainer_correction_days', :days, :actor)
            """), params)
    return body
