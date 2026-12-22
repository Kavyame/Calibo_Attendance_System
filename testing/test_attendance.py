"""Attendance workflow and BRD calculations."""

import unittest
from datetime import timedelta

from sqlalchemy import text

from backend.attendance_rules import summary, today
from testing.test_auth import AcademyTestCase


class PercentageTests(unittest.TestCase):
    def test_brd_example(self):
        records = [{"attendance_status": status, "duration": "FULL_DAY"}
                   for status, count in (("PRESENT", 16), ("LATE", 2), ("ABSENT", 2), ("ON_LEAVE", 2))
                   for _ in range(count)]
        result = summary(records)
        self.assertEqual(result["countable_days"], 20)
        self.assertEqual(result["attendance_percentage"], 90)
        self.assertIsNone(summary([])["attendance_percentage"])


class AttendanceTests(AcademyTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.trainer = await self.login("trainer")
        self.learner = await self.login("learner")
        self.admin = await self.login("admin")
        self.day = today()

    async def submit(self, records, day=None, batch=1, headers=None):
        return await self.client.post("/attendance/bulk", headers=headers or self.trainer, json={
            "batch_id": batch, "attendance_date": (day or self.day).isoformat(), "records": records})

    async def history(self, **params):
        result = await self.client.get("/attendance/me", headers=self.learner, params=params)
        self.assertEqual(result.status_code, 200)
        return result.json()

    async def test_submission_correction_and_audit(self):
        marks = [{"learner_id": 3, "status": "PRESENT"}]
        submitted = await self.submit(marks)
        self.assertEqual(submitted.status_code, 200, submitted.text)
        self.assertEqual(submitted.json()["created"], 1)
        self.assertEqual((await self.submit(marks)).json()["unchanged"], 1)
        marks[0]["status"] = "ABSENT"
        self.assertEqual((await self.submit(marks)).status_code, 409)
        roster = await self.client.get("/attendance/batches/1", headers=self.trainer,
                                       params={"attendance_date": self.day.isoformat()})
        row = roster.json()[0]
        self.assertFalse(row["needs_mark"])
        path = f"/attendance/{row['attendance_id']}"
        for _ in range(2):
            result = await self.client.patch(path, headers=self.trainer, json={"status": "ABSENT"})
            self.assertEqual(result.status_code, 200, result.text)
        history = await self.history(year=self.day.year, month=self.day.month)
        self.assertEqual(history["summary"]["attendance_percentage"], 0)
        self.assertEqual(len(history["records"]), 1)
        log = await self.client.get(path + "/audit", headers=self.admin)
        self.assertEqual(len(log.json()), 1)
        self.assertEqual(log.json()[0]["old_status"], "PRESENT")
        self.assertEqual(log.json()[0]["changed_by"], 2)
        self.assertEqual((await self.client.get(path + "/audit", headers=self.learner)).status_code, 403)

    async def test_roster_and_access_validation(self):
        marks = [{"learner_id": 3, "status": "LATE"}]
        self.assertEqual((await self.submit(marks, batch=2)).status_code, 403)
        self.assertEqual((await self.submit(marks, headers=self.learner)).status_code, 403)
        self.assertEqual((await self.submit(marks * 2)).status_code, 422)
        self.assertEqual((await self.submit(marks, self.day + timedelta(days=1))).status_code, 422)
        self.assertEqual((await self.submit([{"learner_id": 3, "status": "ON_LEAVE"}])).status_code, 422)
        with self.engine.begin() as db:
            db.execute(text("""INSERT INTO users(user_id, full_name, email, password_hash, user_role)
                VALUES (4, 'Other', 'other@example.com', 'unused', 'LEARNER')"""))
            db.execute(text("INSERT INTO learners VALUES (4, 'L2', '2020-01-01')"))
            db.execute(text("""INSERT INTO learner_batches (learner_id, batch_id, start_date)
                VALUES (4, 1, '2020-01-01')"""))
        self.assertEqual((await self.submit(marks)).status_code, 422)
        self.assertEqual((await self.history())["records"], [])
        full = marks + [{"learner_id": 4, "status": "ABSENT"}]
        self.assertEqual((await self.submit(full)).json()["created"], 2)
        result = await self.history()
        self.assertEqual(len(result["records"]), 1)
        self.assertEqual(result["summary"]["attendance_percentage"], 100)
        with self.engine.begin() as db:
            db.execute(text("UPDATE users SET is_active=0 WHERE user_id=4"))
        self.assertEqual((await self.submit(full, self.day - timedelta(days=1))).status_code, 422)

    async def test_leave_and_holidays(self):
        with self.engine.begin() as db:
            for index, (decision, duration) in enumerate([
                ("APPROVED", "FULL_DAY"), ("APPROVED", "HALF_DAY"), ("PENDING", "FULL_DAY")
            ]):
                db.execute(text("""
                    INSERT INTO leave_applications
                    (enrollment_id, from_date, to_date, duration, reason, leave_status)
                    VALUES (1, :day, :day, :duration, 'Test', :decision)
                """), dict(day=self.day - timedelta(days=index), duration=duration, decision=decision))
            db.execute(text("""INSERT INTO holidays(holiday_date,holiday_name,created_by)
                             VALUES (:day,'Holiday',1)"""), {"day": self.day - timedelta(days=3)})
        marks = [{"learner_id": 3, "status": "LATE"}]
        self.assertEqual((await self.submit(marks)).status_code, 409)
        self.assertEqual((await self.submit([])).status_code, 200)
        self.assertIsNone((await self.history())["summary"]["attendance_percentage"])
        self.assertEqual((await self.submit(marks, self.day - timedelta(days=1))).status_code, 200)
        self.assertEqual((await self.submit([], self.day - timedelta(days=2))).status_code, 200)
        self.assertEqual((await self.submit(marks, self.day - timedelta(days=3))).status_code, 409)
        data = await self.history()
        self.assertEqual(data["summary"]["approved_leave_days"], 1.5)
        self.assertEqual(data["summary"]["countable_days"], 0.5)
        self.assertEqual(data["summary"]["attendance_percentage"], 100)
        self.assertEqual(data["summary"]["pending_days"], 1)
        path = "/attendance/" + str(data["records"][0]["attendance_id"])
        result = await self.client.patch(path, headers=self.admin, json={"status": "ABSENT"})
        self.assertEqual(result.status_code, 409)

    async def test_correction_window(self):
        marks = [{"learner_id": 3, "status": "ABSENT"}]
        self.assertEqual((await self.submit(marks, self.day - timedelta(days=1))).status_code, 200)
        path = "/attendance/" + str((await self.history())["records"][0]["attendance_id"])
        update = {"status": "LATE"}
        self.assertEqual((await self.client.patch(path, headers=self.trainer, json=update)).status_code, 403)
        self.assertEqual((await self.client.patch(path, headers=self.admin, json=update)).status_code, 200)
        with self.engine.begin() as db:
            db.execute(text("""INSERT INTO system_settings (setting_key, setting_value, updated_by)
                               VALUES ('trainer_correction_days','2',1)"""))
        result = await self.client.patch(path, headers=self.trainer, json={"status": "PRESENT"})
        self.assertEqual(result.status_code, 200)
