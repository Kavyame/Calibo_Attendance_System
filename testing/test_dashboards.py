"""End-to-end checks for dashboard totals and role boundaries."""

from datetime import date
from unittest.mock import patch

from sqlalchemy import text

from testing.test_auth import AcademyTestCase


class DashboardTests(AcademyTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        for module in ("dashboards", "report_data", "attendance", "leave_attendance", "reports"):
            self.enterContext(patch(f"backend.{module}.today", return_value=date(2026, 12, 24)))
        self.accounts = {role: await self.login(role) for role in ("admin", "trainer", "learner")}
        with self.engine.begin() as db:
            db.execute(text("UPDATE learner_batches SET start_date='2026-12-01' WHERE learner_id=3"))

    async def view(self, role, actor=None, expected=200):
        r = await self.client.get("/dashboard/" + role, headers=self.accounts.get(actor or role, {}))
        self.assertEqual(r.status_code, expected, r.text[:300])
        if expected == 200:
            self.assertIn("no-store", r.headers["cache-control"])
            return r.json()

    def add_marks(self):
        with self.engine.begin() as db:
            db.execute(text("""
                INSERT INTO leave_applications(enrollment_id,from_date,to_date,duration,leave_status,reason)
                VALUES (1,'2026-12-24','2026-12-24','HALF_DAY','APPROVED','Private'),
                       (1,'2026-12-28','2026-12-28','FULL_DAY','APPROVED','Private')
            """))
            db.execute(text("""
                INSERT INTO attendance(enrollment_id,learner_id,batch_id,attendance_date,
                                       attendance_status,other_half_status,leave_id,marked_by)
                VALUES (1,3,1,'2026-12-21','ABSENT',NULL,NULL,2),
                       (1,3,1,'2026-12-22','LATE',NULL,NULL,2),
                       (1,3,1,'2026-12-24','ON_LEAVE','PRESENT',1,2),
                       (1,3,1,'2026-12-28','ON_LEAVE',NULL,2,1)
            """))

    async def test_dashboard_permissions(self):
        for role in self.accounts:
            await self.view(role, "anonymous", 401)
            for actor in self.accounts:
                if actor != role:
                    await self.view(role, actor, 403)

    async def test_matching_attendance_and_half_day(self):
        self.add_marks()
        admin = await self.view("admin")
        trainer = await self.view("trainer")
        learner = await self.view("learner")
        self.assertEqual((admin["total_learners"], admin["total_trainers"], admin["active_batches"]), (1, 1, 2))
        self.assertEqual(admin["overall_attendance_percentage"], 60)
        self.assertEqual(trainer["total_assigned_batches"], 1)
        self.assertEqual(trainer["batches"][0]["attendance_percentage"], 60)
        self.assertEqual(admin["today"], trainer["today"])
        self.assertEqual(admin["today"]["headcounts"]["present"], 1)
        self.assertEqual(admin["today"]["headcounts"]["on_leave"], 1)
        self.assertEqual(admin["today"]["summary"]["present_days"], 0.5)
        self.assertEqual(admin["today"]["summary"]["approved_leave_days"], 0.5)
        self.assertEqual(admin["today"]["summary"]["attendance_percentage"], 100)
        self.assertEqual(learner["current_batch"]["course_name"], "Testing")
        self.assertEqual(learner["learner_code"], "L1")
        self.assertEqual(learner["summary"]["working_days"], 24)
        self.assertEqual(learner["summary"]["attendance_percentage"], 60)
        self.assertEqual(learner["summary"]["countable_days"], 2.5)
        self.assertEqual([r["attendance_date"] for r in learner["recent_attendance"]],
                         ["2026-12-24", "2026-12-22", "2026-12-21"])
        daily = await self.client.get("/reports/daily?attendance_date=2026-12-24", headers=self.accounts["admin"])
        for name, value in admin["today"]["summary"].items():
            self.assertEqual(value, daily.json()["summary"][name])

    async def test_pending_request_counts_holidays_and_unread(self):
        self.add_marks()
        with self.engine.begin() as db:
            db.execute(text("INSERT INTO holidays VALUES ('2026-12-24','Break',1)"))
            db.execute(text("""
                INSERT INTO leave_applications(enrollment_id,from_date,to_date,duration,leave_status,reason)
                VALUES (1,'2026-12-21','2026-12-21','FULL_DAY','PENDING','Private'),
                       (1,'2026-12-29','2026-12-31','FULL_DAY','PENDING','Private')
            """))
            db.execute(text("""
                INSERT INTO notifications(recipient_id,message,read_at)
                VALUES (3,'New',NULL),(3,'Read',CURRENT_TIMESTAMP),(1,'Staff',NULL)
            """))
        admin = await self.view("admin")
        learner = await self.view("learner")
        trainer = await self.view("trainer")
        for view in (admin, trainer, learner):
            self.assertEqual(view["pending_leave_applications"], 2)
            self.assertNotIn("Private", str(view))
        self.assertEqual(learner["unread_notifications"], 1)
        self.assertEqual(trainer["unread_notifications"], 0)
        self.assertEqual(admin["today"]["holiday_name"], "Break")
        self.assertEqual(admin["today"]["summary"]["countable_days"], 0)
        self.assertEqual(learner["summary"]["working_days"], 23)
        self.assertEqual(learner["summary"]["pending_days"], 1)
        self.assertEqual(learner["summary"]["countable_days"], 1)
        self.assertEqual(admin["overall_attendance_percentage"], 100)
        self.assertEqual(trainer["batches"][0]["attendance_percentage"], 100)

    async def test_trainer_scope_and_learner_transfer(self):
        with self.engine.begin() as db:
            db.execute(text("UPDATE learner_batches SET end_date='2026-12-22' WHERE enrollment_id=1"))
            db.execute(text("UPDATE trainer_batches SET start_date='2026-12-22' WHERE batch_id=1"))
            db.execute(text("""
                INSERT INTO learner_batches(learner_id,batch_id,start_date) VALUES (3,2,'2026-12-24')
            """))
            db.execute(text("""
                INSERT INTO attendance(enrollment_id,learner_id,batch_id,attendance_date,attendance_status,marked_by)
                VALUES (1,3,1,'2026-12-21','ABSENT',1),(1,3,1,'2026-12-22','PRESENT',1),
                       (2,3,2,'2026-12-24','ABSENT',1)
            """))
            db.execute(text("""
                INSERT INTO leave_applications(enrollment_id,from_date,to_date,duration,leave_status,reason)
                VALUES (2,'2026-12-27','2026-12-27','FULL_DAY','PENDING','Private')
            """))
        trainer = await self.view("trainer")
        self.assertEqual(trainer["total_learners"], 0)
        self.assertEqual(trainer["pending_leave_applications"], 0)
        self.assertEqual(trainer["batches"], [{"batch_id": 1, "batch_name": "A", "total_learners": 0,
                                               "attendance_percentage": 100}])
        learner = await self.view("learner")
        self.assertEqual(learner["current_batch"]["batch_id"], 2)
        self.assertEqual(learner["summary"]["working_days"], 23)
        self.assertEqual(learner["summary"]["attendance_percentage"], 33.33)
        self.assertEqual((await self.view("admin"))["overall_attendance_percentage"], 33.33)

    async def test_empty_dashboards(self):
        with self.engine.begin() as db:
            db.execute(text("UPDATE learner_batches SET start_date='2027-01-01'"))
            db.execute(text("UPDATE trainer_batches SET end_date='2026-12-23' WHERE batch_id=1"))
        learner = await self.view("learner")
        self.assertIsNone(learner["current_batch"])
        self.assertEqual(learner["summary"]["working_days"], 0)
        self.assertIsNone(learner["summary"]["attendance_percentage"])
        self.assertEqual(learner["recent_attendance"], [])
        self.assertEqual((await self.view("trainer"))["batches"], [])
        self.assertIsNone((await self.view("admin"))["overall_attendance_percentage"])

    async def test_weighted_totals_and_recent_limit(self):
        with self.engine.begin() as db:
            db.execute(text("""
                INSERT INTO attendance(enrollment_id,learner_id,batch_id,attendance_date,attendance_status,marked_by)
                VALUES (1,3,1,:day,:status,1)
            """), [{"day": f"2026-12-{n:02d}", "status": "ABSENT" if n == 1 else "PRESENT"}
                   for n in range(1, 7)])
        self.assertEqual((await self.view("admin"))["overall_attendance_percentage"], 83.33)
        learner = await self.view("learner")
        self.assertEqual(len(learner["recent_attendance"]), 5)
        self.assertEqual(learner["summary"]["countable_days"], 6)
