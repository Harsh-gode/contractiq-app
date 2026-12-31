from pathlib import Path

import pytest

from app.api.routes import SAMPLE
from app.core.config import Settings
from app.core.observability import Tracer
from app.store import repository as repo
from app.domain.enums import CheckName, Disposition, Verdict
from app.domain.enums import EscalationReason as R
from app.domain.models import Run
from app.ingestion.parser import parse_contract
from app.llm.base import LLMOutputError, LLMUnavailable
from app.pipeline.runner import ReviewRunner
from app.playbook.loader import load_playbook
from tests.scripted_model import ScriptedLLM


@pytest.fixture
def review(store):
    def run_review(llm, path=SAMPLE):
        contract = parse_contract(path.name, path.read_bytes())
        repo.save_contract(store, contract)
        run = Run(contract_id=contract.id, playbook_version=load_playbook().version)
        repo.create_run(store, run)
        ReviewRunner(Settings(), store, llm, Tracer()).execute(run.id)
        provisions = {p.id: p for p in repo.list_provisions(store, run.id)}
        bundles = {}
        for b in repo.list_bundles(store, run.id):
            provision = provisions.get(b.finding.provision_id)
            bundles[provision.topic if provision else b.finding.rule_id] = b
        return repo.get_run(store, run.id), bundles, provisions, contract

    return run_review


def failed_checks(bundle):
    return {c.check for c in bundle.checks if not c.passed}


def test_sample_contract(review):
    run, bundles, provisions, contract = review(ScriptedLLM())
    assert run.status == "AWAITING_REVIEW"
    result = {t: (b.finding.rule_id, b.finding.verdict, b.finding.disposition)
              for t, b in bundles.items()}
    assert result == {
        "OTHER": (None, "UNMAPPED", "ESCALATE"),
        "AUTO_RENEWAL": ("P-03", "COMPLIANT", "NO_ACTION"),
        "TERMINATION_CONVENIENCE": ("P-02", "NON_COMPLIANT", "AUTO_SUGGEST"),
        "PAYMENT_TERMS": ("P-06", "COMPLIANT", "NO_ACTION"),
        "LATE_PAYMENT": (None, "UNMAPPED", "ESCALATE"),
        "LIABILITY_CAP": ("P-01", "NEEDS_CLARIFICATION", "ESCALATE"),
        "LIABILITY_EXCLUSION": (None, "UNMAPPED", "ESCALATE"),
        "INDEMNIFICATION": ("P-05", "NON_COMPLIANT", "ESCALATE"),
        "DATA_OWNERSHIP": ("P-04", "NON_COMPLIANT", "ESCALATE"),
        "GOVERNING_LAW": ("P-07", "NON_COMPLIANT", "ESCALATE"),
        "CONFIDENTIALITY": (None, "UNMAPPED", "ESCALATE"),
        "GENERAL": (None, "UNMAPPED", "ESCALATE"),
    }
    for p in provisions.values():
        assert contract.canonical_text[p.evidence.start : p.evidence.end] == p.evidence.text


NORTHWIND = (
    Path(__file__).parents[3] / "samples/contracts/northwind_vendor_services_agreement.docx"
)


@pytest.mark.skipif(not NORTHWIND.exists(), reason="supplied contract is not in the repository")
def test_supplied_northwind_contract(review):
    run, bundles, _, _ = review(ScriptedLLM(), NORTHWIND)
    assert run.status == "AWAITING_REVIEW"
    verdicts = {b.finding.rule_id: b.finding.verdict for b in bundles.values()}
    assert verdicts.pop("P-01") == Verdict.NEEDS_CLARIFICATION
    verdicts.pop(None)
    assert verdicts == {f"P-0{i}": Verdict.NON_COMPLIANT for i in range(2, 8)}
    assert R.RULE_MANDATES_ESCALATION in bundles["PAYMENT_TERMS"].finding.escalation_reasons


