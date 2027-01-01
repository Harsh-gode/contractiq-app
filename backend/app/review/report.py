"""The Contract Risk Intelligence Report. Built from stored records only; no model is called."""

from collections import Counter
from datetime import datetime
from typing import Literal

from app.store import repository as repo
from app.store.memory import Store
from app.domain.enums import (
    CheckName,
    Disposition,
    EscalationReason,
    RunStatus,
    Severity,
    Topic,
    Verdict,
)
from app.domain.models import FindingBundle, Playbook, Record, ReviewDecision, now


class Recommendation(Record):
    reading_id: str | None
    text: str


class ReportItem(Record):
    finding_id: str
    clause: str | None
    topic: Topic
    evidence: str | None
    verdict: Verdict
    severity: Severity | None
    disposition: Disposition
    escalation_reasons: list[EscalationReason]
    uncertain: list[EscalationReason]  # the reasons that mean the result itself is in doubt
    summary: str
    recommendations: list[Recommendation]
    checks_total: int
    failed_checks: list[CheckName]
    decision: ReviewDecision | None


class RuleRow(Record):
    rule_id: str
    topic: Topic
    text: str
    severity: Severity
    clarification: str | None
    items: list[ReportItem]


class RiskReport(Record):
    run_id: str
    filename: str
    status: RunStatus
    generated_at: datetime
    playbook_version: str
    overall_risk: Literal["HIGH", "MEDIUM", "LOW"]
    overall_reason: str
    verdict_counts: dict[str, int]
    clauses_reviewed: int
    high_risks: int
    medium_risks: int
    redlines: int
    escalated: int
    decided: int
    needing_decision: int
    checks_passed: int
    checks_total: int
    rules: list[RuleRow]
    unmapped: list[ReportItem]
    not_assessed: list[str]
    limitations: list[str]


UNCERTAIN = {
    EscalationReason.QUOTE_NOT_GROUNDED,
    EscalationReason.RULE_AMBIGUOUS,
    EscalationReason.PROVISION_AMBIGUOUS,
    EscalationReason.ASSESSMENT_INCOMPLETE,
    EscalationReason.VALIDATOR_DISAGREES,
    EscalationReason.POSSIBLE_RULE_MISSED,
}
LIMITATIONS = [
    "ContractIQ gives AI-assisted analysis to support a human reviewer. It is not legal advice and "
    "does not replace a qualified lawyer.",
    "The review covers only the rules in the playbook named above. A contract can carry risks that "
    "no rule covers.",
    "Quotes, numbers and rule references are checked in code. Judgments about meaning come from an "
    "AI model and can be wrong, even when two agents agree.",
    "Page numbers follow the uploaded PDF. Text inside images is not read.",
]
OPEN = (Verdict.NON_COMPLIANT, Verdict.NEEDS_CLARIFICATION, Verdict.NOT_ADDRESSED)


def _overall(bundles: list[FindingBundle]) -> tuple[str, str]:
    """The highest severity among rules not shown to be met. Decisions do not lower it."""
    issues = [b.finding for b in bundles if b.finding.verdict in OPEN]
    if not issues:
        return "LOW", "Every playbook rule was assessed as met."
    level = "HIGH" if any(f.severity == Severity.HIGH for f in issues) else "MEDIUM"
    rules = sorted({f.rule_id for f in issues if level == "MEDIUM" or f.severity == Severity.HIGH})
    return level, (
        f"{len(rules)} {level.lower()}-severity rule(s) are breached, unclear or not addressed "
        f"in the contract as received: {', '.join(rules)}."
    )


def _risks(bundles: list[FindingBundle], severity: Severity) -> int:
    return sum(b.finding.verdict in OPEN and b.finding.severity == severity for b in bundles)


def build_report(store: Store, run_id: str, playbook: Playbook) -> RiskReport:
    run = repo.get_run(store, run_id)
    if run.status not in (RunStatus.AWAITING_REVIEW, RunStatus.COMPLETED):
        raise repo.IntegrityError("The report is available once the analysis has finished.")
    contract = repo.get_contract(store, run.contract_id)
    provisions = {p.id: p for p in repo.list_provisions(store, run_id)}
    clauses = {c.id: c for c in contract.clauses}
    bundles = repo.list_bundles(store, run_id)

    def item(bundle: FindingBundle) -> ReportItem:
        finding = bundle.finding
        provision = provisions.get(finding.provision_id)
        clause = clauses[provision.evidence.clause_id] if provision else None
        label = None
        if clause:
            page = contract.page_at(provision.evidence.start)
            parts = (clause.number, clause.heading, f"(page {page})" if page else None)
            label = " ".join(p for p in parts if p) or None
        decisions = repo.list_decisions(store, finding.id)
        return ReportItem(
            finding_id=finding.id,
            clause=label,
            topic=provision.topic if provision else playbook.rule(finding.rule_id).topic,
            evidence=provision.evidence.text if provision else None,
            verdict=finding.verdict,
            severity=finding.severity,
            disposition=finding.disposition,
            escalation_reasons=finding.escalation_reasons,
            uncertain=[r for r in finding.escalation_reasons if r in UNCERTAIN],
            summary=finding.explanation.summary,
            recommendations=[
                Recommendation(reading_id=r.reading_id, text=r.replacement_text)
                for r in bundle.redlines
            ],
            checks_total=len(bundle.checks),
            failed_checks=[c.check for c in bundle.checks if not c.passed],
            decision=decisions[-1] if decisions else None,
        )

    by_rule: dict[str | None, list[ReportItem]] = {}
    for bundle in bundles:
        by_rule.setdefault(bundle.finding.rule_id, []).append(item(bundle))
    needing = [b for b in bundles if b.finding.disposition != Disposition.NO_ACTION]
    decided = [b for b in needing if repo.list_decisions(store, b.finding.id)]
    checks = [c for b in bundles for c in b.checks]
    overall, reason = _overall(bundles)
    return RiskReport(
        run_id=run_id,
        filename=contract.filename,
        status=run.status,
        generated_at=now(),
        playbook_version=run.playbook_version,
        overall_risk=overall,
        overall_reason=reason,
        verdict_counts=dict(Counter(str(b.finding.verdict) for b in bundles)),
        clauses_reviewed=sum(c.kind == "CLAUSE" for c in contract.clauses),
        high_risks=_risks(bundles, Severity.HIGH),
        medium_risks=_risks(bundles, Severity.MEDIUM),
        redlines=sum(len(b.redlines) for b in bundles),
        escalated=sum(b.finding.disposition == Disposition.ESCALATE for b in bundles),
        decided=len(decided),
        needing_decision=len(needing),
        checks_passed=sum(c.passed for c in checks),
        checks_total=len(checks),
        rules=[
            RuleRow(
                rule_id=r.id, topic=r.topic, text=r.text, severity=r.severity,
                clarification=r.clarification.background if r.clarification else None,
                items=by_rule.get(r.id, []),
            )
            for r in playbook.rules
        ],
        unmapped=by_rule.get(None, []),
        not_assessed=[
            contract.canonical_text[c.start : c.end]
            for c in contract.clauses
            if c.kind == "PREAMBLE"
        ],
        limitations=LIMITATIONS,
    )


