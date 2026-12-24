"""Learner leave applications, staff review and academy-wide approval policy."""

from datetime import date
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4
import re

from fastapi import APIRouter, Depends, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import text

from .admin import DB, lock_row, write
from .assignments import as_date, lock_batch
from .attendance_rules import today
from .auth import User, current_user, require_roles
from .leave_attendance import apply_approval, working_dates

router = APIRouter(tags=["Leave management"])
Learner = Annotated[User, Depends(require_roles("LEARNER"))]
Staff = Annotated[User, Depends(require_roles("TRAINER", "ADMIN"))]
Admin = Annotated[User, Depends(require_roles("ADMIN"))]
SignedIn = Annotated[User, Depends(current_user)]
Status = Literal["PENDING", "APPROVED", "REJECTED", "CANCELLED"]
UPLOADS = Path(__file__).resolve().parent / "private_uploads"
LIMIT = 5 * 1024 * 1024


class LeavePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    trainer_can_approve: StrictBool = False
    allow_past_dates: StrictBool = False


class Application(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    from_date: date
    to_date: date
    duration: Literal["FULL_DAY", "HALF_DAY"]
    reason: str = Field(min_length=1, max_length=2000)


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    decision: Literal["APPROVED", "REJECTED"]
    remarks: str | None = Field(None, max_length=2000)


def locking(db):
    return " FOR UPDATE" if db.dialect.name == "mysql" else ""


def policy(db, *, lock=False):
    value = db.scalar(text("SELECT setting_value FROM system_settings WHERE setting_key='leave_policy'"
                           + (locking(db) if lock else "")))
    return LeavePolicy.model_validate_json(value) if value else LeavePolicy()


@router.get("/admin/leave-policy")
def read_policy(db: DB, admin: Admin):
    return policy(db)


@router.put("/admin/leave-policy")
def set_policy(body: LeavePolicy, db: DB, admin: Admin):
    with write(db):
        existing = db.scalar(text("SELECT 1 FROM system_settings WHERE setting_key='leave_policy'" + locking(db)))
        query = ("""UPDATE system_settings SET setting_value=:value, updated_by=:actor
                    WHERE setting_key='leave_policy'""" if existing else
                 """INSERT INTO system_settings (setting_key, setting_value, updated_by)
                    VALUES ('leave_policy', :value, :actor)""")
        db.execute(text(query), {"value": body.model_dump_json(), "actor": admin.user_id})
    return body


def check_overlap(db, learner_id, start, end, exclude=0):
    conflict = db.scalar(text("""
        SELECT a.leave_id FROM leave_applications a
        JOIN learner_batches l ON l.enrollment_id=a.enrollment_id
        WHERE l.learner_id=:uid AND a.leave_id<>:exclude
        AND a.leave_status IN ('PENDING','APPROVED')
        AND a.from_date<=:end AND a.to_date>=:start LIMIT 1
    """ + locking(db)), {"uid": learner_id, "start": start, "end": end, "exclude": exclude})
    if conflict:
        raise HTTPException(409, "A pending or approved request already covers these dates.")


@router.post("/leaves", status_code=201)
def apply(body: Application, db: DB, user: Learner):
    """The signed-in learner and dates determine the enrollment automatically."""
    start, end = body.from_date, body.to_date
    if end < start or (body.duration == "HALF_DAY" and start != end):
        raise HTTPException(422, "Use an ordered date range and a single date for half-day leave.")
    with write(db):
        if start < today() and not policy(db).allow_past_dates:
            raise HTTPException(422, "The academy currently disallows backdated applications.")
        params = {"uid": user.user_id, "start": start, "end": end}
        eligible = """
            SELECT enrollment_id, batch_id FROM learner_batches
            WHERE learner_id=:uid AND start_date<=:start AND (end_date IS NULL OR end_date>=:end)
        """
        enrollment = db.execute(text(eligible), params).mappings().first()
        if not enrollment:
            raise HTTPException(422, "The dates must belong to a single enrollment.")
        batch = lock_batch(db, enrollment["batch_id"])
        if (batch["batch_status"] != "ACTIVE" or start < as_date(batch["start_date"])
                or end > as_date(batch["end_date"])):
            raise HTTPException(422, "Select dates within an active batch.")
        lock_row(db, eligible + " AND enrollment_id=:id",
                 {**params, "id": enrollment["enrollment_id"]}, "Enrollment")
        check_overlap(db, user.user_id, start, end)
        if next(working_dates(db, start, end, editing=True), None) is None:
            raise HTTPException(422, "The leave must include a working day.")
        result = db.execute(text("""
            INSERT INTO leave_applications (enrollment_id, from_date, to_date, duration, reason, leave_status)
            VALUES (:enrollment_id, :from_date, :to_date, :duration, :reason, 'PENDING')
        """), {**body.model_dump(), "enrollment_id": enrollment["enrollment_id"]})
        return {"leave_id": result.lastrowid, "batch_id": enrollment["batch_id"],
                "leave_status": "PENDING", **body.model_dump()}


# Every read, download and decision uses the same role and batch restrictions.
def scope(user):
    if user.user_role == "ADMIN":
        return "1=1"
    if user.user_role == "LEARNER":
        return "l.learner_id=:uid"
    if user.user_role == "TRAINER":
        return """EXISTS (SELECT 1 FROM trainer_batches t
            WHERE t.trainer_id=:uid AND t.batch_id=l.batch_id
            AND t.start_date<=:today AND (t.end_date IS NULL OR t.end_date>=:today))"""
    return "1=0"


def scoped_request(db, user, leave_id, *, editing=False):
    params = {"id": leave_id, "uid": user.user_id, "today": today()}
    query = """
        SELECT a.leave_id, a.enrollment_id, a.leave_status, a.from_date, a.to_date,
               a.duration, a.attachment_key, l.learner_id, l.batch_id
        FROM leave_applications a JOIN learner_batches l ON l.enrollment_id=a.enrollment_id
        WHERE a.leave_id=:id AND """ + scope(user)
    row = db.execute(text(query), params).mappings().first()
    if not row:
        raise HTTPException(404, "Leave application unavailable.")
    if editing:
        lock_batch(db, row["batch_id"])
        row = lock_row(db, query, params, "Leave application")
        if row["leave_status"] != "PENDING":
            raise HTTPException(409, "Only pending applications can be changed.")
    return row


def history(db, user, status, batch_id=None, learner_id=None, on_date=None):
    filters = [scope(user)]
    params = {"uid": user.user_id, "today": today()}
    for column, key, value in [("a.leave_status", "status", status), ("l.batch_id", "batch", batch_id),
                               ("l.learner_id", "learner", learner_id)]:
        if value is not None:
            filters.append(f"{column}=:{key}")
            params[key] = value
    if on_date:
        filters.append(":day BETWEEN a.from_date AND a.to_date")
        params["day"] = on_date
    return db.execute(text("""
        SELECT a.leave_id, l.learner_id, u.full_name, l.batch_id, b.batch_name,
               a.from_date, a.to_date, a.duration, a.reason, a.leave_status,
               a.submitted_at, a.cancelled_at, a.attachment_key IS NOT NULL AS has_attachment,
               r.remarks, r.reviewed_at, reviewer.full_name AS reviewed_by
        FROM leave_applications a
        JOIN learner_batches l ON l.enrollment_id=a.enrollment_id
        JOIN users u ON u.user_id=l.learner_id
        JOIN batches b ON b.batch_id=l.batch_id
        LEFT JOIN leave_approvals r ON r.leave_id=a.leave_id
        LEFT JOIN users reviewer ON reviewer.user_id=r.reviewed_by
        WHERE """ + " AND ".join(filters) + " ORDER BY a.leave_id DESC"), params).mappings().all()


@router.get("/leaves/me")
def my_applications(db: DB, user: Learner, status: Status | None = None):
    return history(db, user, status)


@router.get("/leaves")
def staff_applications(db: DB, user: Staff, status: Status | None = None,
                       batch_id: int | None = None, learner_id: int | None = None,
                       on_date: date | None = None):
    return history(db, user, status, batch_id, learner_id, on_date)


@router.patch("/leaves/{leave_id}/cancel")
def cancel(leave_id: int, db: DB, user: Learner):
    with write(db):
        scoped_request(db, user, leave_id, editing=True)
        db.execute(text("""
            UPDATE leave_applications SET leave_status='CANCELLED', cancelled_at=CURRENT_TIMESTAMP
            WHERE leave_id=:id
        """), {"id": leave_id})
    return {"leave_id": leave_id, "leave_status": "CANCELLED"}


@router.patch("/leaves/{leave_id}/decision")
def decide(leave_id: int, body: Review, db: DB, user: Staff):
    with write(db):
        if user.user_role == "TRAINER" and not policy(db, lock=True).trainer_can_approve:
            raise HTTPException(403, "Only an administrator may decide leave under the current policy.")
        row = scoped_request(db, user, leave_id, editing=True)
        if row["learner_id"] == user.user_id:
            raise HTTPException(403, "You cannot review your own application.")
        changed = 0
        if body.decision == "APPROVED":
            check_overlap(db, row["learner_id"], row["from_date"], row["to_date"], leave_id)
            changed = apply_approval(db, row, user.user_id)
        values = {"id": leave_id, "actor": user.user_id, **body.model_dump()}
        db.execute(text("UPDATE leave_applications SET leave_status=:decision WHERE leave_id=:id"), values)
        db.execute(text("""
            INSERT INTO leave_approvals (leave_id, reviewed_by, decision, remarks)
            VALUES (:id, :actor, :decision, :remarks)
        """), values)
        db.execute(text("""
            INSERT INTO notifications (recipient_id, leave_id, message) VALUES (:recipient, :id, :message)
        """), {"recipient": row["learner_id"], "id": leave_id,
               "message": f"Leave request #{leave_id} was {body.decision.lower()}."})
    return {"leave_id": leave_id, "leave_status": body.decision,
            "remarks": body.remarks, "attendance_days_updated": changed}


@router.post("/leaves/{leave_id}/attachment", status_code=201)
def upload(leave_id: int, document: UploadFile, db: DB, user: Learner):
    """Add one optional PDF, JPEG or PNG of up to 5 MiB while the request is pending."""
    data = document.file.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise HTTPException(413, "Maximum file size is 5 MiB.")
    formats = [(b"%PDF-", "pdf"), (b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpg")]
    extension = next((ext for signature, ext in formats if data.startswith(signature)), None)
    if not extension:
        raise HTTPException(422, "Upload a PDF, JPEG or PNG.")
    key = f"{uuid4().hex}.{extension}"
    path = UPLOADS / key
    created = False
    try:
        with write(db):
            row = scoped_request(db, user, leave_id, editing=True)
            if row["attachment_key"]:
                raise HTTPException(409, "A document is already attached.")
            UPLOADS.mkdir(exist_ok=True)
            with path.open("xb") as out:
                created = True
                out.write(data)
            db.execute(text("UPDATE leave_applications SET attachment_key=:key WHERE leave_id=:id"),
                       {"key": key, "id": leave_id})
    except Exception:
        if created:
            path.unlink(missing_ok=True)
        raise
    return {"leave_id": leave_id, "has_attachment": True}


@router.get("/leaves/{leave_id}/attachment", response_class=FileResponse)
def download(leave_id: int, db: DB, user: SignedIn):
    key = scoped_request(db, user, leave_id)["attachment_key"]
    if not key or not re.fullmatch(r"[a-f0-9]{32}\.(pdf|jpg|png)", key) or not (UPLOADS / key).is_file():
        raise HTTPException(404, "No supporting document available.")
    return FileResponse(UPLOADS / key, filename=f"leave-{leave_id}.{key.split('.')[-1]}",
                        media_type="application/octet-stream",
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