def test_liability_shows_both_readings_and_drafts_only_for_the_breached_one(review):
    _, bundles, _, _ = review(ScriptedLLM())
    liability = bundles["LIABILITY_CAP"]
    outcomes = {o.reading_id: o.verdict for o in liability.finding.reading_outcomes}
    assert outcomes == {"CEILING": "COMPLIANT", "FLOOR": "NON_COMPLIANT"}
    assert [r.reading_id for r in liability.redlines] == ["FLOOR"]
    assert {R.RULE_AMBIGUOUS, R.HIGH_SEVERITY} <= set(liability.finding.escalation_reasons)


def test_mandatory_escalations_are_validated_and_explained(review):
    _, bundles, _, _ = review(ScriptedLLM())
    kept = {t for t, b in bundles.items() for c in b.checks if c.check == CheckName.ESCALATION_KEPT}
    assert kept == {"LIABILITY_CAP", "INDEMNIFICATION", "DATA_OWNERSHIP"}
    assert all(bundles[t].finding.disposition == Disposition.ESCALATE for t in kept)
    background = load_playbook().rule("P-01").clarification.background
    assert "maximum" in background and "minimum" in background


def test_agents_are_not_told_the_readings_or_the_first_verdict(review):
    llm = ScriptedLLM()
    review(llm)
    for agent, payload in llm.calls:
        if agent == "validator":
            assert "verdict" not in payload and "rationale" not in payload
        if agent in ("assessor", "validator"):
            assert "FLOOR" not in str(payload)
            assert "three-month" not in str(payload)


def test_fabricated_quote_is_retried_then_shown_as_the_real_clause(review):
    def fabricate(payload, answer):
        target = next(p for p in answer["provisions"] if p["topic"] == "TERMINATION_CONVENIENCE")
        target["quote"] = "Either party may terminate on 90 days' notice."
        return answer

    llm = ScriptedLLM(extractor=fabricate)
    _, bundles, provisions, contract = review(llm)
    extractions = [p for a, p in llm.calls if a == "extractor"]
    assert len(extractions) == 2 and "90 days" in str(extractions[1]["problems"])
    finding = bundles["TERMINATION_CONVENIENCE"].finding
    assert R.QUOTE_NOT_GROUNDED in finding.escalation_reasons
    text = provisions[finding.provision_id].evidence.text
    assert "90 days" not in text and text in contract.canonical_text


def test_text_the_extractor_skips_is_still_reported(review):
    def skip(payload, answer):
        kept = [p for p in answer["provisions"] if p["topic"] != "LIABILITY_EXCLUSION"]
        return {"provisions": kept}

    _, _, provisions, _ = review(ScriptedLLM(extractor=skip))
    assert any("indirect or consequential" in p.evidence.text for p in provisions.values())


def test_unsupported_redline_is_caught_and_redrafted(review):
    drafts = []

    def invent(payload, answer):
        if "convenience" in payload["original"]:
            drafts.append(payload.get("problems"))
            if len(drafts) == 1:
                text = "Either party may terminate on 30 days' notice and a fee of $5000."
                answer["replacement_text"] = text
        return answer

    _, bundles, _, _ = review(ScriptedLLM(redliner=invent))
    assert len(drafts) == 2 and "5000" in str(drafts[1])
    termination = bundles["TERMINATION_CONVENIENCE"]
    assert "5000" not in termination.redlines[0].replacement_text
    assert termination.finding.disposition == Disposition.AUTO_SUGGEST


@pytest.mark.parametrize(
    "text",
    [
        "Either party may terminate for convenience on 20 days' notice.",  # misses the limit
        "Either party may terminate for convenience on reasonable notice.",  # no number
    ],
)
def test_redline_that_never_meets_the_rule_is_escalated(review, text):
    def weak(payload, answer):
        if "convenience" in payload["original"]:
            answer["replacement_text"] = text
        return answer

    _, bundles, _, _ = review(ScriptedLLM(redliner=weak))
    finding = bundles["TERMINATION_CONVENIENCE"].finding
    assert R.REDLINE_FAILS_RULE in finding.escalation_reasons


def test_redline_validator_objection_is_escalated(review):
    def object_to_all(payload, answer):
        return answer | {"changes_unrelated_terms": True, "rationale": "It drops a duty."}

    _, bundles, _, _ = review(ScriptedLLM(redline_validator=object_to_all))
    termination = bundles["TERMINATION_CONVENIENCE"]
    assert CheckName.REDLINE_SCOPE in failed_checks(termination)
    assert termination.finding.disposition == Disposition.ESCALATE


