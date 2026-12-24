"""End-to-end API tests using temporary accounts, files and attendance."""

import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import text

from backend.attendance_rules import today
from testing.test_auth import AcademyTestCase


class LeaveTests(AcademyTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.admin = await self.login("admin")
        self.trainer = await self.login("trainer")
        self.learner = await self.login("learner")
        self.day = today()
        self.yesterday = self.day - timedelta(days=1)

    async def request(self, method, path, actor, body=None, expected=200, **kwargs):
        response = await self.client.request(method, path, headers=actor, json=body, **kwargs)
        self.assertEqual(response.status_code, expected, (method, path, response.text[:500]))
        return response.json()

    async def policy(self, trainers=False, backdate=False):
        values = {"trainer_can_approve": trainers, "allow_past_dates": backdate}
        await self.request("PUT", "/admin/leave-policy", self.admin, values)
        self.assertEqual(await self.request("GET", "/admin/leave-policy", self.admin), values)

    async def apply(self, start, end=None, duration="FULL_DAY", expected=201):
        result = await self.request("POST", "/leaves", self.learner, {
            "from_date": str(start), "to_date": str(end or start),
            "duration": duration, "reason": "Personal leave"
        }, expected)
        if expected == 201:
            self.assertEqual(result["leave_status"], "PENDING")
            return result["leave_id"]

    async def mark(self, day, status):
        await self.request("POST", "/attendance/bulk", self.trainer, {
            "batch_id": 1, "attendance_date": str(day),
            "records": [] if not status else [{"learner_id": 3, "status": status}],
        })

    async def totals(self):
        return (await self.request("GET", "/attendance/me", self.learner))["summary"]

    async def test_backdated_decision_and_recalculation(self):
        await self.mark(self.day, "LATE")
        await self.mark(self.yesterday, "ABSENT")
        self.assertEqual((await self.totals())["attendance_percentage"], 50)
        await self.apply(self.yesterday, expected=422)
        await self.policy(backdate=True)
        leave_id = await self.apply(self.yesterday)
        self.assertEqual((await self.totals())["pending_days"], 1)
        await self.apply(self.yesterday, self.day, expected=409)
        await self.request("PATCH", f"/leaves/{leave_id}/cancel", self.learner)
        self.assertEqual((await self.totals())["attendance_percentage"], 50)
        approval = {"decision": "APPROVED", "remarks": "Reviewed"}
        await self.request("PATCH", f"/leaves/{leave_id}/decision", self.admin, approval, 409)
        leave_id = await self.apply(self.yesterday)
        route = f"/leaves/{leave_id}/decision"
        await self.request("PATCH", route, self.learner, approval, 403)
        await self.request("PATCH", route, self.trainer, approval, 403)
        result = await self.request("PATCH", route, self.admin, approval)
        self.assertEqual(result["attendance_days_updated"], 1)
        await self.request("PATCH", route, self.admin, approval, 409)
        await self.request("PATCH", f"/leaves/{leave_id}/cancel", self.learner, expected=409)
        await self.apply(self.yesterday, expected=409)
        summary = await self.totals()
        self.assertEqual(summary["approved_leave_days"], 1)
        self.assertEqual(summary["attendance_percentage"], 100)
        self.assertEqual(summary["absent_days"], 0)
        history = await self.request("GET", "/leaves/me?status=APPROVED", self.learner)
        self.assertEqual(history[0]["remarks"], "Reviewed")
        with self.engine.connect() as db:
            self.assertEqual(db.scalar(text("SELECT COUNT(*) FROM attendance")), 2)
            self.assertEqual(db.scalar(text("SELECT COUNT(*) FROM notifications WHERE recipient_id=3")), 1)
            self.assertEqual(db.scalar(text("SELECT new_status FROM attendance_audit_logs")), "ON_LEAVE")

    async def test_trainer_rejection_and_half_day(self):
        await self.policy(trainers=True)
        leave_id = await self.apply(self.day)
        await self.mark(self.day, None)
        response = await self.request("GET", "/leaves?batch_id=1&learner_id=3&status=PENDING", self.trainer)
        self.assertEqual([r["leave_id"] for r in response], [leave_id])
        await self.request("PATCH", f"/leaves/{leave_id}/decision", self.trainer,
                           {"decision": "REJECTED", "remarks": "Please resubmit."})
        self.assertEqual((await self.totals())["pending_days"], 0)
        await self.mark(self.day, "PRESENT")
        await self.apply(self.day, self.day + timedelta(days=1), "HALF_DAY", 422)
        leave_id = await self.apply(self.day, duration="HALF_DAY")
        await self.request("PATCH", f"/leaves/{leave_id}/decision", self.trainer, {"decision": "APPROVED"})
        result = await self.totals()
        self.assertEqual(result["present_days"], 0.5)
        self.assertEqual(result["approved_leave_days"], 0.5)
        self.assertEqual(result["countable_days"], 0.5)

    async def test_multiple_days_and_holiday(self):
        tomorrow = self.day + timedelta(days=1)
        with self.engine.begin() as db:
            db.execute(text("INSERT INTO holidays(holiday_date, holiday_name, created_by) VALUES (:day,'Break',1)"),
                       {"day": tomorrow})
        await self.apply(tomorrow, expected=422)
        leave_id = await self.apply(self.day, tomorrow + timedelta(days=1))
        result = await self.request("PATCH", f"/leaves/{leave_id}/decision", self.admin, {"decision": "APPROVED"})
        self.assertEqual(result["attendance_days_updated"], 2)
        with self.engine.connect() as db:
            self.assertEqual(db.scalar(text("SELECT COUNT(*) FROM attendance WHERE attendance_date=:day"),
                                       {"day": tomorrow}), 0)
        self.assertEqual((await self.totals())["approved_leave_days"], 1)

    async def test_files_and_visibility(self):
        await self.policy(trainers=True)
        await self.request("GET", "/leaves", self.learner, expected=403)
        await self.request("PUT", "/admin/leave-policy", self.trainer, {}, 403)
        leave_id = await self.apply(self.day)
        path = f"/leaves/{leave_id}/attachment"
        with tempfile.TemporaryDirectory() as folder, patch("backend.leaves.UPLOADS", Path(folder)):
            await self.request("POST", path, self.learner, expected=422,
                               files={"document": ("note.pdf", b"invalid")})
            content = b"%PDF-1.4\n%%EOF"
            data = await self.request("POST", path, self.learner, expected=201,
                                      files={"document": ("note.pdf", content)})
            self.assertTrue(data["has_attachment"])
            self.assertEqual((await self.client.get(path, headers=self.trainer)).content, content)
            self.assertEqual((await self.client.get(path, headers=self.admin)).content, content)
            with self.engine.begin() as db:
                db.execute(text("UPDATE trainer_batches SET end_date='2021-01-01' WHERE batch_id=1"))
            self.assertEqual(await self.request("GET", "/leaves", self.trainer), [])
            await self.request("GET", path, self.trainer, expected=404)
            await self.request("PATCH", f"/leaves/{leave_id}/decision", self.trainer, {"decision": "APPROVED"}, 404)
            self.assertEqual((await self.client.get(path, headers=self.learner)).content, content)
