"""Test clients that are signed in, without the cost of hashing a password each time."""

from contextlib import contextmanager

from fastapi.testclient import TestClient

from app.auth.service import open_session
from app.domain.models import User

TESTER = User(id="tester", email="tester@example.com", name="Asha", password_hash="unused.unused")


def headers_for(app, user: User) -> dict[str, str]:
    store = app.state.store
    if store.get("users", user.id) is None:
        store.add("users", user)
    return {"Authorization": f"Bearer {open_session(store, user)}"}


@contextmanager
def signed_in(app, user: User = TESTER, **options):
    with TestClient(app, **options) as client:
        client.headers.update(headers_for(app, user))
        yield client
