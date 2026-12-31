from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request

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
from app.domain.models import Record, User
from app.store import repository as repo

router = APIRouter(prefix="/api")


def get_token(request: Request) -> str:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


Token = Annotated[str, Depends(get_token)]


def get_user(request: Request, token: Token) -> User:
    return find_user(request.app.state.store, token)


CurrentUser = Annotated[User, Depends(get_user)]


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
