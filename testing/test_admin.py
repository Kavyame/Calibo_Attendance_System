"""Admin workflow tests. Run from the repository root with unittest discover -s testing."""

import secrets
import unittest
from unittest.mock import patch

import httpx
from sqlalchemy import text

from backend.create_admin import create_admin
from backend.main import app
from testing.test_auth import make_test_database


class AdminTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = make_test_database()
        self.password = secrets.token_urlsafe(20)
        create_admin(self.engine, "Admin", "admin@example.com", self.password)
        with patch("backend.main.build_engine", return_value=self.engine), patch("backend.main.check_schema"):
            await self.enterAsyncContext(app.router.lifespan_context(app))
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"))
        self.admin = await self.login("admin@example.com")

    async def login(self, email):
        response = await self.client.post("/auth/login", data={"username": email, "password": self.password})
        self.assertEqual(response.status_code, 200)
        return {"Authorization": "Bearer " + response.json()["access_token"]}

    async def call(self, method, path, body=None, status=200, headers=None):
        response = await self.client.request(method, "/admin" + path, json=body,
                                             headers=self.admin if headers is None else headers)
        self.assertNotIn(self.password, response.text)
        self.assertNotIn("password_hash", response.text)
        self.assertEqual(response.status_code, status, (path, response.text))
        return response.json()

    async def test_admin_workflow(self):
        course = {"course_name": "Foundations", "course_code": "A1"}
        await self.call("GET", "/courses", headers={}, status=401)
        cid = (await self.call("POST", "/courses", course, 201))["course_id"]
        await self.call("POST", "/courses", course, 409)
        await self.call("PUT", f"/courses/{cid}", {**course, "course_name": "Updated"})
        self.assertEqual((await self.call("GET", "/courses"))[0]["course_name"], "Updated")
        batch = dict(course_id=cid, batch_name="A", start_date="2020-01-01", end_date="2099-12-31")
        await self.call("POST", "/batches", {**batch, "end_date": "2019-12-31"}, 422)
        first = (await self.call("POST", "/batches", batch, 201))["batch_id"]
        second = (await self.call("POST", "/batches", {**batch, "batch_name": "B"}, 201))["batch_id"]
        self.assertEqual(len(await self.call("GET", "/batches")), 2)
        profile = dict(full_name="Trainer", email="trainer@example.com", trainer_code="T1")
        invalid = await self.call("POST", "/trainers", {**profile, "password": "too-short"}, 422)
        self.assertNotIn("too-short", str(invalid))
        await self.call("POST", "/trainers", {**profile, "password": "REPLACE_WITH_YOUR_PASSWORD"}, 422)
        trainer = await self.call("POST", "/trainers", {**profile, "password": self.password}, 201)
        tid = trainer["trainer_id"]
        await self.call("PUT", f"/trainers/{tid}", {**profile, "full_name": "Updated Trainer"})
        self.assertEqual((await self.call("GET", "/trainers"))[0]["full_name"], "Updated Trainer")
        instructor = await self.login(profile["email"])
        await self.call("GET", "/learners", headers=instructor, status=403)
        assignment = dict(batch_id=first, start_date="2020-01-01")
        await self.call("POST", f"/trainers/{tid}/assignments", assignment, 201)
        await self.call("POST", f"/trainers/{tid}/assignments", assignment, 409)
        self.assertEqual(len(await self.call("GET", f"/trainers/{tid}/assignments")), 1)
        learner = dict(full_name="Student", email="learner@example.com", learner_code="L1",
                       joining_date="2020-01-01")
        record = await self.call("POST", "/learners", {**learner, "password": self.password}, 201)
        lid = record["learner_id"]
        await self.call("POST", "/learners", {**learner, "email": "other@example.com",
                                               "password": self.password}, 409)
        with self.engine.connect() as db:
            self.assertFalse(db.scalar(text("SELECT 1 FROM users WHERE email='other@example.com'")))
        student = await self.login(learner["email"])
        await self.call("POST", "/courses", course, 403, student)
        path = f"/learners/{lid}"
        await self.call("PUT", path, {**learner, "full_name": "Updated Learner"})
        await self.call("PATCH", f"/users/{lid}/status", {"is_active": False})
        self.assertEqual((await self.client.get("/auth/me", headers=student)).status_code, 401)
        await self.call("POST", path + "/assignments", assignment, 409)
        await self.call("PATCH", f"/users/{lid}/status", {"is_active": True})
        await self.call("PUT", f"/batches/{first}", {**batch, "batch_status": "INACTIVE"})
        await self.call("POST", path + "/assignments", assignment, 409)
        await self.call("PUT", f"/batches/{first}", batch)
        enrollment = await self.call("POST", path + "/assignments", assignment, 201)
        await self.call("POST", path + "/assignments", {**assignment, "batch_id": second}, 409)
        await self.call("PUT", path, {**learner, "joining_date": "2021-01-01"}, 409)
        transfer = dict(from_batch_id=first, to_batch_id=second, effective_date="2021-01-01")
        with self.engine.begin() as db:
            db.execute(text("""
                INSERT INTO leave_applications(enrollment_id, from_date, to_date, duration, reason, leave_status)
                VALUES (:id, '2021-01-01', '2021-01-01', 'FULL_DAY', 'Test', 'PENDING')
            """), {"id": enrollment["enrollment_id"]})
        await self.call("POST", path + "/transfer", transfer, 409)
        self.assertIsNone((await self.call("GET", path + "/assignments"))[0]["end_date"])
        transfer["effective_date"] = "2021-01-02"
        await self.call("POST", path + "/transfer", transfer, 201)
        history = await self.call("GET", path + "/assignments")
        self.assertEqual([row["batch_id"] for row in history], [first, second])
        self.assertEqual(history[0]["end_date"], "2021-01-01")
        self.assertEqual((await self.call("GET", "/learners"))[0]["batch_id"], second)
        roster = await self.client.get(f"/batches/{first}/learners", headers=instructor)
        self.assertEqual(roster.json(), [])
