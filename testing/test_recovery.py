"""Test reset emails using a mocked SMTP client, never a real mail service."""

import os
import secrets
import smtplib
import ssl
from unittest.mock import call, patch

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
        self.smtp = self.enterContext(patch("backend.recovery.smtplib.SMTP_SSL"))
        self.alternate = self.enterContext(patch("backend.recovery.smtplib.SMTP"))
        self.mail = self.smtp.return_value.__enter__.return_value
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
        code = message.get_content().splitlines()[2]
        self.assertRegex(code, r"^[0-9]{6}$")
        return code

    async def reset(self, code, expected, **changes):
        response = await self.client.post("/auth/reset-password", json={
            "email": "learner@example.com", "code": code,
            "new_password": self.new, "confirm_password": self.new, **changes,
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
        await self.reset(first, 400)
        await self.reset(second, 200)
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
        await self.reset(self.code("admin"), 200, email="admin@example.com")
        self.password = self.new
        await self.login("admin")

    async def test_validation_and_expiry(self):
        await self.request_code()
        code = self.code()
        await self.reset(code, 422, confirm_password="mismatch")
        await self.reset(code, 422, new_password="short", confirm_password="short")
        await self.reset(code, 422, user_id=2)
        for malformed in ("12345", "1234567", "a12345", "１２３４５６", secrets.token_urlsafe(32)):
            await self.reset(malformed, 422)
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
            await self.reset("987654", 400)
        await self.reset("987654", 429)
        self.clock.return_value += recovery.TTL
        await self.reset("987654", 400)

    async def test_leading_zeros_and_email_binding(self):
        with patch("backend.recovery.secrets.randbelow", return_value=42):
            await self.request_code()
        self.assertEqual(self.code(), "000042")
        await self.reset("000042", 400, email="trainer@example.com")
        await self.reset("000042", 200)

    async def test_identical_codes_for_different_accounts_are_independent(self):
        with patch("backend.recovery.secrets.randbelow", return_value=123456):
            await self.request_code("trainer")
            await self.request_code()
        await self.reset("123456", 200)
        await self.reset("123456", 200, email="trainer@example.com")

    async def test_five_wrong_guesses_expire_only_the_code(self):
        await self.request_code()
        code = self.code()
        wrong = "000000" if code != "000000" else "999999"
        for _ in range(5):
            await self.reset(wrong, 400)
        await self.reset(code, 400)
        await self.login("learner")
        await self.request_code()
        await self.reset(self.code(), 200)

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
        await self.reset(self.code("trainer"), 400, email="trainer@example.com")

    async def test_gmail_connection_timeout_uses_tls_before_login(self):
        self.smtp.side_effect = TimeoutError()
        with patch.dict(os.environ, {"RECOVERY_SMTP_HOST": "smtp.gmail.com"}):
            with self.assertLogs("backend.recovery", level="WARNING"):
                await self.request_code()
        self.alternate.assert_called_once_with("smtp.gmail.com", port=587, timeout=10)
        mail = self.alternate.return_value.__enter__.return_value
        context = mail.starttls.call_args.kwargs["context"]
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertEqual(mail.method_calls[:2], [
            call.starttls(context=context), call.login("test", "dummy")
        ])
        mail.send_message.assert_called_once()

    async def test_no_retry_on_login_failure_or_certificate_error(self):
        with patch.dict(os.environ, {"RECOVERY_SMTP_HOST": "smtp.gmail.com"}):
            self.mail.login.side_effect = smtplib.SMTPAuthenticationError(535, b"private detail")
            with self.assertLogs("backend.recovery", level="WARNING") as records:
                await self.request_code()
            self.assertIn("535", records.output[0])
            self.assertNotIn("private detail", records.output[0])
            self.smtp.side_effect = ssl.SSLCertVerificationError("certificate failure")
            with self.assertLogs("backend.recovery", level="WARNING"):
                await self.request_code()
        self.alternate.assert_not_called()
        self.mail.send_message.assert_not_called()

    async def test_failed_starttls_never_sends_credentials(self):
        self.smtp.side_effect = ConnectionRefusedError()
        mail = self.alternate.return_value.__enter__.return_value
        mail.starttls.side_effect = smtplib.SMTPNotSupportedError("no STARTTLS")
        with patch.dict(os.environ, {"RECOVERY_SMTP_HOST": "smtp.gmail.com"}):
            with self.assertLogs("backend.recovery", level="WARNING"):
                await self.request_code()
        mail.login.assert_not_called()
        mail.send_message.assert_not_called()

    async def test_disconnect_after_acceptance_keeps_the_code_valid(self):
        self.smtp.return_value.__exit__.side_effect = smtplib.SMTPServerDisconnected()
        with self.assertLogs("backend.recovery", level="WARNING"):
            await self.request_code()
        self.mail.send_message.assert_called_once()
        await self.reset(self.code(), 200)

    async def test_lost_smtp_reply_keeps_emailed_code_usable_once(self):
        self.mail.send_message.side_effect = smtplib.SMTPServerDisconnected("lost reply")
        with self.assertLogs("backend.recovery", level="WARNING") as records:
            await self.request_code()
        code = self.code()
        self.assertIn("Delivery unconfirmed", records.output[0])
        self.assertNotIn(code, records.output[0])
        self.mail.send_message.assert_called_once()
        self.alternate.assert_not_called()
        await self.reset(code, 200)
        await self.reset(code, 400)

    async def test_definite_resend_failure_preserves_previous_code(self):
        await self.request_code()
        first = self.code()
        self.clock.return_value += 10
        self.mail.send_message.side_effect = smtplib.SMTPDataError(554, b"rejected")
        with self.assertLogs("backend.recovery", level="WARNING"):
            await self.request_code()
        await self.reset(self.code(), 400)
        await self.reset(first, 200)

    async def test_login_disconnect_does_not_revoke_or_extend_previous_code(self):
        await self.request_code()
        first = self.code()
        self.clock.return_value += 10
        self.mail.login.side_effect = smtplib.SMTPServerDisconnected()
        with self.assertLogs("backend.recovery", level="WARNING"):
            await self.request_code()
        self.mail.send_message.assert_called_once()
        self.clock.return_value += recovery.TTL - 10
        await self.reset(first, 400)

    async def test_disconnect_during_gmail_login_uses_alternate_before_sending(self):
        self.mail.login.side_effect = smtplib.SMTPServerDisconnected()
        with patch.dict(os.environ, {"RECOVERY_SMTP_HOST": "smtp.gmail.com"}):
            with self.assertLogs("backend.recovery", level="WARNING"):
                await self.request_code()
        self.mail.send_message.assert_not_called()
        self.mail = self.alternate.return_value.__enter__.return_value
        self.mail.starttls.assert_called_once()
        self.mail.send_message.assert_called_once()
        await self.reset(self.code(), 200)

    async def test_reused_password_can_be_corrected_with_same_code(self):
        await self.request_code()
        code = self.code()
        await self.reset(code, 422, new_password=self.password, confirm_password=self.password)
        await self.reset(code, 200)
        await self.reset(code, 400)

    async def test_reused_password_attempts_still_have_a_limit(self):
        await self.request_code()
        code = self.code()
        for _ in range(recovery.MAX_CODE_ATTEMPTS - 1):
            await self.reset(code, 422, new_password=self.password, confirm_password=self.password)
        await self.reset(code, 400, new_password=self.password, confirm_password=self.password)
        await self.reset(code, 400)
