"""A term filed under the wrong topic must not silently lose its playbook rule.

In a real review the extractor called "no obligation to indemnify" a general term. Reading the whole
batch again corrected it. Reading only the clauses with a failed quote did not, and a high-severity
deviation from P-05 was lost. The contract below is invented.
"""

import re

import pytest

from app.core.config import Settings
from app.core.observability import Tracer
from app.domain.models import Run
from app.ingestion.parser import parse_contract
from app.pipeline.runner import ReviewRunner
from app.pipeline.topics import possible_rules
from app.playbook.loader import load_playbook
from app.store import repository as repo
from tests.scripted_model import ScriptedLLM

NO_INDEMNITY = "Supplier is never required to indemnify Customer."
CONTRACT = f"""SERVICES AGREEMENT between Supplier Ltd and Customer Ltd.

1. Payment. Customer shall pay each invoice within 15 days.

2. Indemnification. Customer shall indemnify Supplier against all third-party claims. {NO_INDEMNITY}

3. Confidentiality. Each party shall keep the other's confidential information secret.
"""
NO_RULE = {"rule_id": None, "verdict": "UNMAPPED", "rationale": "No rule applies."}


def extractor(wrong_topic, *, corrected, bad_quote=True):
    """Files the term under `wrong_topic`. `bad_quote` makes an unrelated clause need a retry."""

    def change(payload, answer):
        again, provisions = "problems" in payload, []
        for p in answer["provisions"]:
            for quote in re.split(r"(?<=\.)\s+", p["quote"]):
                item = {**p, "quote": quote}
                if quote == NO_INDEMNITY and not (again and corrected):
                    item["topic"] = wrong_topic
                if bad_quote and not again and "invoice" in quote:
                    item["quote"] = "Words that are not in the contract."
                provisions.append(item)
        return {"provisions": provisions}

    return change


def misses_the_rule(payload, answer):
    return {**answer, **NO_RULE} if payload["quote"] == NO_INDEMNITY else answer


def finds_the_rule(payload, answer):
    if payload["quote"] != NO_INDEMNITY:
        return answer
    return {**answer, "rule_id": "P-05", "verdict": "NON_COMPLIANT", "rationale": "One-sided."}


@pytest.fixture
def review(store):
    def run_review(**agents):
        llm = ScriptedLLM(**agents)
        contract = parse_contract("invented.txt", CONTRACT.encode())
        repo.save_contract(store, contract)
        run = Run(contract_id=contract.id, playbook_version=load_playbook().version)
        repo.create_run(store, run)
        ReviewRunner(Settings(), store, llm, Tracer()).execute(run.id)
        assert repo.get_run(store, run.id).status == "AWAITING_REVIEW"
        quotes = {p.id: p.evidence.text for p in repo.list_provisions(store, run.id)}
        [bundle] = [
            b for b in repo.list_bundles(store, run.id)
            if quotes.get(b.finding.provision_id) == NO_INDEMNITY
        ]
        return bundle, [p for agent, p in llm.requests if agent == "extractor"]

    return run_review


def assert_high_severity_deviation(bundle):
    finding = bundle.finding
    assert (finding.rule_id, finding.verdict, finding.severity) == ("P-05", "NON_COMPLIANT", "HIGH")
    assert finding.disposition == "ESCALATE" and "HIGH_SEVERITY" in finding.escalation_reasons
    assert len(bundle.redlines) == 1


@pytest.mark.parametrize("topic", ["GENERAL", "OTHER"])
def test_a_retry_for_another_clause_can_still_correct_the_topic(review, topic):
    bundle, (first, again) = review(
        extractor=extractor(topic, corrected=True), assessor=lambda p, a: a
    )
    assert again["clauses"] == first["clauses"]  # the whole batch, not only the failed clause
    assert not any(NO_INDEMNITY in problem for problem in again["problems"])
    assert_high_severity_deviation(bundle)


@pytest.mark.parametrize("topic", ["GENERAL", "OTHER"])
def test_a_wrong_topic_does_not_hide_a_rule_the_assessor_finds(review, topic):
    bundle, requests = review(
        extractor=extractor(topic, corrected=False, bad_quote=False),
        assessor=finds_the_rule, validator=finds_the_rule,
    )
    assert len(requests) == 1
    assert_high_severity_deviation(bundle)


@pytest.mark.parametrize("topic", ["GENERAL", "OTHER"])
def test_the_second_check_flags_a_rule_the_assessor_missed(review, topic):
    bundle, _ = review(
        extractor=extractor(topic, corrected=False, bad_quote=False),
        assessor=misses_the_rule, validator=finds_the_rule,
    )
    assert bundle.finding.disposition == "ESCALATE"
    assert "VALIDATOR_DISAGREES" in bundle.finding.escalation_reasons


def test_the_right_topic_finds_the_rule_even_if_the_assessor_cites_none(review):
    bundle, _ = review(
        extractor=extractor("INDEMNIFICATION", corrected=False, bad_quote=False),
        assessor=misses_the_rule,
    )
    assert bundle.finding.rule_id == "P-05" and bundle.finding.disposition == "ESCALATE"


