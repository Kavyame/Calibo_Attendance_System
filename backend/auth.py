"""Login and authorization for the single-process development server."""

import hmac
import secrets
import time
from threading import Lock

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from jose import JWTError, jwt
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from sqlalchemy import Connection, text

from .admin_models import AccountPassword
from .database import get_connection

router = APIRouter(prefix="/auth", tags=["Authentication"])
bearer = OAuth2PasswordBearer(tokenUrl="auth/login")
hasher = PasswordHasher()
SESSION_SECONDS = 30 * 60


class User(BaseModel):
    user_id: int
    full_name: str
    email: str
    user_role: str


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int = SESSION_SECONDS


class PasswordChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: SecretStr = Field(min_length=1)
    new_password: AccountPassword
    confirm_password: SecretStr = Field(min_length=1, max_length=256)

    @model_validator(mode="after")
    def check_new_password(self):
        if self.new_password != self.confirm_password:
            raise ValueError("New password and confirmation must match.")
        if self.new_password == self.current_password:
            raise ValueError("Choose a different password.")
        return self


class PasswordChanged(BaseModel):
    message: str = "Password changed. Sign in again."
    sign_in_required: bool = True


def unauthorized():
    return HTTPException(401, "Sign in with a valid account.", headers={"WWW-Authenticate": "Bearer"})


class Sessions:
    """Rotate the signing key on restart. Logout revokes only the current login."""

    def __init__(self):
        self.key = secrets.token_urlsafe(48)
        self.binding_key = secrets.token_bytes(32)
        self.dummy_hash = hasher.hash(secrets.token_urlsafe(32))
        self.revoked = {}
        self.lock = Lock()

    def binding(self, token_id: str, password_hash: str) -> str:
        # Changing the stored hash invalidates every earlier login for this account,
        # including after a local operator reset. Never put the stored hash in a JWT.
        data = (token_id + ":" + password_hash).encode("utf-8")
        return hmac.digest(self.binding_key, data, "sha256").hex()

    def issue(self, user: User, password_hash: str) -> Token:
        claims = {
            "sub": str(user.user_id),
            "role": user.user_role,
            "jti": secrets.token_urlsafe(24),
            "exp": int(time.time()) + SESSION_SECONDS,
        }
        claims["binding"] = self.binding(claims["jti"], password_hash)
        return Token(access_token=jwt.encode(claims, self.key, algorithm="HS256"))

    def verify(self, token: str) -> dict:
        try:
            claims = jwt.decode(
                token, self.key, algorithms=["HS256"],
                options={"require_exp": True, "require_sub": True, "require_jti": True},
            )
        except JWTError:
            raise unauthorized() from None
        with self.lock:
            if claims["jti"] in self.revoked or claims["exp"] <= time.time():
                raise unauthorized()
        return claims

    def revoke(self, claims: dict):
        with self.lock:
            now = time.time()
            self.revoked = {key: exp for key, exp in self.revoked.items() if exp > now}
            self.revoked[claims["jti"]] = claims["exp"]


@router.post("/login", response_model=Token)
def login(request: Request, response: Response,
          form: OAuth2PasswordRequestForm = Depends(),
          db: Connection = Depends(get_connection)):
    """Enter your academy email in the username field."""
    row = db.execute(text("""
        SELECT user_id, full_name, email, user_role, is_active, password_hash
        FROM users WHERE email = :email
    """), {"email": form.username.strip()}).mappings().first()
    sessions = request.app.state.sessions
    try:
        hasher.verify(row["password_hash"] if row else sessions.dummy_hash, form.password)
    except (InvalidHashError, VerificationError):
        raise unauthorized() from None
    if not row or not row["is_active"]:
        raise unauthorized()
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return sessions.issue(User.model_validate(row), row["password_hash"])


def authenticated_account(request: Request, token: str = Depends(bearer),
                          db: Connection = Depends(get_connection)):
    sessions = request.app.state.sessions
    claims = sessions.verify(token)
    row = db.execute(text("""
        SELECT user_id, full_name, email, user_role, password_hash
        FROM users WHERE user_id = :uid AND is_active = 1
    """), {"uid": int(claims["sub"])}).mappings().first()
    if not row or row["user_role"] != claims.get("role"):
        raise unauthorized()
    expected = sessions.binding(claims["jti"], row["password_hash"])
    if not hmac.compare_digest(expected, claims.get("binding", "")):
        raise unauthorized()
    request.state.claims = claims
    return row


def current_user(row=Depends(authenticated_account)) -> User:
    return User.model_validate(row)


def require_roles(*roles: str):
    def check(user: User = Depends(current_user)) -> User:
        if user.user_role not in roles:
            raise HTTPException(403, "Your role cannot access this resource.")
        return user
    return check


@router.get("/me")
def profile(user: User = Depends(current_user)) -> User:
    return user


@router.post("/change-password", responses={
    401: {"description": "Sign in with an active account."},
    403: {"description": "Current password is incorrect."},
    409: {"description": "Account changed during the request."},
})
def change_password(body: PasswordChange, response: Response,
                    account=Depends(authenticated_account),
                    db: Connection = Depends(get_connection)) -> PasswordChanged:
    """Change your own password (12–256 characters). All your sessions will end."""
    previous = account["password_hash"]
    try:
        hasher.verify(previous, body.current_password.get_secret_value())
    except (InvalidHashError, VerificationError):
        raise HTTPException(403, "Current password is incorrect.") from None

    # Only replace the credential we just verified. A concurrent password change
    # or account deactivation must win over this stale request.
    updated = db.execute(text("""
        UPDATE users SET password_hash=:replacement
        WHERE user_id=:uid AND is_active=1 AND password_hash=:previous
    """), {"replacement": hasher.hash(body.new_password.get_secret_value()),
           "uid": account["user_id"], "previous": previous})
    if updated.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "Account changed. Sign in again.")
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return PasswordChanged()


@router.post("/logout", status_code=204)
def logout(request: Request, user: User = Depends(current_user)):
    request.app.state.sessions.revoke(request.state.claims)
    return Response(status_code=204)
