"""Decides how a finding reaches the reviewer. Pure code: no model is involved.

Nothing here approves anything. AUTO_SUGGEST means every gate passed and the draft
is ready for a human decision.
"""

from app.domain.enums import CheckName, Disposition, Severity, Verdict
from app.domain.enums import EscalationReason as Reason
from app.domain.models import PlaybookRule, Redline, ValidationCheck

REDLINE_CHECKS = (CheckName.REDLINE_RULE, CheckName.REDLINE_SCOPE)


def check_passed(checks: list[ValidationCheck], name: CheckName, redline_id: str | None = None) -> bool:
    """A check that never ran counts as failed."""
    results = [c.passed for c in checks if c.check == name and c.redline_id == redline_id]
    return bool(results) and all(results)


def decide(
    verdict: Verdict,
    rule: PlaybookRule | None,
    redlines: list[Redline],
    checks: list[ValidationCheck],
) -> tuple[Disposition, list[Reason]]:
    reasons: list[Reason] = []

    if verdict == Verdict.NOT_ADDRESSED:
        reasons.append(Reason.CONTRACT_SILENT)
    elif not check_passed(checks, CheckName.QUOTE_GROUNDED):
        reasons.append(Reason.QUOTE_NOT_GROUNDED)

    if verdict == Verdict.UNMAPPED or rule is None:
        reasons.append(Reason.NO_PLAYBOOK_POSITION)
    if any(c.check == CheckName.TOPIC_MATCH and not c.passed for c in checks):
        reasons.append(Reason.POSSIBLE_RULE_MISSED)
    if verdict == Verdict.NEEDS_CLARIFICATION:
        if rule is not None and rule.clarification is not None:
            reasons.append(Reason.RULE_AMBIGUOUS)
        elif any(c.check == CheckName.ASSESSMENT_COMPLETED and not c.passed for c in checks):
            reasons.append(Reason.ASSESSMENT_INCOMPLETE)
        else:
            reasons.append(Reason.PROVISION_AMBIGUOUS)

    if verdict in (Verdict.COMPLIANT, Verdict.NON_COMPLIANT):
        if not check_passed(checks, CheckName.RULE_RETRIEVED):
            reasons.append(Reason.NO_PLAYBOOK_POSITION)
    if verdict != Verdict.NOT_ADDRESSED and not check_passed(checks, CheckName.BLIND_VERDICT):
        reasons.append(Reason.VALIDATOR_DISAGREES)

    if verdict == Verdict.NON_COMPLIANT:
        if not redlines:
            reasons.append(Reason.REDLINE_MISSING)
        if rule is not None and rule.mandates_escalation:
            reasons.append(Reason.RULE_MANDATES_ESCALATION)
    if any(r.required_inputs for r in redlines):
        reasons.append(Reason.MISSING_INPUT)
    if any(not check_passed(checks, name, r.id) for r in redlines for name in REDLINE_CHECKS):
        reasons.append(Reason.REDLINE_FAILS_RULE)

    if rule is not None and rule.severity == Severity.HIGH:
        reasons.append(Reason.HIGH_SEVERITY)

    if reasons:
        return Disposition.ESCALATE, list(dict.fromkeys(reasons))
    if verdict == Verdict.COMPLIANT:
        return Disposition.NO_ACTION, []
    return Disposition.AUTO_SUGGEST, []
