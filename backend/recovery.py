"""Email-based account recovery for the single-process academy server."""

from dataclasses import dataclass
from email.message import EmailMessage
import hashlib
import hmac
import logging
import os
import secrets
import smtplib
import ssl
from threading import Lock
from time import monotonic

from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, EmailStr, SecretStr, Field, model_validator
from sqlalchemy import Connection, text
from sqlalchemy.exc import SQLAlchemyError

from .admin_models import AccountPassword
from .auth import PasswordChanged, hasher
from .database import get_connection

router = APIRouter(prefix="/auth", tags=["Authentication"])
log = logging.getLogger(__name__)
TTL = 15 * 60
ACCEPTED = "If the account is eligible, a reset code will be sent to its registered email."


class ResetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: EmailStr


class ResetPassword(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: SecretStr = Field(min_length=1, max_length=128)
    new_password: AccountPassword
    confirm_password: SecretStr = Field(min_length=1, max_length=256)

    @model_validator(mode="after")
    def matching_passwords(self):
        if self.new_password != self.confirm_password:
            raise ValueError("New password and confirmation must match.")
        return self


@dataclass(frozen=True)
class Ticket:
    user_id: int
    email: str
    binding: str
    expires: float


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class Recovery:
    """Only digests are retained. Tickets and throttles expire on restart."""

    def __init__(self):
        self.lock = Lock()
        self.tickets = {}
        self.windows = {}

    def allow(self, key, limit):
        now = monotonic()
        with self.lock:
            self.windows = {k: v for k, v in self.windows.items() if v[0] > now}
            if key not in self.windows and len(self.windows) >= 8192:
                return False
            expires, used = self.windows.get(key, (now + TTL, 0))
            if used >= limit:
                return False
            self.windows[key] = (expires, used + 1)
            return True

    def issue(self, sessions, account):
        now = monotonic()
        code = secrets.token_urlsafe(32)
        key = digest(code)
        ticket = Ticket(account["user_id"], account["email"],
                        sessions.binding(key, account["password_hash"]), now + TTL)
        with self.lock:
            self.tickets = {k: v for k, v in self.tickets.items() if v.expires > now}
            if len(self.tickets) >= 4096:
                return None
            self.tickets[key] = ticket
        return code

    def take(self, code):
        with self.lock:
            ticket = self.tickets.pop(digest(code), None)
        if ticket and ticket.expires > monotonic():
            return ticket
        return None


def configured():
    return all(os.getenv(name) for name in
               ("RECOVERY_SMTP_HOST", "RECOVERY_SMTP_USER", "RECOVERY_SMTP_PASSWORD", "RECOVERY_FROM"))


def send_code(recipient, code):
    """Use implicit TLS. Deliver only to the address read from the account."""
    msg = EmailMessage()
    msg["From"] = os.environ["RECOVERY_FROM"]
    msg["To"] = recipient
    msg["Subject"] = "Calibo Attendance password reset"
    msg.set_content(
        f"Enter this one-time code in the Calibo Attendance app within 15 minutes.\n\n{code}\n\n"
        "If you did not request a reset, ignore this email. Do not share the code."
    )
    with smtplib.SMTP_SSL(os.environ["RECOVERY_SMTP_HOST"], port=465, timeout=10,
                          context=ssl.create_default_context()) as mail:
        mail.login(os.environ["RECOVERY_SMTP_USER"], os.environ["RECOVERY_SMTP_PASSWORD"])
        mail.send_message(msg)


def deliver(state, address):
    # Do the account lookup and mail delivery after the public response.
    code = None
    try:
        with state.engine.connect() as db:
            account = db.execute(text("""
                SELECT user_id, email, password_hash FROM users WHERE email=:email AND is_active=1
            """), {"email": address}).mappings().first()
        if not account or not state.recovery.allow(("account", account["user_id"]), 3):
            return
        code = state.recovery.issue(state.sessions, account)
        if code:
            send_code(account["email"], code)
    except (SQLAlchemyError, OSError, ValueError, KeyError, smtplib.SMTPException):
        if code:
            state.recovery.take(code)
        log.warning("Password recovery failed. Check database and SMTP configuration.")


def client_host(request):
    return request.client.host if request.client else "unknown"


@router.post("/forgot-password", status_code=202, responses={
    503: {"description": "Recovery email is not configured."},
})
def forgot_password(body: ResetRequest, request: Request, response: Response, tasks: BackgroundTasks):
    """Request a one-time email code. No sign-in required."""
    if not configured():
        raise HTTPException(503, "Recovery email is not configured. Contact the academy administrator.")
    response.headers["Cache-Control"] = "no-store"
    state = request.app.state
    if (state.recovery.allow(("request", client_host(request)), 20)
            and state.recovery.allow(("address", digest(body.email.casefold())), 3)):
        tasks.add_task(deliver, state, str(body.email))
    return {"message": ACCEPTED}


def invalid_code():
    return HTTPException(400, "Invalid or expired reset code. Request another code.")


@router.post("/reset-password", responses={
    400: {"description": "The code expired, was already used or is invalid."},
    429: {"description": "Too many attempts. Wait before retrying."},
})
def reset_password(body: ResetPassword, request: Request, response: Response,
                   db: Connection = Depends(get_connection)) -> PasswordChanged:
    """Use the emailed code once. A successful reset ends all sessions for that account."""
    state = request.app.state
    if not state.recovery.allow(("reset", client_host(request)), 30):
        raise HTTPException(429, "Too many attempts. Try again later.")
    code = body.code.get_secret_value().strip()
    ticket = state.recovery.take(code)
    if not ticket:
        raise invalid_code()
    row = db.execute(text("""
        SELECT email, password_hash FROM users WHERE user_id=:uid AND is_active=1
    """), {"uid": ticket.user_id}).mappings().first()
    if not row or row["email"] != ticket.email or not hmac.compare_digest(
        ticket.binding, state.sessions.binding(digest(code), row["password_hash"])
    ):
        raise invalid_code()
    password = body.new_password.get_secret_value()
    try:
        hasher.verify(row["password_hash"], password)
    except VerifyMismatchError:
        pass
    except (InvalidHashError, VerificationError):
        raise invalid_code() from None
    else:
        raise HTTPException(422, "Choose a different password and request a new code.")
    updated = db.execute(text("""
        UPDATE users SET password_hash=:new_hash
        WHERE user_id=:uid AND email=:email AND password_hash=:previous AND is_active=1
    """), {"new_hash": hasher.hash(password), "uid": ticket.user_id, "email": ticket.email,
           "previous": row["password_hash"]})
    if updated.rowcount != 1:
        db.rollback()
        raise invalid_code()
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return PasswordChanged()
