"""Exercise the signed-in password flow with temporary accounts and credentials."""

import secrets
from unittest.mock import patch

from sqlalchemy import text

from backend.auth import hasher
from backend.reset_password import reset_password
from testing.test_auth import AcademyTestCase


class PasswordChangeTests(AcademyTestCase):
    route = "/auth/change-password"

    def form(self, **overrides):
        new = secrets.token_urlsafe(20)
        return {"current_password": self.password, "new_password": new,
                "confirm_password": new, **overrides}

    async def change(self, headers, values, expected):
        response = await self.client.post(self.route, headers=headers, json=values)
        self.assertEqual(response.status_code, expected)
        for key, value in values.items():
            if "password" in key and isinstance(value, str) and value.strip():
                self.assertNotIn(value, response.text)
        self.assertNotIn("password_hash", response.text)
        return response

    async def test_admin_change_ends_only_own_sessions(self):
        first, second = await self.login("admin"), await self.login("admin")
        other = await self.login("learner")
        body = self.form()
        result = await self.change(first, body, 200)
        self.assertTrue(result.json()["sign_in_required"])
        self.assertEqual(result.headers["cache-control"], "no-store")
        for headers in (first, second):
            self.assertEqual((await self.client.get("/auth/me", headers=headers)).status_code, 401)
        self.assertEqual((await self.client.get("/auth/me", headers=other)).status_code, 200)
        old_login = await self.client.post("/auth/login", data={
            "username": "admin@example.com", "password": self.password})
        self.assertEqual(old_login.status_code, 401)
        self.password = body["new_password"]
        fresh = await self.login("admin")
        profile = await self.client.get("/auth/me", headers=fresh)
        self.assertEqual(profile.json()["user_role"], "ADMIN")
        self.assertNotIn("password_hash", profile.json())
        with self.engine.connect() as db:
            stored = db.scalar(text("SELECT password_hash FROM users WHERE user_id=1"))
            self.assertNotEqual(stored, self.password)
            self.assertTrue(hasher.verify(stored, self.password))

    async def test_trainer_and_learner_change_their_own_passwords(self):
        for role in ("trainer", "learner"):
            session = await self.login(role)
            body = self.form()
            await self.change(session, body, 200)
            self.assertEqual((await self.client.get("/auth/me", headers=session)).status_code, 401)
            with patch.object(self, "password", body["new_password"]):
                await self.login(role)
        await self.login("admin")

    async def test_wrong_current_password_and_expired_session(self):
        await self.change({}, self.form(), 401)
        headers = await self.login("trainer")
        await self.change(headers, self.form(current_password=secrets.token_urlsafe(20)), 403)
        await self.login("trainer")
        self.assertEqual((await self.client.post("/auth/logout", headers=headers)).status_code, 204)
        await self.change(headers, self.form(), 401)

    async def test_invalid_input_does_not_change_credentials(self):
        headers = await self.login("learner")
        for candidate in (self.password, "too-short", " " * 15, "REPLACE_WITH_YOUR_PASSWORD", "x" * 257):
            await self.change(headers, self.form(new_password=candidate, confirm_password=candidate), 422)
        await self.change(headers, self.form(confirm_password=secrets.token_urlsafe(24)), 422)
        await self.change(headers, self.form(user_id=1), 422)
        await self.login("learner")
        await self.login("admin")

    async def test_local_reset_rejects_old_session(self):
        headers = await self.login("learner")
        replacement = secrets.token_urlsafe(24)
        with patch("backend.reset_password.getpass", return_value=replacement):
            reset_password(self.engine, "learner@example.com")
        self.assertEqual((await self.client.get("/auth/me", headers=headers)).status_code, 401)

    async def test_conflicting_update_is_rejected(self):
        headers = await self.login("learner")
        with self.engine.begin() as db:
            db.exec_driver_sql("""
                CREATE TRIGGER simulate_conflict BEFORE UPDATE OF password_hash ON users
                BEGIN SELECT RAISE(IGNORE); END
            """)
        await self.change(headers, self.form(), 409)
        await self.login("learner")
