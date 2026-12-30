import pytest
from fastapi.testclient import TestClient

from app.store import repository as repo
from app.domain.enums import EscalationReason
from app.domain.models import DecisionRequest
from app.core.config import Settings
from app.main import create_app
from app.playbook.loader import load_playbook
from app.review.service import DecisionError, record_decision
from tests.factories import (
    CASES,
    advance_to_review,
    make_bundle,
    make_provision,
    seed_reviewable_run,
    start_run,
)


@pytest.fixture
def review(store):
    run, bundles = seed_reviewable_run(store)
    with TestClient(create_app(Settings(), store=store)) as client:

        def decide(name, action, **fields):
            body = {"reviewer": "Asha", "action": action, **fields}
            return client.post(f"/api/findings/{bundles[name].finding.id}/decisions", json=body)

        yield client, run, bundles, decide


def test_nothing_is_approved_before_a_human_acts(review):
    client, run, _, _ = review
    views = client.get(f"/api/runs/{run.id}/findings").json()
    assert len(views) == len(CASES)
    assert all(v["decisions"] == [] for v in views)
    response = client.post(f"/api/runs/{run.id}/complete", json={"reviewer": "Asha"})
    assert response.status_code == 409


def test_full_review_is_tracked_and_audited(review):
    client, run, bundles, decide = review
    approve = {n: {"redline_id": bundles[n].redlines[0].id} for n in CASES if CASES[n].fix}

    first = decide("termination", "REJECT", reason="Business accepts 7 days")
    second = decide("termination", "APPROVE", **approve["termination"])
    assert (first.status_code, second.status_code) == (201, 201)
    assert second.json()["final_text"] == CASES["termination"].fix
    for name in ("renewal", "data", "payment"):
        assert decide(name, "APPROVE", **approve[name]).status_code == 201
    assert decide("indemnity", "REJECT", reason="Handled in a side letter").status_code == 201
    law = decide("law", "EDIT", final_text="The law of Delaware applies.", reason="Legal's choice")
    assert law.status_code == 201
    liability = decide(
        "liability", "APPROVE", selected_reading_id="FLOOR", reason="Rule owner confirmed",
        **approve["liability"],
    )
    assert liability.status_code == 201
    for name in ("confidentiality", "general"):
        assert decide(name, "ACKNOWLEDGE").status_code == 201

    done = client.post(f"/api/runs/{run.id}/complete", json={"reviewer": "Asha"})
    assert done.json()["status"] == "COMPLETED"
    assert decide("general", "ACKNOWLEDGE").status_code == 409

    events = client.get(f"/api/runs/{run.id}/audit").json()
    decisions = [e for e in events if e["event_type"] == "DECISION_RECORDED"]
    assert len(decisions) == 10  # nine findings, one of them decided twice
    assert decisions[0]["payload"]["action"] == "REJECT"
    assert all(e["actor"] == "Asha" for e in decisions)


@pytest.mark.parametrize(
    ("name", "action", "fields"),
    [
        ("termination", "APPROVE", {}),
        ("termination", "REJECT", {}),
        ("termination", "ACKNOWLEDGE", {}),
        ("termination", "EDIT", {"reason": "x"}),
        ("law", "EDIT", {"reason": "x", "final_text": "The law of {{jurisdiction}} applies."}),
        ("liability", "ACKNOWLEDGE", {"reason": "x"}),
        ("liability", "ACKNOWLEDGE", {"selected_reading_id": "CEILING"}),
        ("liability", "ACKNOWLEDGE", {"selected_reading_id": "FLOOR", "reason": "x"}),
    ],
)
def test_invalid_decisions_are_refused(review, name, action, fields):
    _, _, _, decide = review
    assert decide(name, action, **fields).status_code == 409


def test_redline_with_missing_input_cannot_be_approved(review):
    _, _, bundles, decide = review
    response = decide("law", "APPROVE", redline_id=bundles["law"].redlines[0].id)
    assert "unfilled inputs" in response.json()["detail"]


def test_ceiling_reading_can_be_acknowledged_with_a_reason(review):
    _, _, _, decide = review
    response = decide("liability", "ACKNOWLEDGE", selected_reading_id="CEILING", reason="Literal")
    assert response.status_code == 201


@pytest.mark.parametrize("reviewer", ["system", "agent:redliner", "  "])
def test_non_human_reviewers_are_refused(review, reviewer):
    client, _, bundles, _ = review
    body = {"reviewer": reviewer, "action": "ACKNOWLEDGE"}
    url = f"/api/findings/{bundles['general'].finding.id}/decisions"
    assert client.post(url, json=body).status_code == 422


def test_unknown_run_is_404(review):
    client, *_ = review
    for path in ("", "/findings", "/audit"):
        assert client.get(f"/api/runs/nope{path}").status_code == 404


def test_redline_that_was_never_validated_cannot_be_approved(store):
    contract, run = start_run(store)
    provision = make_provision(contract, run.id, "data")
    repo.save_provision(store, provision)
    full = make_bundle(provision, "data")
    checks = [c for c in full.checks if c.redline_id is None]
    reasons = [EscalationReason.REDLINE_FAILS_RULE, EscalationReason.HIGH_SEVERITY]
    finding = full.finding.model_copy(update={"escalation_reasons": reasons})
    bundle = full.model_copy(update={"finding": finding, "checks": checks})
    repo.save_bundle(store, bundle, load_playbook())
    advance_to_review(store, run.id)
    request = DecisionRequest(reviewer="Asha", action="APPROVE", redline_id=full.redlines[0].id)
    with pytest.raises(DecisionError, match="has not passed validation"):
        record_decision(store, finding.id, request)
