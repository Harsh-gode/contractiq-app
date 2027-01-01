"""Guests: visitors who use ContractIQ without an account.

Each one gets a random token, of which only a hash is stored, and an owner ID of their own. Their
contracts belong to that ID, so the rules that separate accounts also separate guests.
"""

import secrets
from datetime import datetime, timedelta

from app.auth.service import token_id
from app.domain.models import Guest, now
from app.store.memory import Store

IDLE = timedelta(hours=24)
LONGEST = timedelta(days=7)
TOUCH = timedelta(minutes=5)  # how exactly use is recorded, so that not every request is a write
MAX_CONTRACTS = 10


def expires_at(guest: Guest) -> datetime:
    return min(guest.seen_at + IDLE, guest.created_at + LONGEST)


def open_guest(store: Store) -> tuple[str, Guest]:
    token = secrets.token_urlsafe(32)
    guest = Guest(id=token_id(token))
    store.add("guests", guest)
    return token, guest


def find_guest(store: Store, token: str) -> Guest | None:
    """The guest this token belongs to, unless the session has ended."""
    guest = store.get("guests", token_id(token)) if token else None
    if guest is None or expires_at(guest) <= now():
        return None
    if now() - guest.seen_at < TOUCH:
        return guest
    with store.transaction():
        current = store.get("guests", guest.id)
        if current is None:  # deleted in the meantime
            return None
        current = current.model_copy(update={"seen_at": now()})
        store.replace("guests", current)
    return current


def add_run(store: Store, guest: Guest, run_id: str) -> None:
    """Count a review towards the guest's daily limit, even if its contract is deleted later."""
    current = store.get("guests", guest.id)
    store.replace("guests", current.model_copy(update={"run_ids": [*current.run_ids, run_id]}))


def count_runs_since(store: Store, guest: Guest, moment: datetime) -> int:
    """A review that failed through nobody's fault has lost its usage record, so it is not counted."""
    current = store.get("guests", guest.id)
    used = (store.get("usage", run_id) for run_id in current.run_ids)
    return sum(use is not None and use.at >= moment for use in used)
