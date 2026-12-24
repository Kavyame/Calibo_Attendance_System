"""Test reset emails using a mocked SMTP client, never a real mail service."""

import os
import secrets
from unittest.mock import patch

from sqlalchemy import text

from backend import recovery
from testing.test_auth import AcademyTestCase


class RecoveryTests(AcademyTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.enterContext(patch.dict(os.environ, {
            "RECOVERY_SMTP_HOST": "smtp.example.com", "RECOVERY_SMTP_USER": "test",
            "RECOVERY_SMTP_PASSWORD": "dummy", "RECOVERY_FROM": "support@example.com",
        }))
        smtp = self.enterContext(patch("backend.recovery.smtplib.SMTP_SSL"))
        self.mail = smtp.return_value.__enter__.return_value
        self.clock = self.enterContext(patch("backend.recovery.monotonic", return_value=100))
        self.new = secrets.token_urlsafe(24)

    async def request_code(self, role="learner"):
        response = await self.client.post("/auth/forgot-password", json={"email": role+"@example.com"})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.json(), {"message": recovery.ACCEPTED})
        return response.json()

    def code(self, role="learner"):
        message = self.mail.send_message.call_args.args[0]
        self.assertEqual(message["To"], role+"@example.com")
        return message.get_content().splitlines()[2]

    async def reset(self, code, expected, **changes):
        response = await self.client.post("/auth/reset-password", json={
            "code": code, "new_password": self.new, "confirm_password": self.new, **changes,
        })
        self.assertEqual(response.status_code, expected)
        self.assertNotIn(code, response.text)
        self.assertNotIn(self.new, response.text)

    async def test_one_use_and_sessions(self):
        old = await self.login("learner")
        other = await self.login("trainer")
        await self.request_code()
        first = self.code()
        await self.request_code()
        second = self.code()
        self.assertNotEqual(first, second)
        self.assertEqual((await self.client.get("/auth/me", headers=old)).status_code, 200)
        await self.reset(first, 200)
        await self.reset(first, 400)
        await self.reset(second, 400)
        self.assertEqual((await self.client.get("/auth/me", headers=old)).status_code, 401)
        self.assertEqual((await self.client.get("/auth/me", headers=other)).status_code, 200)
        self.assertEqual((await self.client.post("/auth/login", data={
            "username": "learner@example.com", "password": self.password})).status_code, 401)
        self.password = self.new
        await self.login("learner")

    async def test_unknown_and_inactive_accounts(self):
        with self.engine.begin() as db:
            db.execute(text("UPDATE users SET is_active=0 WHERE user_id=2"))
        unknown = await self.request_code("missing")
        self.assertEqual(unknown, await self.request_code("trainer"))
        self.mail.send_message.assert_not_called()
        self.assertEqual(unknown, await self.request_code("admin"))
        await self.reset(self.code("admin"), 200)
        self.password = self.new
        await self.login("admin")

    async def test_validation_and_expiry(self):
        await self.request_code()
        code = self.code()
        await self.reset(code, 422, confirm_password="mismatch")
        await self.reset(code, 422, new_password="short", confirm_password="short")
        await self.reset(code, 422, user_id=2)
        await self.reset(secrets.token_urlsafe(32), 400)
        self.clock.return_value += recovery.TTL
        await self.reset(code, 400)
        await self.login("learner")

    async def test_throttles_and_changed_address(self):
        for _ in range(5):
            await self.request_code()
        self.assertEqual(self.mail.send_message.call_count, 3)
        with self.engine.begin() as db:
            db.execute(text("UPDATE users SET email='different@example.com' WHERE user_id=3"))
        await self.reset(self.code(), 400)
        for _ in range(29):
            await self.reset(secrets.token_urlsafe(32), 400)
        await self.reset(secrets.token_urlsafe(32), 429)
        self.clock.return_value += recovery.TTL
        await self.reset(secrets.token_urlsafe(32), 400)

    async def test_missing_mail_config_and_failed_delivery(self):
        with patch.dict(os.environ, {"RECOVERY_SMTP_HOST": ""}):
            result = await self.client.post("/auth/forgot-password", json={"email": "learner@example.com"})
            self.assertEqual(result.status_code, 503)
            self.mail.send_message.assert_not_called()
        self.mail.send_message.side_effect = OSError("offline")
        with self.assertLogs("backend.recovery", level="WARNING"):
            await self.request_code()
        await self.reset(self.code(), 400)
        await self.login("learner")

    async def test_change_password_invalidates_outstanding_code(self):
        headers = await self.login("trainer")
        await self.request_code("trainer")
        updated = await self.client.post("/auth/change-password", headers=headers, json={
            "current_password": self.password, "new_password": self.new, "confirm_password": self.new})
        self.assertEqual(updated.status_code, 200)
        self.new = secrets.token_urlsafe(24)
        await self.reset(self.code("trainer"), 400)
