"""Review state for one server session. Nothing is written to disk; a restart clears it."""

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from copy import deepcopy

from app.domain.models import Record

TABLES = (
    "contracts",
    "runs",
    "stages",
    "provisions",
    "findings",
    "redlines",
    "checks",
    "decisions",
    "audit",
)


class IntegrityError(ValueError):
    pass


class Store:
    """Records by table and ID, in the order they were added. Only runs can change.

    Records are copied on the way in and out, so no caller can alter a stored one.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()  # requests and the review thread share the store
        self._tables: dict[str, dict[str | int, Record]] = {name: {} for name in TABLES}

    def add(self, table: str, record: Record) -> None:
        with self._lock:
            if record.id in self._tables[table]:
                raise IntegrityError(f"{table} is write-once")
            self._tables[table][record.id] = deepcopy(record)

    def replace_run(self, run: Record) -> None:
        with self._lock:
            self._tables["runs"][run.id] = deepcopy(run)

    def get(self, table: str, record_id: str) -> Record | None:
        with self._lock:
            return deepcopy(self._tables[table].get(record_id))

    def where(self, table: str, **fields: str) -> list[Record]:
        with self._lock:
            return [
                deepcopy(r)
                for r in self._tables[table].values()
                if all(getattr(r, name) == value for name, value in fields.items())
            ]

    def next_id(self, table: str) -> int:
        with self._lock:
            return len(self._tables[table]) + 1

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """All or nothing. Other threads wait, so checks and writes stay consistent."""
        with self._lock:
            before = {name: dict(rows) for name, rows in self._tables.items()}
            try:
                yield
            except BaseException:
                self._tables = before
                raise
