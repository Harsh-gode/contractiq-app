"""Reads and writes of review state. Stage results, findings, status changes and decisions
each add an audit event in the same transaction. Evidence is verified against the contract."""

from datetime import datetime, timedelta

from app.auth.guests import expires_at
from app.domain.enums import RunStatus, Verdict
from app.domain.models import (
    AuditEvent,
    ContractDocument,
    FindingBundle,
    Guest,
    Playbook,
    Provision,
    ReviewDecision,
    Run,
    StageExecution,
    now,
)
from app.pipeline.disposition import decide
from app.store.memory import IntegrityError, Store
from app.validation.evidence import verify_span


class NotFoundError(LookupError):
    pass


NEXT_STATUS = {
    RunStatus.QUEUED: {RunStatus.EXTRACTING},
    RunStatus.EXTRACTING: {RunStatus.ASSESSING},
    RunStatus.ASSESSING: {RunStatus.REDLINING, RunStatus.VALIDATING},
    RunStatus.REDLINING: {RunStatus.VALIDATING},
    RunStatus.VALIDATING: {RunStatus.REDLINING, RunStatus.AWAITING_REVIEW},
    RunStatus.AWAITING_REVIEW: {RunStatus.COMPLETED},
}


def add_audit(
    store: Store,
    run_id: str,
    actor: str,
    event_type: str,
    entity_id: str | None = None,
    payload: dict | None = None,
) -> None:
    with store.transaction():
        event = AuditEvent(
            id=store.next_id("audit"), run_id=run_id, at=now(), actor=actor,
            event_type=event_type, entity_id=entity_id, payload=payload or {},
        )
        store.add("audit", event)


# --- Contracts and runs ---------------------------------------------------


def save_contract(store: Store, contract: ContractDocument) -> None:
    store.add("contracts", contract)


def get_contract(store: Store, contract_id: str) -> ContractDocument:
    contract = store.get("contracts", contract_id)
    if contract is None:
        raise NotFoundError(f"contract {contract_id} not found")
    return contract


def create_run(store: Store, run: Run) -> None:
    if run.status != RunStatus.QUEUED:
        raise IntegrityError("a new run must be QUEUED")
    with store.transaction():
        get_contract(store, run.contract_id)
        store.add("runs", run)
        add_audit(store, run.id, "system", "RUN_CREATED", run.id)


def get_run(store: Store, run_id: str) -> Run:
    run = store.get("runs", run_id)
    if run is None:
        raise NotFoundError(f"run {run_id} not found")
    return run


def set_status(
    store: Store,
    run_id: str,
    status: RunStatus,
    actor: str = "system",
    error: str | None = None,
    **failure,
) -> None:
    """Move a run along an allowed step, or to FAILED."""
    with store.transaction():
        run = get_run(store, run_id)
        current = run.status
        can_fail = current not in (RunStatus.COMPLETED, RunStatus.FAILED)
        failing = status == RunStatus.FAILED and can_fail
        if status not in NEXT_STATUS.get(current, set()) and not failing:
            raise IntegrityError(f"run cannot move from {current} to {status}")
        store.replace_run(run.model_copy(update={"status": status, "error": error, **failure}))
        add_audit(
            store, run_id, actor, "RUN_STATUS_CHANGED", run_id,
            {"from": current, "to": status, "error": error},
        )


def list_runs(store: Store, owner_id: str, limit: int = 50) -> list[tuple[Run, str]]:
    """One user's runs, newest first, each with its contract's filename."""
    names = {c.id: c.filename for c in store.where("contracts", owner_id=owner_id)}
    runs = [run for run in store.where("runs") if run.contract_id in names]
    return [(run, names[run.contract_id]) for run in runs[::-1][:limit]]


def count_usage_since(store: Store, moment: datetime) -> int:
    return sum(use.at >= moment for use in store.where("usage"))


def last_run(store: Store, contract_id: str) -> Run | None:
    return next(iter(store.where("runs", contract_id=contract_id)[::-1]), None)


# --- Ownership, deletion and recovery ---------------------------------------
# Another user's record is reported as missing, so its existence is not revealed.


def own_contract(store: Store, user_id: str, contract_id: str) -> ContractDocument:
    contract = get_contract(store, contract_id)
    if contract.owner_id != user_id:
        raise NotFoundError(f"contract {contract_id} not found")
    return contract


def own_run(store: Store, user_id: str, run_id: str) -> Run:
    run = get_run(store, run_id)
    if get_contract(store, run.contract_id).owner_id != user_id:
        raise NotFoundError(f"run {run_id} not found")
    return run


