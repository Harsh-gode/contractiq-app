"""Empty, contradictory or malformed text from an agent must not end a review, and must not be
hidden. Each case once crashed `finalize` or `validate`, or could have."""

import pytest
from pydantic import ValidationError

from app.api.routes import SAMPLE
from app.core.config import Settings
from app.core.observability import Tracer
from app.domain.agent_io import AssessmentOutput
from app.domain.enums import Verdict
from app.domain.models import Run
from app.ingestion.parser import parse_contract
from app.pipeline.compliance import explain, resolve_verdict, tidy
from app.pipeline.runner import ReviewRunner
from app.pipeline.workflow import ReviewWorkflow
from app.playbook.loader import load_playbook
from app.review.export import report_to_docx
from app.review.report import build_report
from app.store import repository as repo
from tests.scripted_model import ScriptedLLM

PLAYBOOK = load_playbook()
BLANK = ["", "   \n\t", "-", "\u200b", "\x00"]
NO_REASON = "gave no reason"


@pytest.fixture
def review(store):
    """Runs a whole review and returns its bundles by topic, with the provisions."""

    def run_review(llm=None, **overrides):
        contract = parse_contract(SAMPLE.name, SAMPLE.read_bytes())
        repo.save_contract(store, contract)
        run = Run(contract_id=contract.id, playbook_version=PLAYBOOK.version)
        repo.create_run(store, run)
        ReviewRunner(Settings(), store, llm or ScriptedLLM(**overrides), Tracer()).execute(run.id)
        done = repo.get_run(store, run.id)
        assert (done.status, done.error) == ("AWAITING_REVIEW", None)
        bundles = repo.list_bundles(store, run.id)
        assert len(bundles) == 13 and all(b.finding.explanation.summary.strip() for b in bundles)
        assert report_to_docx(build_report(store, run.id, PLAYBOOK))
        provisions = {p.id: p for p in repo.list_provisions(store, run.id)}
        return {provisions[b.finding.provision_id].topic: b for b in bundles}

    return run_review


def only(topic, **change):
    return lambda item, answer: answer | (change if item["topic"] == topic else {})


def outline(bundle):
    f = bundle.finding
    return f.rule_id, f.verdict, f.severity, f.disposition, f.escalation_reasons


# --- The failure that was reported -------------------------------------------


def test_a_rule_with_the_verdict_unmapped_is_explained_and_escalated(review):
    change = only("DATA_OWNERSHIP", verdict="UNMAPPED", rationale="It is about usage reports.")
    bundle = review(assessor=change)["DATA_OWNERSHIP"]
    finding = bundle.finding
    assert (finding.rule_id, finding.verdict, finding.severity) == ("P-04", "NEEDS_CLARIFICATION", "HIGH")
    assert finding.disposition == "ESCALATE" and "PROVISION_AMBIGUOUS" in finding.escalation_reasons
    summary = finding.explanation.summary
    assert "no playbook rule applies" in summary and "It is about usage reports." in summary


# --- Summaries -----------------------------------------------------------------


@pytest.mark.parametrize("rationale", BLANK)
def test_a_blank_reason_keeps_the_finding_and_says_so(review, rationale):
    expected = review()
    got = review(assessor=lambda _, answer: answer | {"rationale": rationale})
    assert {t: outline(b) for t, b in got.items()} == {t: outline(b) for t, b in expected.items()}
    assert got["DATA_OWNERSHIP"].finding.explanation.summary == (
        "The assessment agent judged that this text does not meet P-04. "
        "The assessment agent gave no reason for this result."
    )
    assert "14 days" in got["TERMINATION_CONVENIENCE"].finding.explanation.summary


def test_one_blank_reason_changes_no_other_finding(review):
    expected = review()
    got = review(assessor=only("INDEMNIFICATION", rationale=""))
    assert NO_REASON in got.pop("INDEMNIFICATION").finding.explanation.summary
    expected.pop("INDEMNIFICATION")
    for topic, bundle in got.items():
        assert bundle.finding.explanation == expected[topic].finding.explanation
        assert outline(bundle) == outline(expected[topic])


def test_a_valid_reason_is_kept_word_for_word(review):
    got = review(assessor=only("DATA_OWNERSHIP", rationale="  Supplier owns the data.\n"))
    assert got["DATA_OWNERSHIP"].finding.explanation.summary == "Supplier owns the data."


def without(topic, field):
    def change(item, answer):
        if item["topic"] != topic:
            return answer
        return {k: v for k, v in answer.items() if k != field}

    return change


