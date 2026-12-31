"""A synthetic contract, written for these tests, that deviates from all seven rules."""

import hashlib
from dataclasses import dataclass, field

from app.store import repository as repo
from app.store.memory import Store
from app.domain.enums import CheckName, RunStatus, Topic, Verdict
from app.domain.models import (
    Clause,
    ContractDocument,
    Finding,
    FindingBundle,
    NumericFact,
    Provision,
    Redline,
    RiskExplanation,
    Run,
    SourceSpan,
    ValidationCheck,
)
from app.pipeline.disposition import decide
from app.playbook.loader import load_playbook
from app.validation.numeric import evaluate_readings


@dataclass
class Case:
    topic: Topic
    text: str
    verdict: Verdict
    rule_id: str | None = None
    facts: dict[str, int] = field(default_factory=dict)
    fix: str | None = None
    inputs: list[str] = field(default_factory=list)


CASES = {
    "liability": Case(
        Topic.LIABILITY_CAP, "Supplier's liability is limited to 3 months of fees.",
        Verdict.NEEDS_CLARIFICATION, "P-01", {"cap_months": 3},
        "Supplier's liability is limited to 12 months of fees.",
    ),
    "termination": Case(
        Topic.TERMINATION_CONVENIENCE, "Either party may leave on 7 days' written notice.",
        Verdict.NON_COMPLIANT, "P-02", {"notice_days": 7},
        "Either party may leave on 30 days' written notice.",
    ),
    "renewal": Case(
        Topic.AUTO_RENEWAL, "The term renews yearly unless notice is given 10 days before.",
        Verdict.NON_COMPLIANT, "P-03", {"renewal_notice_days": 10},
        "The term renews yearly unless notice is given 30 days before, without penalty.",
    ),
    "data": Case(
        Topic.DATA_OWNERSHIP, "Supplier owns all data processed under this contract.",
        Verdict.NON_COMPLIANT, "P-04", {},
        "Customer owns all data processed under this contract.",
    ),
    "indemnity": Case(
        Topic.INDEMNIFICATION, "Only Customer gives an indemnity.",
        Verdict.NON_COMPLIANT, "P-05", {}, "Each party indemnifies the other.",
    ),
    "payment": Case(
        Topic.PAYMENT_TERMS, "Invoices are payable within 15 days.",
        Verdict.NON_COMPLIANT, "P-06", {"payment_days": 15},
        "Invoices are payable within 30 days.",
    ),
    "law": Case(
        Topic.GOVERNING_LAW, "The law of Supplier's home state applies.",
        Verdict.NON_COMPLIANT, "P-07", {},
        "The law of {{jurisdiction}} applies.", ["jurisdiction"],
    ),
    "confidentiality": Case(
        Topic.CONFIDENTIALITY, "Each party keeps the other's information secret.",
        Verdict.UNMAPPED,
    ),
    "general": Case(
        Topic.GENERAL, "This is the entire contract between the parties.", Verdict.UNMAPPED
    ),
}


def make_contract() -> ContractDocument:
    text, clauses = "", []
    for name, case in CASES.items():
        clauses.append(Clause(id=name, start=len(text), end=len(text) + len(case.text)))
        text += case.text + "\n"
    return ContractDocument(
        owner_id="tester",
        filename="synthetic.txt",
        sha256=hashlib.sha256(text.encode()).hexdigest(),
        canonical_text=text,
        clauses=clauses,
    )


def make_provision(contract: ContractDocument, run_id: str, name: str) -> Provision:
    case, clause = CASES[name], next(c for c in contract.clauses if c.id == name)
    return Provision(
        run_id=run_id,
        topic=case.topic,
        evidence=SourceSpan(clause_id=name, start=clause.start, end=clause.end, text=case.text),
        facts=[NumericFact(name=k, value=v) for k, v in case.facts.items()],
    )


def make_bundle(
    provision: Provision, name: str, failing: tuple[CheckName, ...] = ()
) -> FindingBundle:
    case, playbook = CASES[name], load_playbook()
    rule = playbook.rule(case.rule_id) if case.rule_id else None
    finding_id = f"finding-{provision.run_id}-{name}"
    ambiguous = rule is not None and rule.clarification is not None

    redlines = []
    if case.fix:
        redlines.append(
            Redline(
                finding_id=finding_id,
                reading_id="FLOOR" if ambiguous else None,
                original=provision.evidence,
                replacement_text=case.fix,
                explanation="Aligns the clause with the playbook.",
                required_inputs=case.inputs,
            )
        )

    def check(kind: CheckName, redline_id: str | None = None) -> ValidationCheck:
        return ValidationCheck(
            finding_id=finding_id, redline_id=redline_id, check=kind,
            method="MODEL" if kind == CheckName.BLIND_VERDICT else "CODE",
            passed=kind not in failing, detail="test",
        )

    checks = [check(CheckName.QUOTE_GROUNDED), check(CheckName.BLIND_VERDICT)]
    if rule:
        checks.append(check(CheckName.RULE_RETRIEVED))
    for r in redlines:
        checks += [check(CheckName.REDLINE_RULE, r.id), check(CheckName.REDLINE_SCOPE, r.id)]

    disposition, reasons = decide(case.verdict, rule, redlines, checks)
    finding = Finding(
        id=finding_id,
        run_id=provision.run_id,
        provision_id=provision.id,
        rule_id=case.rule_id,
        playbook_version=playbook.version,
        verdict=case.verdict,
        severity=rule.severity if rule else None,
        disposition=disposition,
        escalation_reasons=reasons,
        explanation=RiskExplanation(
            summary="test", severity_basis=rule.severity_basis if rule else None
        ),
        reading_outcomes=evaluate_readings(rule, provision.facts) if rule else [],
    )
    return FindingBundle(finding=finding, redlines=redlines, checks=checks)


def start_run(store: Store) -> tuple[ContractDocument, Run]:
    contract = make_contract()
    repo.save_contract(store, contract)
    run = Run(contract_id=contract.id, playbook_version=load_playbook().version)
    repo.create_run(store, run)
    return contract, run


def seed_reviewable_run(store: Store) -> tuple[Run, dict[str, FindingBundle]]:
    contract, run = start_run(store)
    bundles = {}
    for name in CASES:
        provision = make_provision(contract, run.id, name)
        repo.save_provision(store, provision)
        bundles[name] = make_bundle(provision, name)
        repo.save_bundle(store, bundles[name], load_playbook())
    advance_to_review(store, run.id)
    return run, bundles


def advance_to_review(store: Store, run_id: str) -> None:
    for status in ("EXTRACTING", "ASSESSING", "REDLINING", "VALIDATING", "AWAITING_REVIEW"):
        with store.transaction():
            repo.set_status(store, run_id, RunStatus(status))
