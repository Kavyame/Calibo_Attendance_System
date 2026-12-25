"""Email-based account recovery for the single-process academy server."""

from contextlib import contextmanager, ExitStack
from dataclasses import dataclass
from email.message import EmailMessage
import hashlib
import hmac
import logging
import os
import secrets
import smtplib
import socket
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
MAX_CODE_ATTEMPTS = 5
DISCONNECTS = (TimeoutError, ConnectionError, smtplib.SMTPServerDisconnected)
ACCEPTED = "If the account is eligible, a reset code will be sent to its registered email."


class ResetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: EmailStr


class ResetPassword(ResetRequest):
    code: SecretStr = Field(min_length=6, max_length=6, description="Six digits, including leading zeros")
    new_password: AccountPassword
    confirm_password: SecretStr = Field(min_length=1, max_length=256)

    @model_validator(mode="after")
    def matching_passwords(self):
        digits = self.code.get_secret_value()
        if not digits.isascii() or not digits.isdigit():
            raise ValueError("Enter the six digits from the email.")
        if self.new_password != self.confirm_password:
            raise ValueError("New password and confirmation must match.")
        return self


@dataclass
class Ticket:
    user_id: int
    email: str
    binding: str
    expires: float
    attempts_left: int = MAX_CODE_ATTEMPTS


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def code_binding(sessions, account, code):
    # The keyed digest ties the code to one account and its current password.
    return sessions.binding(f"reset:{account['user_id']}:{code}", account["password_hash"])


class Recovery:
    """Only digests are retained. Tickets and throttles expire on restart."""

    def __init__(self):
        self.lock = Lock()
        self.tickets = {}
        self.sending = set()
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
        uid = account["user_id"]
        with self.lock:
            now = monotonic()
            self.tickets = {k: v for k, v in self.tickets.items() if v.expires > now}
            previous = self.tickets.get(uid)
            if uid in self.sending or (not previous and len(self.tickets) >= 4096):
                return None, None, None
            while True:
                code = f"{secrets.randbelow(1_000_000):06d}"
                binding = code_binding(sessions, account, code)
                if not previous or not hmac.compare_digest(previous.binding, binding):
                    break
            ticket = Ticket(uid, account["email"], binding, now + TTL)
            self.sending.add(uid)
            self.tickets[uid] = ticket
            return code, ticket, previous

    def _reject_attempt(self, ticket):
        """Caller holds the lock. Return whether another attempt is allowed."""
        ticket.attempts_left -= 1
        if ticket.attempts_left == 0:
            del self.tickets[ticket.user_id]
            return False
        return True

    def finish_delivery(self, ticket, previous, failed):
        # Roll back a definite rejection only while this attempt is still active.
        # Never revive a ticket after a successful reset or exhausted guesses.
        with self.lock:
            uid = ticket.user_id
            self.sending.discard(uid)
            if failed and self.tickets.get(uid) is ticket:
                del self.tickets[uid]
                if previous and previous.expires > monotonic() and previous.email == ticket.email:
                    self.tickets[uid] = previous

    def verify(self, sessions, account, code):
        uid = account["user_id"]
        binding = code_binding(sessions, account, code)
        with self.lock:
            ticket = self.tickets.get(uid)
            if not ticket:
                return None
            if ticket.expires <= monotonic() or ticket.email != account["email"]:
                del self.tickets[uid]
                return None
            if not hmac.compare_digest(ticket.binding, binding):
                self._reject_attempt(ticket)
                return None
            return ticket

    def finish_check(self, ticket, *, password_changed):
        # Password verification runs outside the lock. Recheck identity so that
        # two concurrent submissions cannot both use one code.
        with self.lock:
            if self.tickets.get(ticket.user_id) is not ticket or ticket.expires <= monotonic():
                return False
            if not password_changed:
                return self._reject_attempt(ticket)
            del self.tickets[ticket.user_id]
            return True


def configured():
    return all(os.getenv(name) for name in
               ("RECOVERY_SMTP_HOST", "RECOVERY_SMTP_USER", "RECOVERY_SMTP_PASSWORD", "RECOVERY_FROM"))


