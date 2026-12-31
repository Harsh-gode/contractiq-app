"""Turns model judgments into verdicts. Numbers and rule references are decided here, in code."""

import unicodedata
from dataclasses import dataclass, field

from app.domain.enums import Topic, Verdict
from app.domain.models import (
    Comparison,
    NumericCheck,
    NumericFact,
    Playbook,
    PlaybookRule,
    ReadingOutcome,
)
from app.validation.numeric import compare, evaluate_readings

FACT_LABELS = {
    "notice_days": "termination notice",
    "renewal_notice_days": "renewal notice",
    "payment_days": "payment period",
    "cap_months": "liability cap",
}


JUDGED = {
    Verdict.COMPLIANT: "The assessment agent judged that this text meets {}.",
    Verdict.NON_COMPLIANT: "The assessment agent judged that this text does not meet {}.",
    Verdict.NEEDS_CLARIFICATION: "The assessment agent could not tell whether this text meets {}.",
}


@dataclass
class Resolution:
    verdict: Verdict
    notes: list[str] = field(default_factory=list)
    comparisons: list[Comparison] = field(default_factory=list)
    readings: list[ReadingOutcome] = field(default_factory=list)


def describe(c: Comparison) -> str:
    limit = "at least" if c.operator == "MIN" else "at most"
    result = "meets the limit" if c.passed else "does not meet the limit"
    return (
        f"The {FACT_LABELS[c.fact]} is {c.actual} {c.unit}; "
        f"the limit is {limit} {c.threshold}. This {result}."
    )


def resolve_verdict(
    rule: PlaybookRule | None, facts: list[NumericFact], judged: Verdict | None
) -> Resolution:
    """Combine the model's judgment with the rule's checks.

    `judged` counts only for qualitative conditions. It can never override a number.
    """
    if rule is None:
        return Resolution(Verdict.UNMAPPED, ["No playbook rule covers this text."])

    if rule.clarification is not None:
        readings = evaluate_readings(rule, facts)
        notes = ["The playbook rule is unclear, so ContractIQ does not choose a reading."]
        if not readings:
            notes.append("No cap in months could be read from the clause.")
        return Resolution(Verdict.NEEDS_CLARIFICATION, notes, readings=readings)

    numeric = [c for c in rule.checks if isinstance(c, NumericCheck)]
    results = [compare(c, facts) for c in numeric]
    comparisons = [r for r in results if r is not None]
    notes = [describe(c) for c in comparisons]

    if any(not c.passed for c in comparisons):
        verdict = Verdict.NON_COMPLIANT
    elif len(comparisons) < len(numeric):
        notes.append("A number the rule depends on could not be confirmed in the quoted text.")
        verdict = Verdict.NEEDS_CLARIFICATION
    elif len(numeric) == len(rule.checks):
        verdict = Verdict.COMPLIANT
    elif judged in (Verdict.COMPLIANT, Verdict.NON_COMPLIANT):
        verdict = judged
    else:
        verdict = Verdict.NEEDS_CLARIFICATION
    return Resolution(verdict, notes, comparisons)


def tidy(text: str) -> str:
    """Model text without control characters. Empty if it holds no letter or digit, because a
    dash, spaces or invisible characters explain nothing."""
    kept = "".join(c for c in text if c in "\n\t" or unicodedata.category(c) != "Cc").strip()
    return kept if any(c.isalnum() for c in kept) else ""


def explain(
    rule: PlaybookRule | None, judged: Verdict, resolution: Resolution, rationale: str
) -> str:
    """The finding's summary. Never empty, and it says only what is known: code's own notes, the
    agent's reason, or that a reason is missing."""
    verdict, notes, rationale = resolution.verdict, list(resolution.notes), tidy(rationale)
    if rule is not None and judged == Verdict.UNMAPPED and verdict == Verdict.NEEDS_CLARIFICATION:
        if rule.clarification is None:
            notes.append(
                f"This finding falls under {rule.id}, but the assessment agent answered that no "
                "playbook rule applies. A person must compare the quoted text with the rule."
            )
        if rationale:
            notes.append(f"The agent's reason: {rationale}")
    elif judged == verdict or rule is None or rule.clarification:
        if not rationale:
            if rule is not None and not notes:
                notes.append(JUDGED[verdict].format(rule.id))
            rationale = "The assessment agent gave no reason for this result."
        notes.append(rationale)
    # Otherwise code overruled the agent. Its reason would argue for the wrong verdict.
    return " ".join(notes) or "This result has no explanation. Check the quoted text yourself."


def choose_rule(
    playbook: Playbook, topic: Topic, claimed_id: str | None, retrieved_ids: set[str]
) -> tuple[PlaybookRule | None, bool, str]:
    """Accept a rule reference only if that rule was given to the agent.

    Returns the rule to apply, whether the reference was sound, and an explanation.
    """
    mapped = next(iter(playbook.for_topic(topic)), None)
    claimed = playbook.rule(claimed_id) if claimed_id else None
    if claimed is not None and claimed_id in retrieved_ids:
        return claimed, True, f"{claimed_id} is a playbook rule that the agent was given."
    if claimed_id is not None:
        why = "was never given to it" if claimed else "does not exist in the playbook"
        return mapped, False, f"The agent cited {claimed_id}, which {why}."
    if mapped is not None:
        return mapped, False, f"The agent cited no rule, but {mapped.id} covers this topic."
    return None, True, "The playbook has no rule on this topic."
