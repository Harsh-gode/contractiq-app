
import pytest

from app.store import repository as repo
from app.domain.enums import RunStatus
from app.domain.models import StageExecution
from app.store.memory import TABLES
from app.playbook.loader import load_playbook
from app.validation.evidence import EvidenceError
from tests.factories import make_bundle, make_provision, seed_reviewable_run, start_run


def test_everything_reads_back_as_saved(store):
    run, bundles = seed_reviewable_run(store)
    assert repo.list_bundles(store, run.id) == list(bundles.values())
    assert repo.get_run(store, run.id).status == RunStatus.AWAITING_REVIEW


def test_altered_quote_is_rejected(store):
    contract, run = start_run(store)
    good = make_provision(contract, run.id, "termination")
    text = good.evidence.text.replace("7 days", "9 days")
    fake = good.model_copy(update={"evidence": good.evidence.model_copy(update={"text": text})})
    with pytest.raises(EvidenceError):
        repo.save_provision(store, fake)


def test_quote_from_another_clause_is_rejected(store):
    contract, run = start_run(store)
    good = make_provision(contract, run.id, "termination")
    moved = good.evidence.model_copy(update={"clause_id": "payment"})
    with pytest.raises(EvidenceError):
        repo.save_provision(store, good.model_copy(update={"evidence": moved}))


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"rule_id": "P-99"}, "does not exist"),
        ({"severity": "LOW"}, "severity must come from the playbook"),
        ({"rule_id": "P-01", "severity": "HIGH"}, "ambiguous"),
        ({"disposition": "NO_ACTION", "verdict": "COMPLIANT"}, "does not follow policy"),
    ],
)
def test_findings_that_break_policy_are_rejected(store, change, message):
    contract, run = start_run(store)
    provision = make_provision(contract, run.id, "termination")
    repo.save_provision(store, provision)
    bundle = make_bundle(provision, "termination")
    bad = bundle.model_copy(update={"finding": bundle.finding.model_copy(update=change)})
    if change.get("disposition"):
        bad = bad.model_copy(update={"checks": []})
    with pytest.raises(repo.IntegrityError, match=message):
        repo.save_bundle(store, bad, load_playbook())
    assert repo.list_bundles(store, run.id) == []


def test_records_are_write_once(store):
    run, _ = seed_reviewable_run(store)
    stage = StageExecution(
        run_id=run.id, stage="extraction", actor="agent:extractor", status="SUCCEEDED",
        input={"clauses": 9}, output={"provisions": 9}, duration_ms=5,
    )
    repo.save_stage(store, stage)
    assert repo.list_stages(store, run.id) == [stage]
    for table in TABLES:
        for record in store.where(table):
            with pytest.raises(repo.IntegrityError, match="write-once"):
                store.add(table, record)
    # Changing a returned record, or the original, never changes the stored one.
    repo.list_stages(store, run.id)[0].input["clauses"] = 0
    stage.output["provisions"] = 0
    [kept] = repo.list_stages(store, run.id)
    assert (kept.input, kept.output) == ({"clauses": 9}, {"provisions": 9})


def test_a_failed_transaction_changes_nothing(store):
    _, run = start_run(store)
    events = repo.list_audit(store, run.id)
    with pytest.raises(RuntimeError), store.transaction():
        repo.set_status(store, run.id, RunStatus.EXTRACTING)
        raise RuntimeError
    assert repo.get_run(store, run.id).status == RunStatus.QUEUED
    assert repo.list_audit(store, run.id) == events


def test_run_cannot_skip_stages(store):
    _, run = start_run(store)
    with pytest.raises(repo.IntegrityError), store.transaction():
        repo.set_status(store, run.id, RunStatus.AWAITING_REVIEW)
    assert repo.get_run(store, run.id).status == RunStatus.QUEUED
