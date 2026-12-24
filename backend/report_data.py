"""Read a month or a single day using dated enrollments and assignment windows."""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import bindparam, text

from .assignments import as_date
from .attendance_rules import summary, today


def days(start, end):
    for i in range((end - start).days + 1):
        yield start + timedelta(days=i)


def visible_batches(db, user, first, last, batch_id):
    # Match daily roster access: trainer must be assigned now AND on the reported date.
    params = {"first": first, "last": last, "today": today(), "uid": user.user_id}
    assignment = ""
    columns = ""
    if user.user_role == "TRAINER":
        columns = ", t.start_date AS assigned_from, t.end_date AS assigned_until"
        assignment = """
            JOIN trainer_batches t ON t.batch_id=b.batch_id AND t.trainer_id=:uid
                AND t.start_date<=:last AND (t.end_date IS NULL OR t.end_date>=:first)
                AND EXISTS (SELECT 1 FROM trainer_batches active_t
                    WHERE active_t.batch_id=b.batch_id AND active_t.trainer_id=:uid
                    AND active_t.start_date<=:today
                    AND (active_t.end_date IS NULL OR active_t.end_date>=:today))
        """
    elif user.user_role == "LEARNER":
        assignment = """
            JOIN learner_batches own ON own.batch_id=b.batch_id AND own.learner_id=:uid
                AND own.start_date<=:last AND (own.end_date IS NULL OR own.end_date>=:first)
        """
    query = "SELECT b.batch_id, b.batch_name, b.start_date, b.end_date" + columns + """
        FROM batches b
    """ + assignment + " WHERE b.start_date<=:last AND b.end_date>=:first"
    if batch_id is not None:
        params["batch"] = batch_id
        query += " AND b.batch_id=:batch"
    batches = {}
    for row in db.execute(text(query + " ORDER BY b.batch_id"), params).mappings():
        start = max(first, as_date(row["start_date"]))
        end = min(last, as_date(row["end_date"]))
        if user.user_role == "TRAINER":
            start = max(start, as_date(row["assigned_from"]))
            if row["assigned_until"]:
                end = min(end, as_date(row["assigned_until"]))
        if start <= end:
            batch = batches.setdefault(row["batch_id"], Batch(row["batch_id"], row["batch_name"]))
            batch.dates.update(days(start, end))
    # Upcoming leave can be visible within a current assignment, but attendance
    # and working-day counts must stop at today's date.
    cutoff = today()
    for batch in batches.values():
        batch.upcoming = {day for day in batch.dates if day > cutoff}
        batch.dates -= batch.upcoming
    batches = {bid: batch for bid, batch in batches.items() if batch.dates}
    if batch_id is not None and not batches:
        if user.user_role != "ADMIN":
            raise HTTPException(403, "This batch is unavailable to you for this period.")
        raise HTTPException(404, "Batch not found for this period.")
    return batches


@dataclass
class Batch:
    batch_id: int
    batch_name: str
    dates: set = field(default_factory=set)
    upcoming: set = field(default_factory=set)

    def label(self):
        return {"batch_id": self.batch_id, "batch_name": self.batch_name}


@dataclass
class Roster:
    batches: dict
    holidays: dict
    people: dict = field(default_factory=dict)
    eligible: dict = field(default_factory=lambda: defaultdict(set))
    marks: dict = field(default_factory=lambda: defaultdict(dict))
    leaves: list = field(default_factory=list)

    def totals(self, keys):
        records = [mark for key in keys for mark in self.marks[key].values()]
        result = summary(records)
        working = sum(len(self.eligible[k] - self.holidays.keys()) for k in keys)
        result["working_days"] = working
        result["unmarked_days"] = (working - result["countable_days"]
                                   - result["approved_leave_days"] - result["pending_days"])
        return result

    def learner_rows(self):
        return [{**person, **self.totals([key])} for key, person in self.people.items()]

    def history(self):
        rows = []
        for key, person in self.people.items():
            for day in sorted(self.eligible[key]):
                record = self.marks[key].get(day)
                if not record:
                    record = {"attendance_status": "HOLIDAY" if day in self.holidays else "UNMARKED",
                              "duration": None, "other_half_status": None}
                rows.append({**person, "attendance_date": day, **record,
                             "holiday_name": self.holidays.get(day)})
        return rows

    def batch_rows(self):
        groups = defaultdict(list)
        for key in self.people:
            groups[key[0]].append(key)
        rows = []
        for bid, batch in self.batches.items():
            keys = groups[bid]
            rates = [self.totals([key])["attendance_percentage"] for key in keys]
            rates = [rate for rate in rates if rate is not None]
            rows.append({**batch.label(), "total_learners": len(keys),
                         "calendar_working_days": len(batch.dates - self.holidays.keys()),
                         **self.totals(keys),
                         "average_attendance_percentage": round(sum(rates) / len(rates), 2) if rates else None})
        return rows


