"""All records, held in memory and written through to one SQLite file.

Reads never touch the disk. A change is in the file before the transaction returns, so a restart
loses nothing that a user was told is saved. Without a path nothing is written at all.
"""

import os
import sqlite3
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path

from app.domain import models as m

TABLES: dict[str, type[m.Record]] = {
    "users": m.User,
    "sessions": m.Session,
    "guests": m.Guest,
    "usage": m.Usage,
    "contracts": m.ContractDocument,
    "runs": m.Run,
    "answers": m.SavedAnswer,
    "stages": m.StageExecution,
    "provisions": m.Provision,
    "findings": m.Finding,
    "redlines": m.Redline,
    "checks": m.ValidationCheck,
    "decisions": m.ReviewDecision,
    "audit": m.AuditEvent,
}


class IntegrityError(ValueError):
    pass


class Store:
    """Records by table and ID, in the order they were added. Only runs and guests can change.

    Records are copied on the way in and out, so no caller can alter a stored one.
    One process at a time may use a file, because each keeps its own copy in memory.
    """

    def __init__(self, path: Path | None = None) -> None:
        self._lock = threading.RLock()  # requests and the review thread share the store
        self._tables: dict[str, dict[str | int, m.Record]] = {name: {} for name in TABLES}
        self._depth = 0
        self._writes: list[tuple[str, tuple]] = []  # for the file, when the transaction ends
        self._db = _open(path) if path else None
        if self._db:
            for name, body in self._db.execute("SELECT name, body FROM records ORDER BY seq"):
                if name in TABLES:
                    record = TABLES[name].model_validate_json(body)
                    self._tables[name][record.id] = record

    def close(self) -> None:
        """A review that is still stopping can go on using the memory. The file stays as it is."""
        with self._lock:
            if self._db:
                self._db.close()
                self._db = None

    def add(self, table: str, record: m.Record) -> None:
        with self.transaction():
            if record.id in self._tables[table]:
                raise IntegrityError(f"{table} is write-once")
            self._tables[table][record.id] = deepcopy(record)
            self._write(
                "INSERT INTO records (name, id, body) VALUES (?, ?, ?)",
                table, str(record.id), record.model_dump_json(),
            )

    def replace_run(self, run: m.Run) -> None:
        self.replace("runs", run)

    def replace(self, table: str, record: m.Run | m.Guest) -> None:
        if table not in ("runs", "guests"):
            raise IntegrityError(f"{table} is write-once")
        with self.transaction():
            self._tables[table][record.id] = deepcopy(record)
            self._write(
                "UPDATE records SET body = ? WHERE name = ? AND id = ?",
                record.model_dump_json(), table, record.id,
            )

    def remove(self, table: str, ids: Iterable[str | int]) -> None:
        with self.transaction():
            for record_id in ids:
                if self._tables[table].pop(record_id, None) is not None:
                    self._write(
                        "DELETE FROM records WHERE name = ? AND id = ?", table, str(record_id)
                    )

    def get(self, table: str, record_id: str) -> m.Record | None:
        with self._lock:
            return deepcopy(self._tables[table].get(record_id))

    def where(self, table: str, **fields: str) -> list[m.Record]:
        with self._lock:
            return [
                deepcopy(r)
                for r in self._tables[table].values()
                if all(getattr(r, name) == value for name, value in fields.items())
            ]

    def next_id(self, table: str) -> int:
        with self._lock:
            return max(self._tables[table], default=0) + 1

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """All or nothing. Other threads wait, so checks and writes stay consistent."""
        with self._lock:
            before = {name: dict(rows) for name, rows in self._tables.items()}
            pending = len(self._writes)
            self._depth += 1
            try:
                yield
                if self._depth == 1:
                    self._save()
            except BaseException:
                self._tables = before
                del self._writes[pending:]
                raise
            finally:
                self._depth -= 1

    def _write(self, sql: str, *values: str) -> None:
        if self._db:
            self._writes.append((sql, values))

    def _save(self) -> None:
        if not self._writes or not self._db:
            self._writes.clear()
            return
        with self._db:  # commits, or rolls the file back
            for sql, values in self._writes:
                self._db.execute(sql, values)
        self._writes.clear()


def _open(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Contracts are confidential, so only this user may read the file.
    os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
    db = sqlite3.connect(path, timeout=2, check_same_thread=False)
    try:
        db.execute("PRAGMA locking_mode = EXCLUSIVE")
        db.execute("PRAGMA secure_delete = ON")  # overwrite deleted text rather than leave it
        with db:
            db.execute("BEGIN EXCLUSIVE")
            db.execute(
                "CREATE TABLE IF NOT EXISTS records (seq INTEGER PRIMARY KEY AUTOINCREMENT, "
                "name TEXT NOT NULL, id TEXT NOT NULL, body TEXT NOT NULL, UNIQUE (name, id))"
            )
    except sqlite3.OperationalError as exc:
        db.close()
        raise RuntimeError(
            f"The database {path} cannot be opened. Another copy of the server may be using it."
        ) from exc
    return db
