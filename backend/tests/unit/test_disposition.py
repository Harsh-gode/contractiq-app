import pytest

from app.domain.enums import CheckName, Disposition, Verdict
from app.domain.enums import EscalationReason as R
from app.domain.models import Finding
from app.pipeline.disposition import decide
from app.playbook.loader import load_playbook
from tests.factories import make_bundle, make_contract, make_provision


def bundle(name, failing=()):
    return make_bundle(make_provision(make_contract(), "run", name), name, failing)


@pytest.mark.parametrize(
    ("name", "reasons"),
    [
        ("liability", {R.RULE_AMBIGUOUS, R.HIGH_SEVERITY}),
        ("termination", set()),
        ("renewal", set()),
        ("data", {R.HIGH_SEVERITY}),
        ("indemnity", {R.HIGH_SEVERITY}),
        ("payment", {R.RULE_MANDATES_ESCALATION}),
        ("law", {R.MISSING_INPUT}),
        ("confidentiality", {R.NO_PLAYBOOK_POSITION}),
        ("general", {R.NO_PLAYBOOK_POSITION}),
    ],
)
def test_disposition_for_every_rule_and_unmapped_clause(name, reasons):
    finding = bundle(name).finding
    assert set(finding.escalation_reasons) == reasons
    assert finding.disposition == (Disposition.ESCALATE if reasons else Disposition.AUTO_SUGGEST)


@pytest.mark.parametrize(
    ("failed", "reason"),
    [
        (CheckName.QUOTE_GROUNDED, R.QUOTE_NOT_GROUNDED),
        (CheckName.RULE_RETRIEVED, R.NO_PLAYBOOK_POSITION),
        (CheckName.BLIND_VERDICT, R.VALIDATOR_DISAGREES),
        (CheckName.REDLINE_RULE, R.REDLINE_FAILS_RULE),
        (CheckName.REDLINE_SCOPE, R.REDLINE_FAILS_RULE),
    ],
)
def test_any_failed_or_missing_check_escalates(failed, reason):
    assert bundle("termination", (failed,)).finding.escalation_reasons == [reason]

    good = bundle("termination")
    remaining = [c for c in good.checks if c.check != failed]
    rule = load_playbook().rule("P-02")
    assert decide(Verdict.NON_COMPLIANT, rule, good.redlines, remaining) == (
        Disposition.ESCALATE, [reason],
    )


def test_non_compliant_without_a_redline_escalates():
    good = bundle("termination")
    checks = [c for c in good.checks if c.redline_id is None]
    _, reasons = decide(Verdict.NON_COMPLIANT, load_playbook().rule("P-02"), [], checks)
    assert reasons == [R.REDLINE_MISSING]


def test_compliant_medium_needs_no_action_but_high_is_still_escalated():
    checks = [c for c in bundle("termination").checks if c.redline_id is None]
    playbook = load_playbook()
    assert decide(Verdict.COMPLIANT, playbook.rule("P-02"), [], checks)[0] == Disposition.NO_ACTION
    assert decide(Verdict.COMPLIANT, playbook.rule("P-05"), [], checks)[0] == Disposition.ESCALATE


def test_silent_contract_escalates():
    result = decide(Verdict.NOT_ADDRESSED, load_playbook().rule("P-02"), [], [])
    assert result == (Disposition.ESCALATE, [R.CONTRACT_SILENT])


def test_model_refuses_auto_suggest_for_high_severity():
    data = bundle("data").finding.model_dump()
    data |= {"disposition": "AUTO_SUGGEST", "escalation_reasons": []}
    with pytest.raises(ValueError, match="HIGH severity"):
        Finding.model_validate(data)