@pytest.mark.parametrize(
    "change",
    [
        without("DATA_OWNERSHIP", "rationale"),
        only("DATA_OWNERSHIP", rationale=None),
        only("DATA_OWNERSHIP", verdict="PERHAPS"),
        only("DATA_OWNERSHIP", rationale={"text": "x"}),
    ],
)
def test_a_missing_or_malformed_answer_affects_only_its_own_finding(review, change):
    llm = ScriptedLLM(assessor=change)
    expected, got = review(), review(llm)
    # Two groups, then the bad item once more, alone. Its neighbours are not asked about again.
    asked = [len(r["provisions"]) for a, r in llm.requests if a == "assessor"]
    assert len(asked) == 3 and asked[2] == 1
    finding = got.pop("DATA_OWNERSHIP").finding
    assert (finding.verdict, finding.severity) == ("NEEDS_CLARIFICATION", "HIGH")
    assert "ASSESSMENT_INCOMPLETE" in finding.escalation_reasons
    assert "no usable answer" in finding.explanation.summary
    expected.pop("DATA_OWNERSHIP")
    assert {t: outline(b) for t, b in got.items()} == {t: outline(b) for t, b in expected.items()}


def test_a_malformed_answer_that_is_corrected_costs_one_request(review):
    broken = [True]

    def once(item, answer):
        if item["topic"] == "DATA_OWNERSHIP" and broken:
            broken.clear()
            return answer | {"verdict": "PERHAPS"}
        return answer

    llm = ScriptedLLM(assessor=once)
    expected, got = review(), review(llm)
    assert {t: outline(b) for t, b in got.items()} == {t: outline(b) for t, b in expected.items()}
    assert sum(a == "assessor" for a, _ in llm.requests) == 3


@pytest.mark.parametrize("content", ['{"items": "none"}', '{"items": [{"ref": "p1"}]}', "{}", "[]"])
def test_an_answer_with_nothing_usable_is_still_an_error(content):
    with pytest.raises(ValidationError):
        AssessmentOutput.model_validate_json(content)


# --- Other required text ---------------------------------------------------------


@pytest.mark.parametrize("blank", BLANK)
def test_blank_text_from_the_other_agents(review, blank):
    expected = review()
    got = review(
        validator=lambda _, a: a | {"rationale": blank},
        redliner=lambda _, a: a | {"explanation": blank},
        redline_validator=lambda _, a: a | {"rationale": blank},
    )
    assert {t: outline(b) for t, b in got.items()} == {t: outline(b) for t, b in expected.items()}
    [draft] = got["DATA_OWNERSHIP"].redlines  # an unexplained draft is still a draft
    assert draft.explanation == "Drafted to meet P-04. The agent gave no explanation."


@pytest.mark.parametrize("blank", BLANK)
def test_a_blank_draft_is_reported_as_missing(review, blank):
    finding = review(redliner=lambda _, a: a | {"replacement_text": blank})["DATA_OWNERSHIP"].finding
    assert finding.verdict == "NON_COMPLIANT" and "REDLINE_MISSING" in finding.escalation_reasons


def test_a_finding_that_cannot_be_recorded_is_reduced_not_lost(review, monkeypatch, caplog):
    """The last guard, for a cause nobody has thought of yet."""
    expected = review()
    real = ReviewWorkflow._bundle

    def broken(self, run_id, item):
        if item.provision.topic in ("DATA_OWNERSHIP", "LIABILITY_CAP", "CONFIDENTIALITY"):
            if not any(c.check == "ASSESSMENT_COMPLETED" for c in item.checks):
                item = item.model_copy(update={"summary": ""})
        return real(self, run_id, item)

    monkeypatch.setattr(ReviewWorkflow, "_bundle", broken)
    got = review()
    data = got["DATA_OWNERSHIP"].finding
    assert (data.rule_id, data.verdict, data.severity) == ("P-04", "NEEDS_CLARIFICATION", "HIGH")
    assert "ASSESSMENT_INCOMPLETE" in data.escalation_reasons
    assert data.explanation.summary.startswith("ContractIQ could not record the result")
    assert "RULE_AMBIGUOUS" in got["LIABILITY_CAP"].finding.escalation_reasons
    assert got["CONFIDENTIALITY"].finding.verdict == "UNMAPPED"
    assert outline(got["INDEMNIFICATION"]) == outline(expected["INDEMNIFICATION"])
    assert "bad ['summary']" in caplog.text
    assert "Supplier shall own" not in caplog.text


# --- Every combination ------------------------------------------------------------


@pytest.mark.parametrize("rule", [None, *PLAYBOOK.rules], ids=lambda r: r.id if r else "none")
@pytest.mark.parametrize("judged", [v for v in Verdict if v != Verdict.NOT_ADDRESSED])
@pytest.mark.parametrize("rationale", ["", "Because."])
def test_no_combination_of_rule_and_verdict_leaves_the_summary_empty(rule, judged, rationale):
    resolution = resolve_verdict(rule, [], judged)
    assert explain(rule, judged, resolution, rationale).strip()


def test_tidy():
    assert tidy(" a\x00b\n") == "ab"
    assert [tidy(b) for b in BLANK] == [""] * len(BLANK)
    assert tidy("हाँ") == "हाँ"
