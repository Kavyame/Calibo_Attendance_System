"""Read-only dashboard data, scoped to the authenticated account."""

from collections import Counter, defaultdict
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import text

from .admin import DB
from .assignments import as_date
from .attendance import personal_history
from .attendance_rules import summary, today
from .auth import User, require_roles
from .leaves import scope
from .report_data import read_roster

Admin = Annotated[User, Depends(require_roles("ADMIN"))]
Trainer = Annotated[User, Depends(require_roles("TRAINER"))]
Learner = Annotated[User, Depends(require_roles("LEARNER"))]


def private_dashboard(response: Response):
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(prefix="/dashboard", tags=["Dashboards"],
                   dependencies=[Depends(private_dashboard)])


def shared_counts(db, user, day):
    # Use the leave inbox's visibility rules. Count each request once, even
    # when it covers several days or starts after today.
    params = {"uid": user.user_id, "today": day}
    pending = db.scalar(text("""
        SELECT COUNT(*) FROM leave_applications a
        JOIN learner_batches l ON l.enrollment_id=a.enrollment_id
        WHERE a.leave_status='PENDING' AND """ + scope(user)), params)
    unread = db.scalar(text("""
        SELECT COUNT(*) FROM notifications WHERE recipient_id=:uid AND read_at IS NULL
    """), params)
    return {"as_of": day, "pending_leave_applications": pending, "unread_notifications": unread}


def daily_snapshot(roster, day):
    # Headcounts can overlap. A half-day of leave plus half a day present
    # represents one learner in each category and 0.5 day of each credit.
    heads = defaultdict(set)
    for row in roster.history():
        learner = row["learner_id"]
        heads[row["attendance_status"]].add(learner)
        if row["other_half_status"]:
            heads[row["other_half_status"]].add(learner)
        elif row["attendance_status"] == "ON_LEAVE" and row["duration"] == "HALF_DAY":
            heads["UNMARKED"].add(learner)
    return {
        "holiday_name": roster.holidays.get(day),
        "headcounts": {s.lower(): len(heads[s]) for s in
                       ("PRESENT", "LATE", "ABSENT", "ON_LEAVE", "PENDING", "UNMARKED")},
        "summary": roster.totals(roster.people),
    }


def rate_groups(db, user, day):
    """Group stored marks by type. Omit holidays and marks hidden by pending leave."""
    restrictions = ""
    if user.user_role == "TRAINER":
        # A current assignment alone does not authorize older attendance.
        restrictions = """
            AND EXISTS (SELECT 1 FROM trainer_batches t
                WHERE t.trainer_id=:uid AND t.batch_id=a.batch_id
                  AND t.start_date<=:today AND (t.end_date IS NULL OR t.end_date>=:today))
            AND EXISTS (SELECT 1 FROM trainer_batches hist_t
                WHERE hist_t.trainer_id=:uid AND hist_t.batch_id=a.batch_id
                  AND hist_t.start_date<=a.attendance_date
                  AND (hist_t.end_date IS NULL OR hist_t.end_date>=a.attendance_date))
        """
    return db.execute(text("""
        SELECT a.batch_id, a.attendance_status, a.other_half_status, v.duration,
               COUNT(*) AS occurrences
        FROM attendance a
        LEFT JOIN leave_applications v ON v.leave_id=a.leave_id
        LEFT JOIN holidays h ON h.holiday_date=a.attendance_date
        WHERE a.attendance_date<=:today AND h.holiday_date IS NULL
          AND NOT EXISTS (SELECT 1 FROM leave_applications p
              WHERE p.enrollment_id=a.enrollment_id AND p.leave_status='PENDING'
                AND a.attendance_date BETWEEN p.from_date AND p.to_date)
    """ + restrictions + """
        GROUP BY a.batch_id, a.attendance_status, a.other_half_status, v.duration
    """), {"today": day, "uid": user.user_id}).mappings().all()


@router.get("/admin")
def admin_dashboard(db: DB, user: Admin):
    """Academy profile counts, today's attendance and the all-time weighted attendance rate."""
    day = today()
    roster = read_roster(db, user, day, day)
    counts = db.execute(text("""
        SELECT (SELECT COUNT(*) FROM learners) AS total_learners,
               (SELECT COUNT(*) FROM trainers) AS total_trainers,
               (SELECT COUNT(*) FROM batches WHERE batch_status='ACTIVE'
                AND :today BETWEEN start_date AND end_date) AS active_batches
    """), {"today": day}).mappings().one()
    totals = summary(rate_groups(db, user, day), grouped=True)
    return {**shared_counts(db, user, day), **counts,
            "today": daily_snapshot(roster, day),
            "overall_attendance_percentage": totals["attendance_percentage"]}


@router.get("/trainer")
def trainer_dashboard(db: DB, user: Trainer):
    """Current assignments, today's attendance and batch rates for authorized dates."""
    day = today()
    roster = read_roster(db, user, day, day)
    groups = defaultdict(list)
    for row in rate_groups(db, user, day):
        groups[row["batch_id"]].append(row)
    sizes = Counter(bid for bid, _ in roster.people)
    batches = []
    for bid, batch in roster.batches.items():
        totals = summary(groups[bid], grouped=True)
        batches.append({**batch.label(), "total_learners": sizes[bid],
                        "attendance_percentage": totals["attendance_percentage"]})
    return {**shared_counts(db, user, day), "total_assigned_batches": len(batches),
            "total_learners": len({uid for _, uid in roster.people}),
            "today": daily_snapshot(roster, day), "batches": batches}


def learner_enrollments(db, learner_id, day):
    """Count enrollment days through today, excluding holidays and transfer gaps."""
    rows = db.execute(text("""
        SELECT b.batch_id, b.batch_name, c.course_name, b.start_date AS batch_start,
               b.end_date AS batch_end, l.start_date, l.end_date
        FROM learner_batches l JOIN batches b ON b.batch_id=l.batch_id
        JOIN courses c ON c.course_id=b.course_id
        WHERE l.learner_id=:uid AND l.start_date<=:day AND b.start_date<=:day
        ORDER BY l.start_date
    """), {"uid": learner_id, "day": day}).mappings().all()
    if not rows:
        return None, 0
    holidays = [as_date(d) for d in db.scalars(text("""
        SELECT holiday_date FROM holidays WHERE holiday_date BETWEEN :first AND :day
    """), {"first": rows[0]["start_date"], "day": day})]
    current = None
    working = 0
    for row in rows:
        start = max(as_date(row["batch_start"]), as_date(row["start_date"]))
        end = min(day, as_date(row["batch_end"]), as_date(row["end_date"]) if row["end_date"] else day)
        if end < start:
            continue
        working += (end - start).days + 1 - sum(start <= d <= end for d in holidays)
        if end == day:
            current = {key: row[key] for key in ("batch_id", "batch_name", "course_name")}
    return current, working


@router.get("/learner")
def learner_dashboard(db: DB, user: Learner):
    """Personal profile, all enrollments to date and five most recent attendance records."""
    day = today()
    code = db.scalar(text("SELECT learner_code FROM learners WHERE learner_id=:uid"), {"uid": user.user_id})
    if code is None:
        raise HTTPException(404, "Learner profile unavailable.")
    current, working = learner_enrollments(db, user.user_id, day)
    history = personal_history(db, user.user_id)
    return {**shared_counts(db, user, day), "learner_id": user.user_id, "learner_code": code,
            "full_name": user.full_name, "current_batch": current,
            "summary": {"working_days": working, **history["summary"]},
            "recent_attendance": history["records"][:5]}
