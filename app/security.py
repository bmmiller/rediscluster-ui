"""Password hashing (Argon2id), secret encryption (Fernet), sessions (JWT cookie), RBAC."""
import base64
import hashlib
import logging
import re
import threading
import time
from datetime import datetime, timedelta, timezone

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from cryptography.fernet import Fernet, InvalidToken
from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from .config import settings
from .db import User, get_db

COOKIE_NAME = "rcm_session"
# Endpoints a user may still call while an admin-set password must be changed.
PASSWORD_CHANGE_ALLOWED = {("GET", "/api/me"), ("PATCH", "/api/me"), ("POST", "/api/me/password"),
                           ("POST", "/api/auth/logout")}
ROLES = ("viewer", "operator", "admin")

# Argon2id, OWASP-recommended parameters (64 MiB memory, 3 iterations, 4 lanes).
_ph = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=4, hash_len=32, salt_len=16)
# Used to keep login timing constant when the username does not exist.
_DUMMY_HASH = _ph.hash("timing-equaliser-not-a-real-password")


def hash_password(pw: str) -> str:
    return _ph.hash(pw)


def verify_password(pw_hash: str, pw: str) -> bool:
    try:
        return _ph.verify(pw_hash, pw)
    except (VerificationError, InvalidHashError):
        return False


def needs_rehash(pw_hash: str) -> bool:
    try:
        return _ph.check_needs_rehash(pw_hash)
    except InvalidHashError:
        return True


def password_problems(pw: str, username: str = "") -> list[str]:
    problems = []
    if len(pw) < settings.MIN_PASSWORD_LENGTH:
        problems.append(f"must be at least {settings.MIN_PASSWORD_LENGTH} characters")
    classes = sum(bool(re.search(p, pw)) for p in (r"[a-z]", r"[A-Z]", r"\d", r"[^A-Za-z0-9]"))
    if classes < 3:
        problems.append("must use at least 3 of: lowercase, uppercase, digit, symbol")
    if username and username.lower() in pw.lower():
        problems.append("must not contain the username")
    if len(pw) > 256:
        problems.append("must be at most 256 characters")
    return problems


def check_password_policy(pw: str, username: str = "") -> None:
    problems = password_problems(pw, username)
    if problems:
        raise HTTPException(400, "Password " + "; ".join(problems))


# ---------- encryption of stored secrets ----------
def _fernet() -> Fernet:
    if settings.ENCRYPTION_KEY:
        key = settings.ENCRYPTION_KEY.encode()
        try:
            return Fernet(key)
        except ValueError:
            pass  # not a raw Fernet key: derive one from it
        raw = hashlib.sha256(key).digest()
    else:
        raw = hashlib.sha256(b"rcm-enc:" + settings.SECRET_KEY.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(raw))


def encrypt(value: str | None) -> str | None:
    if value is None or value == "":
        return value
    return _fernet().encrypt(value.encode()).decode()


def decrypt(value: str | None) -> str | None:
    if not value:
        return value
    try:
        return _fernet().decrypt(value.encode()).decode()
    except InvalidToken as e:
        raise RuntimeError(
            "Cannot decrypt stored secret: ENCRYPTION_KEY/SECRET_KEY changed?"
        ) from e


# ---------- sessions ----------
def _signing_key() -> bytes:
    """HS256 key: SHA-256 of SECRET_KEY, so it is always 32 bytes (RFC 7518 §3.2)."""
    return hashlib.sha256(b"rcm-session:" + settings.SECRET_KEY.encode()).digest()


def create_session_token(user: User) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user.id),
        "ver": user.token_version,
        "iat": now,
        "exp": now + timedelta(hours=settings.SESSION_HOURS),
    }
    return jwt.encode(payload, _signing_key(), algorithm="HS256")


def set_session_cookie(response, token: str, request=None) -> None:
    """Secure cookie when COOKIE_SECURE is set, or automatically when the request came over HTTPS."""
    https = request is not None and request.url.scheme == "https"
    if settings.COOKIE_SECURE and request is not None and not https:
        logging.getLogger("rcm").warning(
            "Sign-in over plain HTTP with COOKIE_SECURE=true: browsers drop the Secure session cookie, so the "
            "next request gets 401. Use HTTPS, or set COOKIE_SECURE=false.")
    response.set_cookie(
        COOKIE_NAME, token, httponly=True, secure=settings.COOKIE_SECURE or https,
        samesite="strict", max_age=settings.SESSION_HOURS * 3600, path="/",
    )


def user_from_token(token: str | None, db: Session) -> User | None:
    if not token:
        return None
    try:
        data = jwt.decode(token, _signing_key(), algorithms=["HS256"],
                          options={"require": ["exp", "iat", "sub"]})
    except jwt.PyJWTError:
        return None
    user = db.get(User, int(data.get("sub", 0)))
    if not user or not user.is_active or user.token_version != data.get("ver"):
        return None
    return user


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    user = user_from_token(request.cookies.get(COOKIE_NAME), db)
    if not user:
        raise HTTPException(401, "Not authenticated")
    # CSRF defence in depth (cookie is also SameSite=Strict): state-changing
    # requests must carry a custom header, which cross-site forms cannot set.
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        if request.headers.get("x-requested-with") != "rcm":
            raise HTTPException(403, "Missing CSRF header")
    if user.must_change_password and (request.method, request.url.path) not in PASSWORD_CHANGE_ALLOWED:
        raise HTTPException(403, "You must change your password before continuing")
    return user


def require_role(min_role: str):
    def dep(user: User = Depends(current_user)) -> User:
        if ROLES.index(user.role) < ROLES.index(min_role):
            raise HTTPException(403, f"Requires role '{min_role}'")
        return user
    return dep


# ---------- login throttling ----------
class LoginThrottle:
    """Per-(ip, username) failure counter with lockout. In-memory, per process."""

    def __init__(self, max_failures=5, window=300, lockout=300):
        self.max_failures, self.window, self.lockout = max_failures, window, lockout
        self._fails: dict[str, list[float]] = {}
        self._locked: dict[str, float] = {}
        self._lock = threading.Lock()

    def check(self, key: str) -> None:
        with self._lock:
            until = self._locked.get(key, 0)
            if until > time.time():
                raise HTTPException(429, f"Too many failed logins. Try again in {int(until - time.time())}s")

    def fail(self, key: str) -> None:
        now = time.time()
        with self._lock:
            fails = [t for t in self._fails.get(key, []) if now - t < self.window] + [now]
            self._fails[key] = fails
            if len(fails) >= self.max_failures:
                self._locked[key] = now + self.lockout
                self._fails.pop(key, None)

    def success(self, key: str) -> None:
        with self._lock:
            self._fails.pop(key, None)
            self._locked.pop(key, None)


throttle = LoginThrottle()


def dummy_verify(pw: str) -> None:
    verify_password(_DUMMY_HASH, pw)