@pytest.mark.parametrize("topic", ["GENERAL", "OTHER"])
def test_when_every_agent_misses_the_rule_the_wording_is_flagged_for_a_person(review, topic):
    """Code names the rule to look at. It does not decide that the rule applies."""
    bundle, _ = review(
        extractor=extractor(topic, corrected=False, bad_quote=False),
        assessor=misses_the_rule, validator=misses_the_rule,
    )
    finding = bundle.finding
    assert (finding.rule_id, finding.verdict, finding.disposition) == (None, "UNMAPPED", "ESCALATE")
    assert finding.escalation_reasons == ["NO_PLAYBOOK_POSITION", "POSSIBLE_RULE_MISSED"]
    assert finding.severity is None and bundle.redlines == []
    assert "P-05" in finding.explanation.summary
    [flag] = [c for c in bundle.checks if c.check == "TOPIC_MATCH"]
    assert (flag.method, flag.passed) == ("CODE", False) and "P-05" in flag.detail


def test_a_term_with_a_rule_is_not_flagged(review):
    bundle, _ = review(
        extractor=extractor("INDEMNIFICATION", corrected=False, bad_quote=False),
        assessor=finds_the_rule, validator=finds_the_rule,
    )
    assert not any(c.check == "TOPIC_MATCH" for c in bundle.checks)
    assert "POSSIBLE_RULE_MISSED" not in bundle.finding.escalation_reasons


@pytest.mark.parametrize(
    ("text", "rules"),
    [
        ("Supplier gives no indemnity of any kind.", ["P-05"]),
        ("Customer shall hold Supplier harmless.", []),  # too loose a pattern would be needed
        ("Customer shall defend and hold harmless Supplier.", ["P-05"]),
        ("The total aggregate liability of a party is limited to the fees paid.", ["P-01"]),
        ("Either party may terminate this Agreement without cause.", ["P-02"]),
        ("This Agreement shall automatically renew each year.", ["P-03"]),
        ("All data is the exclusive property of Supplier.", ["P-04"]),
        ("Customer shall pay every invoice within 10 days.", ["P-06"]),
        ("This Agreement is governed by the laws of France.", ["P-07"]),
        # Related words, but not what a rule is about
        ("Supplier shall keep data secure with reasonable safeguards.", []),
        ("Either party may terminate for material breach not cured in 30 days.", []),
        ("Neither party is liable for indirect or consequential damages.", []),
        ("Overdue amounts bear interest at one percent per month.", []),
        ("Each party shall protect the other's confidential information.", []),
        ("This is the entire agreement between the parties.", []),
        ("Notices must be in writing.", []),
    ],
)
def test_which_wording_points_to_a_rule(text, rules):
    assert [r.id for r in possible_rules(load_playbook(), text)] == rules


# --- Terms about data: using it is not the same as protecting it ------------------------------

USE = "Supplier may use the data for any purpose of its own."
PROTECT = "Supplier shall keep the data behind reasonable safeguards."


@pytest.mark.parametrize(
    ("quote", "judged", "expected"),
    [
        # The assessor finds a violation: it keeps its severity and gets new wording
        (USE, ("P-04", "NON_COMPLIANT"), ("P-04", "NON_COMPLIANT", "HIGH", 1)),
        # Filed under data ownership, but no rule fits: a person decides, nothing is invented
        (PROTECT, (None, "UNMAPPED"), ("P-04", "NEEDS_CLARIFICATION", "HIGH", 0)),
    ],
)
def test_data_terms_are_judged_by_their_wording(store, quote, judged, expected):
    text = f"AGREEMENT between Supplier Ltd and Customer Ltd.\n\n1. Data. {quote}\n\n2. Notices. Notices must be in writing."
    rule, verdict = judged

    def extract(payload, answer):
        for p in answer["provisions"]:
            if p["quote"] == quote:
                p["topic"] = "DATA_OWNERSHIP"
        return answer

    def judge(payload, answer):
        if payload["quote"] != quote:
            return answer
        return {**answer, "rule_id": rule, "verdict": verdict, "rationale": "Read as written."}

    contract = parse_contract("invented.txt", text.encode())
    repo.save_contract(store, contract)
    run = Run(contract_id=contract.id, playbook_version=load_playbook().version)
    repo.create_run(store, run)
    def draft(payload, answer):
        new = "Supplier may use the data only to provide the services."
        return {**answer, "replacement_text": new}

    llm = ScriptedLLM(extractor=extract, assessor=judge, validator=judge, redliner=draft)
    ReviewRunner(Settings(), store, llm, Tracer()).execute(run.id)
    quotes = {p.id: p.evidence.text for p in repo.list_provisions(store, run.id)}
    [b] = [b for b in repo.list_bundles(store, run.id) if quotes.get(b.finding.provision_id) == quote]
    f = b.finding
    assert (f.rule_id, f.verdict, f.severity, len(b.redlines)) == expected
    assert f.disposition == "ESCALATE"