def test_agent_may_not_choose_a_jurisdiction(review):
    def choose(payload, answer):
        if "laws of" in payload["original"]:
            answer["replacement_text"] = "This Agreement is governed by the laws of Delaware."
        return answer

    _, bundles, _, _ = review(ScriptedLLM(redliner=choose))
    assert CheckName.REDLINE_SCOPE in failed_checks(bundles["GOVERNING_LAW"])


@pytest.mark.parametrize(
    "change",
    [
        {"verdict": "COMPLIANT"},
        {"rule_id": "P-02"},
        {"quote_supports_topic": False},
    ],
)
def test_blind_validator_disagreement_is_escalated(review, change):
    def disagree(payload, answer):
        return answer | change if payload["topic"] == "DATA_OWNERSHIP" else answer

    _, bundles, _, _ = review(ScriptedLLM(validator=disagree))
    assert R.VALIDATOR_DISAGREES in bundles["DATA_OWNERSHIP"].finding.escalation_reasons


def test_invented_rule_is_never_stored(review):
    def invent(payload, answer):
        return answer | {"rule_id": "P-42"}

    _, bundles, _, _ = review(ScriptedLLM(assessor=invent))
    assert "P-42" not in {b.finding.rule_id for b in bundles.values()}
    assert CheckName.RULE_RETRIEVED in failed_checks(bundles["TERMINATION_CONVENIENCE"])


def test_unusable_assessment_escalates_only_that_finding(review):
    def fail(payload, answer):
        if payload["topic"] == "DATA_OWNERSHIP":
            raise LLMOutputError("the model stopped early (max_tokens)")
        return answer

    run, bundles, _, _ = review(ScriptedLLM(assessor=fail))
    assert run.status == "AWAITING_REVIEW"
    finding = bundles["DATA_OWNERSHIP"].finding
    assert R.ASSESSMENT_INCOMPLETE in finding.escalation_reasons
    assert bundles["TERMINATION_CONVENIENCE"].finding.disposition == Disposition.AUTO_SUGGEST


def test_missing_redline_is_escalated(review):
    def fail(payload, answer):
        raise LLMOutputError("refusal")

    _, bundles, _, _ = review(ScriptedLLM(redliner=fail))
    finding = bundles["TERMINATION_CONVENIENCE"].finding
    assert R.REDLINE_MISSING in finding.escalation_reasons


def test_rule_the_contract_ignores_is_reported(review, tmp_path):
    path = tmp_path / "short.txt"
    path.write_text(
        "1. Payment. Customer shall pay each invoice within 45 days of receipt.\n"
        "2. General. This is the entire agreement between the parties to it.\n"
    )
    _, bundles, _, _ = review(ScriptedLLM(), path)
    silent = {k for k, b in bundles.items() if b.finding.verdict == Verdict.NOT_ADDRESSED}
    assert silent == {"P-01", "P-02", "P-03", "P-04", "P-05", "P-07"}


@pytest.mark.parametrize(
    ("agent", "error", "message"),
    [
        ("extractor", LLMOutputError("empty"), "extraction agent failed"),
        ("assessor", LLMUnavailable("Groq rejected the API key."), "rejected the API key"),
        ("validator", KeyError("secret detail"), "internal error"),
    ],
)
def test_fatal_problems_fail_the_run_with_a_clear_message(review, agent, error, message):
    def fail(payload, answer):
        raise error

    run, bundles, _, _ = review(ScriptedLLM(**{agent: fail}))
    assert run.status == "FAILED" and message in run.error
    assert "secret detail" not in run.error
    assert bundles == {}


def test_every_agent_call_is_logged(review, store):
    llm = ScriptedLLM()
    run, _, _, _ = review(llm)
    stages = [s for s in repo.list_stages(store, run.id) if s.actor.startswith("agent:")]
    assert len(stages) == len(llm.requests)
    assert all(s.prompt_version and s.input and s.output for s in stages)
    assessed = next(s for s in stages if s.stage == "assessment")
    assert len(assessed.input["playbook"]) == 7 and assessed.output["answer"]["items"]