def own_finding(store: Store, user_id: str, finding_id: str) -> None:
    finding = store.get("findings", finding_id)
    if finding is None or _owner(store, finding.run_id) != user_id:
        raise NotFoundError(f"finding {finding_id} not found")


def _owner(store: Store, run_id: str) -> str | None:
    return get_contract(store, get_run(store, run_id).contract_id).owner_id


def is_active(run: Run) -> bool:
    return run.status in NEXT_STATUS and run.status != RunStatus.AWAITING_REVIEW


def delete_contract(store: Store, contract_id: str) -> None:
    """Remove a contract and everything made from it."""
    with store.transaction():
        runs = store.where("runs", contract_id=contract_id)
        if any(is_active(run) for run in runs):
            raise IntegrityError("A review of this contract is running. Stop it first.")
        for run in runs:
            findings = store.where("findings", run_id=run.id)
            for finding in findings:
                for table in ("redlines", "checks", "decisions"):
                    store.remove(table, [r.id for r in store.where(table, finding_id=finding.id)])
            for table in ("findings", "provisions", "stages", "audit"):
                store.remove(table, [r.id for r in store.where(table, run_id=run.id)])
        store.remove("runs", [run.id for run in runs])
        remove_answers(store, contract_id)
        store.remove("contracts", [contract_id])


def _delete_contracts_of(store: Store, owner_id: str) -> None:
    for contract in store.where("contracts", owner_id=owner_id):
        delete_contract(store, contract.id)


def delete_guest(store: Store, guest: Guest) -> None:
    """End a guest session and remove everything in it."""
    with store.transaction():
        _delete_contracts_of(store, guest.owner_id)
        store.remove("guests", [guest.id])


def has_active_run(store: Store, owner_id: str) -> bool:
    owned = {c.id for c in store.where("contracts", owner_id=owner_id)}
    return any(run.contract_id in owned and is_active(run) for run in store.where("runs"))


def delete_user(store: Store, user_id: str) -> None:
    with store.transaction():
        _delete_contracts_of(store, user_id)
        store.remove("sessions", [s.id for s in store.where("sessions", user_id=user_id)])
        store.remove("users", [user_id])


def remove_answers(store: Store, contract_id: str) -> None:
    store.remove("answers", [a.id for a in store.where("answers", contract_id=contract_id)])


def purge(store: Store, days: int) -> int:
    """Delete contracts past the retention period, expired sessions, and guests whose session ended,
    with all their data. 0 days keeps the contracts of accounts."""
    moment = now()
    store.remove("sessions", [s.id for s in store.where("sessions") if s.expires_at <= moment])
    store.remove(
        "usage", [u.id for u in store.where("usage") if u.at < moment - timedelta(days=2)]
    )
    for guest in store.where("guests"):
        with store.transaction():  # a review that is running is left to finish
            if expires_at(guest) <= moment and not has_active_run(store, guest.owner_id):
                delete_guest(store, guest)
    removed = 0
    for contract in store.where("contracts") if days else []:
        old = contract.uploaded_at < moment - timedelta(days=days)
        if old and not any(is_active(r) for r in store.where("runs", contract_id=contract.id)):
            delete_contract(store, contract.id)
            removed += 1
    return removed


CUT_OFF = "The server restarted during this review. Finished steps were kept."


def recover(store: Store) -> int:
    """After a restart no review is running, so close those that were cut off."""
    cut_off = [run for run in store.where("runs") if is_active(run)]
    for run in cut_off:
        with store.transaction():
            set_status(
                store, run.id, RunStatus.FAILED, error_code="interrupted", retryable=True,
                error=CUT_OFF,
            )
            store.remove("usage", [run.id])
    return len(cut_off)


# --- Pipeline output ------------------------------------------------------


def save_stage(store: Store, stage: StageExecution) -> None:
    with store.transaction():
        get_run(store, stage.run_id)
        store.add("stages", stage)
        add_audit(
            store, stage.run_id, stage.actor, f"STAGE_{stage.status}", stage.id,
            {"stage": stage.stage, "model": stage.model, "error": stage.error},
        )


def list_stages(store: Store, run_id: str) -> list[StageExecution]:
    return store.where("stages", run_id=run_id)


def save_provision(store: Store, provision: Provision) -> None:
    contract = get_contract(store, get_run(store, provision.run_id).contract_id)
    verify_span(contract, provision.evidence)
    store.add("provisions", provision)