def scoped_rows(db, query, ids, params):
    statement = text(query).bindparams(bindparam("ids", expanding=True))
    return db.execute(statement, {**params, "ids": list(ids)}).mappings()


def read_roster(db, user, first, last, batch_id=None, learner_id=None):
    """Bound the query count independently of the number of learners."""
    if user.user_role == "LEARNER" and learner_id != user.user_id:
        raise HTTPException(403, "Learners may only view their own report.")
    if first > today():
        raise HTTPException(422, "Choose a report period that has already started.")
    # Future applications may appear in personal leave history, never in attendance.
    end = min(last, today())
    batches = visible_batches(db, user, first, last, batch_id)
    params = {"first": first, "end": end, "last": last}
    holidays = {as_date(day): name for day, name in db.execute(text("""
        SELECT holiday_date, holiday_name FROM holidays WHERE holiday_date BETWEEN :first AND :end
    """), params)}
    roster = Roster(batches, holidays)
    query = """
        SELECT lb.enrollment_id, lb.batch_id, lb.start_date, lb.end_date,
               l.learner_id, l.learner_code, u.full_name
        FROM learner_batches lb JOIN learners l ON l.learner_id=lb.learner_id
        JOIN users u ON u.user_id=l.learner_id
        WHERE lb.batch_id IN :ids AND lb.start_date<=:end
          AND (lb.end_date IS NULL OR lb.end_date>=:first)
    """
    if learner_id is not None:
        query += " AND lb.learner_id=:learner"
        params["learner"] = learner_id
    enrollments = {}
    for row in scoped_rows(db, query + " ORDER BY lb.batch_id,l.learner_id", batches, params):
        batch = batches[row["batch_id"]]
        start = as_date(row["start_date"])
        stop = as_date(row["end_date"]) if row["end_date"] else end
        eligible = {d for d in batch.dates if start <= d <= stop}
        if not eligible:
            continue
        key = (batch.batch_id, row["learner_id"])
        enrollments[row["enrollment_id"]] = (key, eligible)
        roster.people[key] = {**batch.label(), "learner_id": key[1],
                              "learner_code": row["learner_code"], "full_name": row["full_name"]}
        roster.eligible[key].update(eligible)
    if learner_id is not None and not enrollments:
        raise HTTPException(404, "No accessible enrollment for this learner and period.")
    if not enrollments:
        return roster

    for row in scoped_rows(db, """
        SELECT a.enrollment_id, a.attendance_date, a.attendance_status, a.other_half_status, v.duration
        FROM attendance a LEFT JOIN leave_applications v ON v.leave_id=a.leave_id
        WHERE a.enrollment_id IN :ids AND a.attendance_date BETWEEN :first AND :end
    """, enrollments, params):
        key, eligible = enrollments[row["enrollment_id"]]
        day = as_date(row["attendance_date"])
        if day in eligible and day not in holidays:
            roster.marks[key][day] = {k: row[k] for k in ("attendance_status", "other_half_status", "duration")}

    query = """
        SELECT enrollment_id, leave_id, from_date, to_date, duration, leave_status, submitted_at
        FROM leave_applications WHERE enrollment_id IN :ids AND from_date<=:last AND to_date>=:first
    """
    if learner_id is None:
        query += " AND leave_status='PENDING'"
    for row in scoped_rows(db, query + " ORDER BY leave_id DESC", enrollments, params):
        key, eligible = enrollments[row["enrollment_id"]]
        start, stop = as_date(row["from_date"]), as_date(row["to_date"])
        covered = {d for d in eligible if start <= d <= stop}
        upcoming = batches[key[0]].upcoming
        if learner_id is not None and (covered or any(start <= day <= stop for day in upcoming)):
            roster.leaves.append({**roster.people[key], **{k: v for k, v in row.items() if k != "enrollment_id"}})
        if row["leave_status"] == "PENDING":
            for day in covered - holidays.keys():
                roster.marks[key][day] = {"attendance_status": "PENDING", "duration": row["duration"],
                                          "other_half_status": None}
    return roster
