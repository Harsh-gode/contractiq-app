"""Accounts and sessions. Passwords are stored only as salted scrypt hashes, and sessions only as
hashes of their tokens, so a copy of the database lets nobody sign in."""

import base64
import hashlib
import hmac
import re
import secrets
import threading
from datetime import timedelta
from typing import Annotated

from pydantic import AfterValidator, Field, StringConstraints

from app.domain.models import Record, Reviewer, Session, User, now
from app.store.memory import Store

SESSION = timedelta(days=7)
SCRYPT = {"n": 2**15, "r": 8, "p": 3, "maxmem": 64 * 2**20}  # an OWASP-recommended setting
_hashing = threading.Semaphore(2)  # each hash takes 32 MB, so many at once could exhaust memory


class AuthError(Exception):
    """Not signed in, or wrong details."""


class SignupError(ValueError):
    """The message is shown to the user."""


def _email(value: str) -> str:
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value):
        raise ValueError("enter a valid email address")
    return value


Email = Annotated[
    str,
    StringConstraints(strip_whitespace=True, to_lower=True, max_length=254),
    AfterValidator(_email),
]


class LoginRequest(Record):
    email: Email
    password: str = Field(max_length=128)


class SignupRequest(Record):
    name: Annotated[Reviewer, Field(max_length=80)]
    email: Email
    password: str = Field(min_length=10, max_length=128)
    code: str = Field(default="", max_length=128)


def _hash(password: str, salt: bytes) -> bytes:
    with _hashing:
        return hashlib.scrypt(password.encode(), salt=salt, **SCRYPT)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return ".".join(base64.b64encode(part).decode() for part in (salt, _hash(password, salt)))


def check_password(password: str, stored: str) -> bool:
    salt, expected = (base64.b64decode(part) for part in stored.split("."))
    return hmac.compare_digest(_hash(password, salt), expected)


def sign_up(store: Store, request: SignupRequest, required_code: str) -> User:
    if required_code and not hmac.compare_digest(request.code.encode(), required_code.encode()):
        raise SignupError("That invitation code is not valid.")
    if store.where("users", email=request.email):
        raise SignupError("An account with this email already exists. Sign in instead.")
    user = User(
        email=request.email, name=request.name, password_hash=hash_password(request.password)
    )
    with store.transaction():  # check again: hashing takes long enough for a second request
        if store.where("users", email=request.email):
            raise SignupError("An account with this email already exists. Sign in instead.")
        store.add("users", user)
    return user


def log_in(store: Store, request: LoginRequest) -> User:
    user = next(iter(store.where("users", email=request.email)), None)
    if user is None:
        _hash(request.password, b"no such account.")  # take as long as for a real account
    if user is None or not check_password(request.password, user.password_hash):
        raise AuthError("The email or password is not right.")
    return user


def _token_id(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def open_session(store: Store, user: User) -> str:
    token = secrets.token_urlsafe(32)
    store.add("sessions", Session(id=_token_id(token), user_id=user.id, expires_at=now() + SESSION))
    return token


def find_user(store: Store, token: str) -> User:
    session = store.get("sessions", _token_id(token)) if token else None
    user = store.get("users", session.user_id) if session and session.expires_at > now() else None
    if user is None:
        raise AuthError("Sign in to continue.")
    return user


def close_session(store: Store, token: str) -> None:
    store.remove("sessions", [_token_id(token)])
