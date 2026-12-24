"""Report totals, exports, privacy, and transfers on an isolated test database."""

import csv
from datetime import date
from io import BytesIO, StringIO
from unittest.mock import patch

from openpyxl import load_workbook
from sqlalchemy import text

from testing.test_auth import AcademyTestCase


class ReportTests(AcademyTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        for module in ("reports", "report_data", "attendance", "leave_attendance"):
            self.enterContext(patch(f"backend.{module}.today", return_value=date(2026, 12, 24)))
        self.admin = await self.login("admin")
        self.learner = await self.login("learner")
        self.trainer = await self.login("trainer")
        self.month = {"month": 12, "year": 2026}
        with self.engine.begin() as db:
            db.execute(text("UPDATE learner_batches SET start_date='2026-12-21' WHERE learner_id=3"))
            db.execute(text("""
                INSERT INTO leave_applications(enrollment_id,from_date,to_date,duration,leave_status,reason)
                VALUES (1,'2026-12-24','2026-12-24','HALF_DAY','APPROVED','Private detail'),
                       (1,'2026-12-28','2026-12-28','FULL_DAY','APPROVED','Private detail')
            """))
            db.execute(text("""
                INSERT INTO attendance(enrollment_id,learner_id,batch_id,attendance_date,attendance_status,
                                       leave_id,other_half_status,marked_by)
                VALUES (1,3,1,'2026-12-21','ABSENT',NULL,NULL,2),
                       (1,3,1,'2026-12-22','LATE',NULL,NULL,2),
                       (1,3,1,'2026-12-24','ON_LEAVE',1,'PRESENT',2),
                       (1,3,1,'2026-12-28','ON_LEAVE',2,NULL,1)
            """))

    async def get(self, endpoint, actor, expected=200, **params):
        if endpoint != "daily":
            params = {**self.month, **params}
        response = await self.client.get("/reports/" + endpoint, headers=actor, params=params)
        self.assertEqual(response.status_code, expected, response.content[:300])
        if expected == 200:
            self.assertIn("no-store", response.headers["cache-control"])
            return response if params.get("format", "json") != "json" else response.json()

    async def test_monthly_and_individual_match_personal_history(self):
        response = await self.client.get("/attendance/me", headers=self.learner, params=self.month)
        reference = response.json()["summary"]
        self.assertEqual(reference["attendance_percentage"], 60)
        monthly = await self.get("monthly", self.admin, batch_id=1)
        individual = await self.get("learners/3", self.learner)
        for totals in [monthly["summary"], monthly["learners"][0], individual["summary"]]:
            self.assertEqual({k: totals[k] for k in reference}, reference)
            self.assertEqual(totals["working_days"], 4)
            self.assertEqual(totals["unmarked_days"], 1)
        self.assertEqual(len(individual["records"]), 4)
        self.assertEqual(len(individual["leave_history"]), 2)
        trainer = await self.get("learners/3", self.trainer)
        self.assertEqual(trainer["leave_history"], individual["leave_history"])
        self.assertNotIn("Private detail", str(individual))
        self.assertEqual(individual["records"][-1]["other_half_status"], "PRESENT")

    async def test_daily_partial_pending_holiday_and_unmarked(self):
        async def daily(day):
            return await self.get("daily", self.trainer, attendance_date=f"2026-12-{day}", batch_id=1)
        half = await daily(24)
        self.assertEqual(half["summary"]["present_days"], 0.5)
        self.assertEqual(half["summary"]["approved_leave_days"], 0.5)
        self.assertEqual((await daily(23))["records"][0]["attendance_status"], "UNMARKED")
        with self.engine.begin() as db:
            db.execute(text("INSERT INTO holidays VALUES ('2026-12-22','Break',1)"))
            db.execute(text("""
                INSERT INTO leave_applications(enrollment_id,from_date,to_date,duration,leave_status,reason)
                VALUES (1,'2026-12-21','2026-12-21','FULL_DAY','PENDING','Pending review')
            """))
        self.assertEqual((await daily(22))["records"][0]["attendance_status"], "HOLIDAY")
        pending = await daily(21)
        self.assertEqual(pending["records"][0]["attendance_status"], "PENDING")
        self.assertIsNone(pending["summary"]["attendance_percentage"])
        result = (await self.get("monthly", self.trainer))["summary"]
        self.assertEqual(result["pending_days"], 1)
        self.assertEqual(result["working_days"], 3)
        self.assertEqual(result["attendance_percentage"], 100)

    async def test_assignment_dates_transfers_and_roles(self):
        with self.engine.begin() as db:
            db.execute(text("UPDATE trainer_batches SET start_date='2026-12-22' WHERE batch_id=1"))
            db.execute(text("UPDATE learner_batches SET end_date='2026-12-22' WHERE enrollment_id=1"))
            db.execute(text("""
                INSERT INTO learner_batches(learner_id,batch_id,start_date) VALUES (3,2,'2026-12-23')
            """))
            for table in ("attendance", "leave_applications"):
                column = "attendance_date" if table == "attendance" else "from_date"
                batch = ",batch_id=2" if table == "attendance" else ""
                db.execute(text(f"UPDATE {table} SET enrollment_id=2{batch} WHERE {column}>'2026-12-22'"))
        personal = await self.get("learners/3", self.learner)
        self.assertEqual(len(personal["enrollments"]), 2)
        self.assertEqual(personal["summary"]["attendance_percentage"], 60)
        admin = await self.get("monthly", self.admin)
        self.assertEqual(len(admin["learners"]), 2)
        self.assertEqual(admin["summary"]["total_learners"], 1)
        trainer = await self.get("learners/3", self.trainer)
        self.assertEqual([row["attendance_date"] for row in trainer["records"]], ["2026-12-22"])
        self.assertEqual(trainer["leave_history"], [])
        await self.get("monthly", self.trainer, 403, batch_id=2, format="csv")
        await self.get("daily", self.trainer, 403, batch_id=1, attendance_date="2026-12-21")
        await self.get("learners/99", self.learner, 403, format="xlsx")
        await self.get("batches", self.learner, 403)
        await self.get("monthly", {}, 401)

    async def test_batch_average_and_weighted_percentage(self):
        with self.engine.begin() as db:
            db.execute(text("""
                INSERT INTO users(user_id,full_name,email,password_hash,user_role)
                VALUES (4,'Second','second@example.com','unused','LEARNER')
            """))
            db.execute(text("INSERT INTO learners VALUES (4,'L2','2026-12-24')"))
            db.execute(text("""
                INSERT INTO learner_batches(learner_id,batch_id,start_date) VALUES (4,1,'2026-12-24')
            """))
            db.execute(text("""
                INSERT INTO attendance(enrollment_id,learner_id,batch_id,attendance_date,attendance_status,marked_by)
                VALUES (2,4,1,'2026-12-24','PRESENT',2)
            """))
        rows = (await self.get("batches", self.admin))["batches"]
        self.assertEqual(rows[0]["total_learners"], 2)
        self.assertEqual(rows[0]["average_attendance_percentage"], 80)
        self.assertEqual(rows[0]["attendance_percentage"], 71.43)
        self.assertIsNone(rows[1]["average_attendance_percentage"])
        self.assertEqual(len((await self.get("batches", self.trainer))["batches"]), 1)

    async def test_exports_are_scoped_and_preserve_text(self):
        with self.engine.begin() as db:
            db.execute(text("UPDATE users SET full_name='=1+1' WHERE user_id=3"))
        for endpoint in ("daily", "monthly", "learners/3", "batches"):
            params = {"attendance_date": "2026-12-24"} if endpoint == "daily" else {}
            download = await self.get(endpoint, self.trainer, format="csv", **params)
            self.assertIn(".csv", download.headers["content-disposition"])
            rows = list(csv.DictReader(StringIO(download.content.decode("utf-8-sig"))))
            self.assertEqual(rows[0]["section"], "Summary")
            self.assertNotIn("Private detail", download.text)
            if endpoint != "batches":
                self.assertEqual(rows[1]["full_name"], "'=1+1")
            excel = await self.get(endpoint, self.trainer, format="xlsx", **params)
            self.assertIn(".xlsx", excel.headers["content-disposition"])
            book = load_workbook(BytesIO(excel.content))
            self.assertIn("Summary", book.sheetnames)
            for sheet in book:
                for cells in sheet.rows:
                    self.assertFalse(any(cell.data_type == "f" for cell in cells))
            if endpoint == "monthly":
                headers, values = list(book["Learners"].values)
                self.assertEqual(values[headers.index("Attendance Percentage")], 0.6)
                self.assertEqual(values[headers.index("Full Name")], "=1+1")
            book.close()

    async def test_invalid_dates_filters_and_missing_records(self):
        await self.get("daily", self.admin, 422, attendance_date="2026-12-25")
        await self.get("monthly", self.admin, 422, month=13)
        await self.get("monthly", self.admin, 422, format="pdf")
        await self.get("monthly", self.admin, 404, batch_id=99)
        await self.get("learners/99", self.admin, 404)
        empty = await self.get("monthly", self.admin, month=11)
        self.assertEqual(empty["learners"], [])
        self.assertIsNone(empty["summary"]["attendance_percentage"])
