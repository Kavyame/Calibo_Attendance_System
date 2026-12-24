"""Calendar and correction rules at the academy's date boundary."""

from datetime import date
from unittest.mock import patch

from sqlalchemy import text

from testing.test_auth import AcademyTestCase


class PolicyTests(AcademyTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.day = date(2026, 12, 24)
        for module in ("attendance", "batches", "admin"):
            self.enterContext(patch(f"backend.{module}.today", return_value=self.day))
        self.admin = await self.login("admin")
        self.trainer = await self.login("trainer")
        self.learner = await self.login("learner")

    async def test_admin_only_correction_window(self):
        url = "/admin/correction-policy"
        for headers in (self.trainer, self.learner):
            self.assertEqual((await self.client.get(url, headers=headers)).status_code, 403)
            self.assertEqual((await self.client.put(url, headers=headers,
                                                    json={"trainer_correction_days": 3})).status_code, 403)
        self.assertEqual((await self.client.get(url, headers=self.admin)).json(), {"trainer_correction_days": 0})
        for invalid in (-1, 0.5, True, "2"):
            response = await self.client.put(url, headers=self.admin, json={"trainer_correction_days": invalid})
            self.assertEqual(response.status_code, 422)
        submitted = await self.client.post("/attendance/bulk", headers=self.trainer, json={
            "batch_id": 1, "attendance_date": "2026-12-22", "records": [{"learner_id": 3, "status": "LATE"}]})
        self.assertEqual(submitted.status_code, 200)
        for days, expected in [(1, 403), (2, 200), (0, 403)]:
            payload = {"trainer_correction_days": days}
            self.assertEqual((await self.client.put(url, headers=self.admin, json=payload)).json(), payload)
            self.assertEqual((await self.client.get(url, headers=self.admin)).json(), payload)
            correction = await self.client.patch("/attendance/1", headers=self.trainer, json={"status": "PRESENT"})
            self.assertEqual(correction.status_code, expected)

    async def test_current_batch_course_and_end_date(self):
        with self.engine.begin() as db:
            db.execute(text("UPDATE batches SET end_date='2026-12-24' WHERE batch_id=1"))
            db.execute(text("UPDATE learner_batches SET start_date='2026-12-24' WHERE learner_id=3"))
        path = "/batches/1/learners"
        roster = await self.client.get(path, headers=self.trainer)
        self.assertEqual(roster.json()[0]["learner_id"], 3)
        users = (await self.client.get("/admin/learners", headers=self.admin)).json()
        self.assertEqual(users[0]["course_name"], "Testing")
        with patch("backend.batches.today", return_value=date(2026, 12, 25)):
            self.assertEqual((await self.client.get(path, headers=self.trainer)).json(), [])
            self.assertEqual((await self.client.get("/batches", headers=self.learner)).json(), [])
        with patch("backend.admin.today", return_value=date(2026, 12, 25)):
            users = (await self.client.get("/admin/learners", headers=self.admin)).json()
            self.assertIsNone(users[0]["batch_id"])
            self.assertIsNone(users[0]["course_name"])