def list_provisions(store: Store, run_id: str) -> list[Provision]:
    return store.where("provisions", run_id=run_id)


def _check_bundle(store: Store, bundle: FindingBundle, playbook: Playbook) -> None:
    finding = bundle.finding
    run = get_run(store, finding.run_id)
    if not finding.playbook_version == run.playbook_version == playbook.version:
        raise IntegrityError("finding, run and playbook versions differ")

    rule = None
    if finding.rule_id is not None:
        rule = playbook.rule(finding.rule_id)
        if rule is None:
            raise IntegrityError(f"rule {finding.rule_id} does not exist in the playbook")
        if finding.severity != rule.severity:
            raise IntegrityError("severity must come from the playbook")
        if rule.clarification and finding.verdict in (Verdict.COMPLIANT, Verdict.NON_COMPLIANT):
            raise IntegrityError(f"rule {rule.id} is ambiguous and cannot give a firm verdict")

    if finding.provision_id is not None:
        provisions = {p.id for p in list_provisions(store, run.id)}
        if finding.provision_id not in provisions:
            raise IntegrityError("provision does not belong to this run")

    contract = get_contract(store, run.contract_id)
    readings = {r.id for r in rule.clarification.readings} if rule and rule.clarification else set()
    if any(o.reading_id not in readings for o in finding.reading_outcomes):
        raise IntegrityError("unknown rule reading")
    for redline in bundle.redlines:
        if redline.finding_id != finding.id:
            raise IntegrityError("redline belongs to another finding")
        verify_span(contract, redline.original)
        if (redline.reading_id is not None or readings) and redline.reading_id not in readings:
            raise IntegrityError("a redline for an ambiguous rule must name its reading")

    redline_ids = {r.id for r in bundle.redlines}
    for check in bundle.checks:
        if check.finding_id != finding.id:
            raise IntegrityError("check belongs to another finding")
        if check.redline_id is not None and check.redline_id not in redline_ids:
            raise IntegrityError("check references an unknown redline")

    expected = decide(finding.verdict, rule, bundle.redlines, bundle.checks)
    if (finding.disposition, set(finding.escalation_reasons)) != (expected[0], set(expected[1])):
        raise IntegrityError(f"disposition does not follow policy; expected {expected}")


def save_results(
    store: Store, run_id: str, bundles: list[FindingBundle], playbook: Playbook
) -> None:
    """Save every finding and open the run for review, or change nothing."""
    with store.transaction():
        for bundle in bundles:
            _write_bundle(store, bundle, playbook)
        set_status(store, run_id, RunStatus.AWAITING_REVIEW)


def save_bundle(store: Store, bundle: FindingBundle, playbook: Playbook) -> None:
    with store.transaction():
        _write_bundle(store, bundle, playbook)


def _write_bundle(store: Store, bundle: FindingBundle, playbook: Playbook) -> None:
    finding = bundle.finding
    _check_bundle(store, bundle, playbook)
    store.add("findings", finding)
    for redline in bundle.redlines:
        store.add("redlines", redline)
    for check in bundle.checks:
        store.add("checks", check)
    add_audit(
        store, finding.run_id, "system", "FINDING_RECORDED", finding.id,
        {
            "rule_id": finding.rule_id,
            "verdict": finding.verdict,
            "disposition": finding.disposition,
            "escalation_reasons": finding.escalation_reasons,
            "checks": [
                {"check": c.check, "method": c.method, "passed": c.passed}
                for c in bundle.checks
            ],
        },
    )


def get_bundle(store: Store, finding_id: str) -> FindingBundle:
    finding = store.get("findings", finding_id)
    if finding is None:
        raise NotFoundError(f"finding {finding_id} not found")
    return FindingBundle(
        finding=finding,
        redlines=store.where("redlines", finding_id=finding_id),
        checks=store.where("checks", finding_id=finding_id),
    )


def list_bundles(store: Store, run_id: str) -> list[FindingBundle]:
    get_run(store, run_id)
    return [get_bundle(store, f.id) for f in store.where("findings", run_id=run_id)]


# --- Decisions and audit --------------------------------------------------


def add_decision(store: Store, decision: ReviewDecision) -> None:
    get_bundle(store, decision.finding_id)
    store.add("decisions", decision)


def list_decisions(store: Store, finding_id: str) -> list[ReviewDecision]:
    """Oldest first. The last one applies."""
    return store.where("decisions", finding_id=finding_id)


def list_audit(store: Store, run_id: str) -> list[AuditEvent]:
    get_run(store, run_id)
    return store.where("audit", run_id=run_id)
