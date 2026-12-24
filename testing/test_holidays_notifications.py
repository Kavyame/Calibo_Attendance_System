"""Calendar changes, attendance reconciliation and private leave notifications."""

from datetime import timedelta

from sqlalchemy import text

from backend.attendance_rules import today
from testing.test_auth import AcademyTestCase


class CalendarInboxTests(AcademyTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.admin = await self.login("admin")
        self.trainer = await self.login("trainer")
        self.learner = await self.login("learner")
        self.day = today()

    async def request(self, method, path, actor, body=None, expected=200):
        response = await self.client.request(method, path, headers=actor, json=body)
        self.assertEqual(response.status_code, expected, (method, path, response.text[:500]))
        return response.json()

    async def holiday(self, day):
        return await self.request("POST", "/admin/holidays", self.admin,
                                  {"holiday_date": str(day), "holiday_name": "Break"}, 201)

    async def decision(self, start, end, status="APPROVED", duration="FULL_DAY"):
        item = await self.request("POST", "/leaves", self.learner, {
            "from_date": str(start), "to_date": str(end), "duration": duration,
            "reason": "Personal work",
        }, 201)
        return await self.request("PATCH", f"/leaves/{item['leave_id']}/decision",
                                  self.admin, {"decision": status})

    async def mark(self, expected=200):
        await self.request("POST", "/attendance/bulk", self.trainer, {
            "batch_id": 1, "attendance_date": str(self.day),
            "records": [{"learner_id": 3, "status": "PRESENT"}],
        }, expected)

    async def test_calendar_roles_dates_and_duplicates(self):
        path = "/admin/holidays"
        day = "2028-02-29"
        entry = {"holiday_date": day, "holiday_name": "Academy break"}
        await self.request("GET", "/holidays", {}, expected=401)
        await self.request("POST", path, self.trainer, entry, 403)
        await self.request("POST", path, self.learner, entry, 403)
        await self.request("POST", path, self.admin, {**entry, "holiday_name": "  "}, 422)
        await self.request("POST", path, self.admin, {**entry, "holiday_date": "2027-02-29"}, 422)
        await self.request("POST", path, self.admin, entry, 201)
        await self.request("POST", path, self.admin, entry, 409)
        route = f"{path}/{day}"
        change = {"holiday_name": "  Training break  "}
        await self.request("PATCH", route, self.trainer, change, 403)
        await self.request("PATCH", route, self.admin, change)
        await self.request("DELETE", route, self.learner, expected=403)
        await self.request("GET", "/holidays?month=2", self.admin, expected=422)
        await self.holiday("2028-03-01")
        listed = await self.request("GET", "/holidays?year=2028&month=2", self.learner)
        self.assertEqual(listed, [{**entry, "holiday_name": "Training break"}])
        self.assertEqual(len(await self.request("GET", "/holidays?year=2028", self.trainer)), 2)
        await self.request("DELETE", route, self.admin)
        await self.request("DELETE", route, self.admin, expected=404)
        await self.request("PATCH", route, self.admin, change, 404)

    async def test_holiday_hides_and_restores_mark(self):
        await self.mark()
        await self.holiday(self.day)
        await self.mark(409)
        await self.request("GET", f"/attendance/batches/1?attendance_date={self.day}",
                           self.trainer, expected=409)
        await self.request("POST", "/leaves", self.learner, {
            "from_date": str(self.day), "to_date": str(self.day),
            "reason": "Trip", "duration": "FULL_DAY",
        }, 422)
        hidden = await self.request("GET", "/attendance/me", self.learner)
        self.assertEqual(hidden["records"], [])
        self.assertEqual(hidden["summary"]["countable_days"], 0)
        await self.request("DELETE", f"/admin/holidays/{self.day}", self.admin)
        history = await self.request("GET", "/attendance/me", self.learner)
        self.assertEqual(history["summary"]["present_days"], 1)

    async def test_restored_date_inside_approved_leave(self):
        await self.holiday(self.day)
        result = await self.decision(self.day, self.day + timedelta(days=1))
        self.assertEqual(result["attendance_days_updated"], 1)
        restored = await self.request("DELETE", f"/admin/holidays/{self.day}", self.admin)
        self.assertEqual(restored["attendance_days_updated"], 1)
        history = await self.request("GET", "/attendance/me", self.learner)
        self.assertEqual(history["summary"]["approved_leave_days"], 1)
        self.assertEqual(history["records"][0]["attendance_status"], "ON_LEAVE")
        with self.engine.connect() as db:
            self.assertEqual(db.scalar(text("SELECT COUNT(*) FROM attendance")), 2)
            self.assertEqual(db.scalar(text("SELECT COUNT(*) FROM notifications")), 1)

    async def test_half_day_survives_calendar_change(self):
        await self.decision(self.day, self.day, duration="HALF_DAY")
        await self.mark()
        await self.holiday(self.day)
        result = await self.request("DELETE", f"/admin/holidays/{self.day}", self.admin)
        self.assertEqual(result["attendance_days_updated"], 0)
        history = await self.request("GET", "/attendance/me", self.learner)
        self.assertEqual(history["summary"]["present_days"], 0.5)
        self.assertEqual(history["summary"]["approved_leave_days"], 0.5)

    async def test_private_inbox_and_read_receipts(self):
        path = "/notifications/me"
        await self.request("GET", path, {}, expected=401)
        await self.decision(self.day, self.day, "REJECTED")
        await self.decision(self.day, self.day)
        with self.engine.begin() as db:
            db.execute(text("INSERT INTO notifications(recipient_id, message) VALUES (2,'Trainer only')"))
        page = await self.request("GET", path + "?limit=1", self.learner)
        self.assertEqual(page["unread_count"], 2)
        first = page["notifications"][0]
        self.assertIn("approved", first["message"])
        self.assertIsNone(first["read_at"])
        next_page = await self.request("GET", path + f"?before_id={page['next_before_id']}", self.learner)
        self.assertIsNone(next_page["next_before_id"])
        self.assertEqual(len(next_page["notifications"]), 1)
        self.assertIn("rejected", next_page["notifications"][0]["message"])
        mark = f"/notifications/{first['notification_id']}/read"
        await self.request("PATCH", mark, self.admin, expected=404)
        await self.request("PATCH", mark, self.trainer, expected=404)
        read = await self.request("PATCH", mark, self.learner)
        self.assertIsNotNone(read["read_at"])
        self.assertEqual(read, await self.request("PATCH", mark, self.learner))
        unread = await self.request("GET", path + "?unread_only=true", self.learner)
        self.assertEqual(unread["unread_count"], 1)
        self.assertEqual(unread["notifications"], next_page["notifications"])
        for count in (1, 0):
            result = await self.request("PATCH", path + "/read-all", self.learner)
            self.assertEqual(result["marked_read"], count)
        self.assertEqual((await self.request("GET", path, self.trainer))["unread_count"], 1)
        self.assertEqual((await self.request("GET", path, self.learner))["unread_count"], 0)