def failure_reason(exc):
    """Return safe diagnostics without provider text, addresses or credentials."""
    if isinstance(exc, SQLAlchemyError):
        return "Database lookup failed."
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return f"SMTP login rejected ({exc.smtp_code}). Check the sender account and app password."
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return "SMTP refused the recipient."
    if isinstance(exc, smtplib.SMTPResponseException):
        return f"{type(exc).__name__} (SMTP {exc.smtp_code})."
    if isinstance(exc, ssl.SSLError):
        return "TLS verification or handshake failed. Check system time and certificate trust."
    if isinstance(exc, socket.gaierror):
        return "SMTP host name could not be resolved."
    if isinstance(exc, PermissionError):
        return "SMTP network access denied."
    if isinstance(exc, TimeoutError):
        return "SMTP connection timed out."
    if isinstance(exc, smtplib.SMTPNotSupportedError):
        return "The SMTP server does not support the required TLS or login method."
    return type(exc).__name__


@contextmanager
def smtp_connection():
    """A disconnect before submission can be retried without duplicating mail."""
    host = os.environ["RECOVERY_SMTP_HOST"]
    tls = ssl.create_default_context()
    with ExitStack() as stack:
        try:
            mail = stack.enter_context(smtplib.SMTP_SSL(host, port=465, timeout=10, context=tls))
            port = 465
            mail.login(os.environ["RECOVERY_SMTP_USER"], os.environ["RECOVERY_SMTP_PASSWORD"])
        except DISCONNECTS as exc:
            if host.lower() != "smtp.gmail.com":
                raise
            stack.close()
            log.warning("Gmail port 465 unavailable (%s). Trying STARTTLS on 587.", type(exc).__name__)
            mail = stack.enter_context(smtplib.SMTP(host, port=587, timeout=10))
            mail.starttls(context=tls)
            port = 587
            mail.login(os.environ["RECOVERY_SMTP_USER"], os.environ["RECOVERY_SMTP_PASSWORD"])
        yield mail, port


def send_code(mail, recipient, code):
    """Deliver only to the address read from the account."""
    msg = EmailMessage()
    msg["From"] = os.environ["RECOVERY_FROM"]
    msg["To"] = recipient
    msg["Subject"] = "Calibo Attendance password reset"
    msg.set_content(
        f"Your Calibo Attendance reset code is\n\n{code}\n\n"
        "Use this six-digit code within 15 minutes. Only the latest code works.\n"
        "If you did not request a reset, ignore this email. Do not share the code."
    )
    mail.send_message(msg)


def deliver(state, address):
    # Do the account lookup and mail delivery after the public response.
    ticket = previous = None
    failed = True
    stage = "account lookup"
    try:
        with state.engine.connect() as db:
            account = db.execute(text("""
                SELECT user_id, email, password_hash FROM users WHERE email=:email AND is_active=1
            """), {"email": address}).mappings().first()
        if not account or not state.recovery.allow(("account", account["user_id"]), 3):
            return
        stage = "SMTP connection or login"
        with smtp_connection() as (mail, port):
            # The relay may need longer to acknowledge a message than to connect.
            mail.sock.settimeout(60)
            code, ticket, previous = state.recovery.issue(state.sessions, account)
            if not ticket:
                return
            stage = "SMTP submission"
            try:
                send_code(mail, account["email"], code)
            except DISCONNECTS:
                # The relay may have accepted DATA before its reply was lost.
                # Keep this single-use code and never repeat the submission.
                failed = False
                log.warning("SMTP disconnected during submission on port %s. Delivery unconfirmed. "
                            "If the new email arrived, its code is still usable.", port)
                return
            failed = False
            stage = "SMTP close"
            logging.getLogger("uvicorn.error").info("SMTP accepted the reset email.")
    except (SQLAlchemyError, OSError, ValueError, KeyError) as exc:
        log.warning("Password recovery: %s failed. %s", stage, failure_reason(exc))
    finally:
        if ticket:
            state.recovery.finish_delivery(ticket, previous, failed)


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
    return HTTPException(400, "Check your email and latest six-digit code, or request a new code.")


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
    row = db.execute(text("""
        SELECT user_id, email, password_hash FROM users WHERE email=:email AND is_active=1
    """), {"email": str(body.email)}).mappings().first()
    ticket = state.recovery.verify(state.sessions, row, body.code.get_secret_value()) if row else None
    if not ticket:
        raise invalid_code()
    password = body.new_password.get_secret_value()
    try:
        hasher.verify(row["password_hash"], password)
    except VerifyMismatchError:
        pass
    except (InvalidHashError, VerificationError):
        raise invalid_code() from None
    else:
        if not state.recovery.finish_check(ticket, password_changed=False):
            raise invalid_code()
        raise HTTPException(422, "Choose a different password. You can use the same reset code.")
    if not state.recovery.finish_check(ticket, password_changed=True):
        raise invalid_code()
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
