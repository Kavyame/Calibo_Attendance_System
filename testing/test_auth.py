"""Run with python -m unittest discover -s testing. Uses an in-memory test database."""

import secrets
import unittest
from unittest.mock import patch

import httpx
from sqlalchemy import create_engine, text
from sqlalchemy.pool import StaticPool

from backend.auth import hasher
from backend.create_admin import create_admin
from backend.main import app
from backend.reset_password import reset_password


def make_test_database():
    engine = create_engine("sqlite://", poolclass=StaticPool,
                           connect_args={"check_same_thread": False})
    with engine.begin() as db:
        for table in [
            "users (user_id INTEGER PRIMARY KEY, full_name, email UNIQUE, password_hash, user_role, is_active DEFAULT 1, mobile)",
            "courses (course_id INTEGER PRIMARY KEY, course_code UNIQUE, course_name)",
            "trainers (trainer_id PRIMARY KEY, trainer_code UNIQUE)",
            "batches (batch_id INTEGER PRIMARY KEY, course_id, batch_name, start_date, end_date, batch_status)",
            "learners (learner_id PRIMARY KEY, learner_code UNIQUE, joining_date)",
            "learner_batches (enrollment_id INTEGER PRIMARY KEY, learner_id, batch_id, start_date, end_date)",
            "trainer_batches (trainer_id, batch_id, start_date, end_date)",
            """attendance (attendance_id INTEGER PRIMARY KEY, enrollment_id, learner_id, batch_id,
                attendance_date, attendance_status, leave_id, other_half_status, marked_by,
                UNIQUE(learner_id, batch_id, attendance_date))""",
            """leave_applications (leave_id INTEGER PRIMARY KEY, enrollment_id, leave_status,
                from_date, to_date, duration, reason, attachment_key,
                submitted_at DEFAULT CURRENT_TIMESTAMP, cancelled_at)""",
            """leave_approvals (approval_id INTEGER PRIMARY KEY, leave_id UNIQUE, reviewed_by,
                decision, remarks, reviewed_at DEFAULT CURRENT_TIMESTAMP)""",
            """notifications (notification_id INTEGER PRIMARY KEY, recipient_id, leave_id,
                message, created_at DEFAULT CURRENT_TIMESTAMP, read_at)""",
            "holidays (holiday_date PRIMARY KEY, holiday_name, created_by)",
            "system_settings (setting_key PRIMARY KEY, setting_value, updated_by)",
            """attendance_audit_logs (audit_id INTEGER PRIMARY KEY, attendance_id,
                old_status, new_status, old_other_half, new_other_half, changed_by,
                changed_at DEFAULT CURRENT_TIMESTAMP)""",
        ]:
            db.exec_driver_sql("CREATE TABLE " + table)
        db.exec_driver_sql("""
            CREATE TRIGGER log_attendance_correction AFTER UPDATE ON attendance BEGIN
                INSERT INTO attendance_audit_logs (attendance_id, old_status, new_status,
                    old_other_half, new_other_half, changed_by)
                VALUES (NEW.attendance_id, OLD.attendance_status, NEW.attendance_status,
                    OLD.other_half_status, NEW.other_half_status, NEW.marked_by);
            END
        """)
    return engine


class AcademyTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = make_test_database()
        self.password = secrets.token_urlsafe(20)
        create_admin(self.engine, "Admin", "admin@example.com", self.password)
        with self.engine.begin() as db:
            password_hash = hasher.hash(self.password)
            for uid, name, role in [(2, "trainer", "TRAINER"), (3, "learner", "LEARNER")]:
                db.execute(text("""
                    INSERT INTO users(user_id,full_name,email,password_hash,user_role)
                    VALUES (:uid,:name,:email,:hashed,:role)
                """), dict(uid=uid, name=name, email=name+"@example.com", hashed=password_hash, role=role))
            db.execute(text("INSERT INTO courses VALUES (1, 'TEST', 'Testing')"))
            db.execute(text("""
                INSERT INTO batches(batch_id,course_id,batch_name,start_date,end_date,batch_status)
                VALUES (1,1,'A','2020-01-01','2099-12-31','ACTIVE'),
                       (2,1,'B','2020-01-01','2099-12-31','ACTIVE')
            """))
            db.execute(text("INSERT INTO trainers VALUES (2,'T1')"))
            db.execute(text("INSERT INTO learners VALUES (3, 'L1', '2020-01-01')"))
            db.execute(text("INSERT INTO learner_batches(learner_id,batch_id,start_date) VALUES(3,1,'2020-01-01')"))
            db.execute(text("""INSERT INTO trainer_batches VALUES
                (2,1,'2020-01-01',NULL),(2,2,'2020-01-01','2020-01-02')"""))
        with patch("backend.main.build_engine", return_value=self.engine), patch("backend.main.check_schema"):
            await self.enterAsyncContext(app.router.lifespan_context(app))
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"))

    async def login(self, name):
        response = await self.client.post("/auth/login", data={
            "username": name + "@example.com", "password": self.password})
        self.assertEqual(response.status_code, 200)
        return {"Authorization": "Bearer " + response.json()["access_token"]}


class AuthTests(AcademyTestCase):
    async def test_permissions(self):
        self.assertEqual((await self.client.get("/batches")).status_code, 401)
        for name, visible, roster_code in [
            ("admin", [1, 2], 200), ("trainer", [1], 200), ("learner", [1], 403)
        ]:
            headers = await self.login(name)
            profile = await self.client.get("/auth/me", headers=headers)
            self.assertEqual(profile.json()["email"], name+"@example.com")
            self.assertNotIn("password_hash", profile.json())
            batches = await self.client.get("/batches", headers=headers)
            self.assertEqual([b["batch_id"] for b in batches.json()], visible)
            roster = await self.client.get("/batches/1/learners", headers=headers)
            self.assertEqual(roster.status_code, roster_code)
            if roster_code == 200:
                self.assertEqual(roster.json()[0]["learner_code"], "L1")
            if name == "trainer":
                expired = await self.client.get("/batches/2/learners", headers=headers)
                self.assertEqual(expired.status_code, 404)

    async def test_account_and_session_lifecycle(self):
        with self.assertRaises(ValueError):
            create_admin(self.engine, "Another", "second@example.com", self.password)
        headers = await self.login("learner")
        self.assertEqual((await self.client.post("/auth/logout", headers=headers)).status_code, 204)
        self.assertEqual((await self.client.get("/auth/me", headers=headers)).status_code, 401)
        headers = await self.login("learner")
        with self.engine.begin() as db:
            db.execute(text("UPDATE users SET is_active=0 WHERE user_id=3"))
        self.assertEqual((await self.client.get("/auth/me", headers=headers)).status_code, 401)
        response = await self.client.post("/auth/login", data={
            "username": "learner@example.com", "password": self.password})
        self.assertEqual(response.status_code, 401)

    async def test_local_password_reset(self):
        email = "trainer@example.com"
        new_password = secrets.token_urlsafe(24)
        with patch("backend.reset_password.getpass", side_effect=[new_password, "mismatch"]):
            with self.assertRaises(ValueError):
                reset_password(self.engine, email)
        await self.login("trainer")
        with patch("backend.reset_password.getpass", side_effect=[new_password, new_password]):
            reset_password(self.engine, email)
        old = await self.client.post("/auth/login", data={"username": email, "password": self.password})
        self.assertEqual(old.status_code, 401)
        await self.login("learner")
        self.password = new_password
        headers = await self.login("trainer")
        batches = await self.client.get("/batches", headers=headers)
        self.assertEqual([row["batch_id"] for row in batches.json()], [1])
        with self.assertRaises(ValueError):
            reset_password(self.engine, "admin@example.com")
