"""Accounts and reviews survive a restart, and a review that was cut off can carry on."""

import os
import sqlite3
import stat

import pytest

from app.api.routes import SAMPLE
from app.core.config import Settings
from app.core.observability import Tracer
from app.domain.models import Run, Usage
from app.ingestion.parser import parse_contract
from app.llm.base import LLMUnavailable
from app.main import create_app
from app.pipeline.runner import ReviewRunner
from app.playbook.loader import load_playbook
from app.store import repository as repo
from app.store.memory import TABLES, Store
from tests.clients import signed_in
from tests.factories import seed_reviewable_run
from tests.scripted_model import ScriptedLLM


@pytest.fixture
def path(tmp_path):
    return tmp_path / "data" / "test.db"


def test_every_record_is_the_same_after_a_restart(path):
    store = Store(path)
    run, _ = seed_reviewable_run(store)
    with signed_in(create_app(Settings(), store=store)):  # adds an account, then closes the store
        before = {t: store.where(t) for t in TABLES}
    again = Store(path)
    assert {t: again.where(t) for t in TABLES} == before
    assert repo.get_run(again, run.id).status == "AWAITING_REVIEW"
    assert again.next_id("audit") == store.next_id("audit")
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_a_failed_transaction_leaves_the_file_unchanged(path):
    store = Store(path)
    with pytest.raises(RuntimeError), store.transaction():
        store.add("usage", Usage(id="a"))
        raise RuntimeError
    with store.transaction():
        store.add("usage", Usage(id="b"))
        with pytest.raises(RuntimeError), store.transaction():
            store.add("usage", Usage(id="c"))
            raise RuntimeError
    store.close()
    assert [u.id for u in Store(path).where("usage")] == ["b"]


def test_a_full_disk_does_not_leave_memory_ahead_of_the_file(path):
    store = Store(path)

    class Full:
        def __enter__(self):
            raise sqlite3.OperationalError("database or disk is full")

        def __exit__(self, *_):
            return False

    real, store._db = store._db, Full()
    with pytest.raises(sqlite3.OperationalError):
        store.add("usage", Usage(id="a"))
    store._db = real
    assert store.where("usage") == []
    store.add("usage", Usage(id="a"))
    store.close()
    assert len(Store(path).where("usage")) == 1


def test_two_servers_cannot_share_one_file(path):
    first = Store(path)
    with pytest.raises(RuntimeError, match="Another copy"):
        Store(path)
    first.close()
    Store(path).close()


def test_deleted_contract_text_is_gone_from_the_file(path):
    store = Store(path)
    contract = parse_contract(SAMPLE.name, SAMPLE.read_bytes())
    repo.save_contract(store, contract)
    assert b"Meridian" in path.read_bytes()
    repo.delete_contract(store, contract.id)
    store.close()
    assert b"Meridian" not in path.read_bytes()


def test_a_review_cut_off_by_a_crash_resumes_from_its_saved_answers(path):
    def stop(*_):
        raise LLMUnavailable("Groq is limiting requests.", "rate_limited")

    store = Store(path)
    contract = parse_contract(SAMPLE.name, SAMPLE.read_bytes()).model_copy(
        update={"owner_id": "tester"}
    )
    repo.save_contract(store, contract)
    run = Run(contract_id=contract.id, playbook_version=load_playbook().version)
    repo.create_run(store, run)
    runner = ReviewRunner(Settings(), store, ScriptedLLM(redliner=stop), Tracer())
    runner._fail = lambda *_, **__: None  # the process dies before it can record a failure
    runner.execute(run.id)
    assert repo.get_run(store, run.id).status == "REDLINING"
    store.close()

    llm = ScriptedLLM()
    with signed_in(create_app(Settings(database=path), llm)) as client:
        found = client.get(f"/api/runs/{run.id}").json()
        assert (found["status"], found["error_code"], found["retryable"]) == ("FAILED", "interrupted", True)
        again = client.post(f"/api/contracts/{contract.id}/runs").json()["id"]
        while client.get(f"/api/runs/{again}").json()["status"] not in ("AWAITING_REVIEW", "FAILED"):
            pass
        assert client.get(f"/api/runs/{again}").json()["status"] == "AWAITING_REVIEW"
        assert {agent for agent, _ in llm.requests} == {"redliner", "validator", "redline_validator"}
        assert client.app.state.store.where("answers") == []  # not needed once a review is done
