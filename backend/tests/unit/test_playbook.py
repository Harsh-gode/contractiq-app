import zipfile
from pathlib import Path
from xml.etree import ElementTree

import pytest

from app.domain.enums import Severity, Topic, Verdict
from app.domain.models import NumericFact
from app.playbook.loader import load_playbook
from app.validation.numeric import compare, evaluate_readings

SOURCE = Path(__file__).parents[3] / "reference_docs" / "Zycus_TrackB_Sample_Redlining.docx"
HIGH = {"P-01", "P-04", "P-05"}


def test_seven_rules_with_approved_severities():
    rules = load_playbook().rules
    assert [r.id for r in rules] == [f"P-0{i}" for i in range(1, 8)]
    for rule in rules:
        assert rule.severity == (Severity.HIGH if rule.id in HIGH else Severity.MEDIUM)


@pytest.mark.skipif(not SOURCE.exists(), reason="reference documents are not in the repository")
def test_rule_text_is_verbatim():
    root = ElementTree.fromstring(zipfile.ZipFile(SOURCE).read("word/document.xml"))
    source = "".join(root.itertext())
    for rule in load_playbook().rules:
        assert rule.text in source
        assert rule.rationale in source


def test_only_payment_mandates_escalation():
    assert [r.id for r in load_playbook().rules if r.mandates_escalation] == ["P-06"]


@pytest.mark.parametrize("topic", ["CONFIDENTIALITY", "GENERAL", "LIABILITY_EXCLUSION"])
def test_uncovered_topics_return_no_rule(topic):
    assert load_playbook().for_topic(Topic(topic)) == []


@pytest.mark.parametrize("rule_id", ["P-02", "P-03", "P-06"])
@pytest.mark.parametrize(("value", "passed"), [(29, False), (30, True), (31, True)])
def test_thirty_day_minimums(rule_id, value, passed):
    check = load_playbook().rule(rule_id).checks[0]
    assert compare(check, [NumericFact(name=check.fact, value=value)]).passed is passed


def test_missing_or_conflicting_facts_give_no_result():
    check = load_playbook().rule("P-02").checks[0]
    assert compare(check, []) is None
    facts = [NumericFact(name="notice_days", value=v) for v in (7, 30)]
    assert compare(check, facts) is None


@pytest.mark.parametrize(
    ("months", "ceiling", "floor"),
    [
        (3, Verdict.COMPLIANT, Verdict.NON_COMPLIANT),
        (12, Verdict.COMPLIANT, Verdict.COMPLIANT),
        (24, Verdict.NON_COMPLIANT, Verdict.COMPLIANT),
    ],
)
def test_liability_reports_both_readings(months, ceiling, floor):
    facts = [NumericFact(name="cap_months", value=months)]
    outcomes = evaluate_readings(load_playbook().rule("P-01"), facts)
    assert {o.reading_id: o.verdict for o in outcomes} == {"CEILING": ceiling, "FLOOR": floor}
