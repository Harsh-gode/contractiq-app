from dataclasses import dataclass
from ipaddress import IPv6Address, ip_address
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request

from app.auth.guests import find_guest, open_guest
from app.auth.service import (
    AuthError,
    LoginRequest,
    SignupRequest,
    check_password,
    close_session,
    find_user,
    log_in,
    open_session,
    sign_up,
)
from app.domain.models import Guest, Record, User
from app.store import repository as repo

router = APIRouter(prefix="/api")


def get_token(request: Request) -> str:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


Token = Annotated[str, Depends(get_token)]


def get_user(request: Request, token: Token) -> User:
    return find_user(request.app.state.store, token)


CurrentUser = Annotated[User, Depends(get_user)]


@dataclass(frozen=True)
class Owner:
    """Whoever owns the contracts of this request: an account, or one guest."""

    id: str
    label: str  # kept with each decision, beside the reviewer name that was typed
    guest: Guest | None = None


def get_owner(request: Request, token: Token) -> Owner:
    state = request.app.state
    if guest := find_guest(state.store, token):
        state.guest_limits.requests.hit(guest.owner_id)
        return Owner(guest.owner_id, "guest", guest)
    try:
        user = find_user(state.store, token)
    except AuthError as exc:
        raise AuthError("This session has ended. Start a new one to continue.") from exc
    return Owner(user.id, user.email)


CurrentOwner = Annotated[Owner, Depends(get_owner)]


def client_address(request: Request) -> str:
    """The visitor's address for rate limits, or "" when there is no trustworthy one.

    Only the configured header is read. X-Forwarded-For can be filled in by the visitor.
    """
    name = request.app.state.settings.client_ip_header
    try:
        address = ip_address(request.headers.get(name, "").strip() if name else "")
    except ValueError:
        return ""
    if isinstance(address, IPv6Address) and not address.ipv4_mapped:
        return str(ip_address(int(address) >> 64 << 64))  # one home or office has a whole /64
    return str(getattr(address, "ipv4_mapped", None) or address)


class GuestSession(Record):
    token: str


@router.post("/guest", status_code=201)
def start_guest(request: Request) -> GuestSession:
    """A new, empty session. It needs nothing from the visitor and is shared with nobody."""
    request.app.state.guest_limits.new_session(client_address(request))
    token, _ = open_guest(request.app.state.store)
    return GuestSession(token=token)


@router.post("/guest/delete", status_code=204)
def delete_guest(request: Request, owner: CurrentOwner) -> None:
    """End this guest session and delete everything in it."""
    if owner.guest is None:
        raise HTTPException(403, "This is an account. Delete it on the account page.")
    repo.delete_guest(request.app.state.store, owner.guest)


class Account(Record):
    name: str
    email: str


class SignedIn(Record):
    token: str
    account: Account


class PasswordRequest(Record):
    password: str


def _signed_in(request: Request, user: User) -> SignedIn:
    token = open_session(request.app.state.store, user)
    return SignedIn(token=token, account=Account(name=user.name, email=user.email))


@router.post("/auth/signup", status_code=201)
def signup(body: SignupRequest, request: Request) -> SignedIn:
    state = request.app.state
    state.signup_limit.hit("all")
    return _signed_in(request, sign_up(state.store, body, state.settings.signup_code))


@router.post("/auth/login")
def login(body: LoginRequest, request: Request) -> SignedIn:
    state = request.app.state
    state.login_limit.check(body.email)
    try:
        user = log_in(state.store, body)
    except AuthError:
        state.login_limit.record(body.email)
        raise
    return _signed_in(request, user)


@router.post("/auth/logout", status_code=204)
def logout(request: Request, token: Token) -> None:
    close_session(request.app.state.store, token)


@router.get("/account")
def account(user: CurrentUser) -> Account:
    return Account(name=user.name, email=user.email)


@router.post("/account/delete", status_code=204)
def delete_account(body: PasswordRequest, request: Request, user: CurrentUser) -> None:
    """Remove the account with every contract and review it owns."""
    state = request.app.state
    state.login_limit.check(user.email)
    if not check_password(body.password, user.password_hash):
        state.login_limit.record(user.email)
        raise HTTPException(403, "The password is not right.")  # still signed in, so not 401
    repo.delete_user(state.store, user.id)
