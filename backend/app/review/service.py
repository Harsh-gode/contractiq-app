"""Human decisions. This is the only code that can make replacement text final."""


from app.store import repository as repo
from app.store.memory import Store
from app.domain.enums import Disposition, EscalationReason, ReviewAction, RunStatus, Verdict
from app.domain.models import DecisionRequest, FindingBundle, NumericCheck, ReviewDecision
from app.pipeline.disposition import REDLINE_CHECKS, check_passed
from app.playbook.loader import load_playbook
from app.validation.numeric import meets, quantities


class DecisionError(ValueError):
    pass


def _resolve_final_text(bundle: FindingBundle, request: DecisionRequest) -> str | None:
    """Check the decision against the finding and return the text it makes final."""
    finding, action = bundle.finding, request.action
    ambiguous_rule = EscalationReason.RULE_AMBIGUOUS in finding.escalation_reasons
    outcomes = {o.reading_id: o.verdict for o in finding.reading_outcomes}

    if request.selected_reading_id is not None:
        if request.selected_reading_id not in outcomes:
            raise DecisionError("That reading does not apply to this finding.")
    elif ambiguous_rule and outcomes and action != ReviewAction.REJECT:
        raise DecisionError("Choose which reading of the rule applies.")
    if ambiguous_rule and request.reason is None:
        raise DecisionError("Give a reason when deciding on an ambiguous rule.")
    if action in (ReviewAction.EDIT, ReviewAction.REJECT) and request.reason is None:
        raise DecisionError(f"{action} needs a reason.")
    if action != ReviewAction.EDIT and request.final_text is not None:
        raise DecisionError("Only EDIT accepts replacement text.")
    if action != ReviewAction.APPROVE and request.redline_id is not None:
        raise DecisionError("Only APPROVE names a redline.")

    if action == ReviewAction.APPROVE:
        redline = next((r for r in bundle.redlines if r.id == request.redline_id), None)
        if redline is None:
            raise DecisionError("Name a redline from this finding to approve.")
        if redline.reading_id != request.selected_reading_id:
            raise DecisionError("The redline was drafted for a different reading.")
        if redline.required_inputs:
            raise DecisionError("The redline has unfilled inputs. Use EDIT to complete it.")
        if not all(check_passed(bundle.checks, name, redline.id) for name in REDLINE_CHECKS):
            raise DecisionError("The redline has not passed validation. Use EDIT instead.")
        return redline.replacement_text

    if action == ReviewAction.EDIT:
        if request.final_text is None:
            raise DecisionError("EDIT needs the final text.")
        if "{{" in request.final_text:
            raise DecisionError("Fill in every {{placeholder}} first.")
        return request.final_text

    if action == ReviewAction.ACKNOWLEDGE:
        verdict = outcomes.get(request.selected_reading_id, finding.verdict)
        if verdict == Verdict.NON_COMPLIANT:
            raise DecisionError("A non-compliant finding must be approved, edited or rejected.")
    return None


def _policy_warnings(bundle: FindingBundle, request: DecisionRequest) -> list[str]:
    """Tell the reviewer if edited wording still misses a numeric limit. Never blocks them."""
    rule = load_playbook().rule(bundle.finding.rule_id) if bundle.finding.rule_id else None
    if request.action != ReviewAction.EDIT or rule is None:
        return []
    checks = [c for c in rule.checks if isinstance(c, NumericCheck)]
    if rule.clarification:
        readings = rule.clarification.readings
        checks = [r.check for r in readings if r.id == request.selected_reading_id]
    warnings = []
    for check in checks:
        values = quantities(request.final_text, check.fact)
        if not any(meets(check, v) for v in values):
            limit = "at least" if check.operator == "MIN" else "at most"
            warnings.append(
                f"{rule.id} expects {limit} {check.threshold} {check.unit}; "
                "the edited text does not clearly state that."
            )
    return warnings


def record_decision(
    store: Store, finding_id: str, request: DecisionRequest, account: str | None = None
) -> ReviewDecision:
    with store.transaction():
        bundle = repo.get_bundle(store, finding_id)
        run = repo.get_run(store, bundle.finding.run_id)
        if run.status != RunStatus.AWAITING_REVIEW:
            raise DecisionError(f"This run is {run.status}, not awaiting review.")
        final_text = _resolve_final_text(bundle, request)
        decision = ReviewDecision.model_validate(
            {
                **request.model_dump(),
                "final_text": final_text,
                "finding_id": finding_id,
                "account": account,
                "policy_warnings": _policy_warnings(bundle, request),
            }
        )
        repo.add_decision(store, decision)
        repo.add_audit(
            store, run.id, decision.reviewer, "DECISION_RECORDED", finding_id,
            decision.model_dump(mode="json"),
        )
    return decision


def complete_run(store: Store, run_id: str, reviewer: str) -> None:
    """Close a run. Every finding other than NO_ACTION needs a human decision first."""
    with store.transaction():
        bundles = repo.list_bundles(store, run_id)
        if not bundles:
            raise DecisionError("This run has no findings.")
        undecided = [
            b.finding.id
            for b in bundles
            if b.finding.disposition != Disposition.NO_ACTION
            and not repo.list_decisions(store, b.finding.id)
        ]
        if undecided:
            raise DecisionError(f"{len(undecided)} finding(s) still need a decision.")
        repo.set_status(store, run_id, RunStatus.COMPLETED, actor=reviewer)
