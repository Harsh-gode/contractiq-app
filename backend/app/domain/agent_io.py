"""Schemas the LLM fills in. Treat every value as untrusted until code checks it."""

from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    ValidationError,
    ValidatorFunctionWrapHandler,
    WrapValidator,
)

from app.domain.enums import Topic, Verdict


class AgentOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ExtractedFact(AgentOutput):
    name: Literal["notice_days", "renewal_notice_days", "payment_days", "cap_months"]
    value: int


class ExtractedProvision(AgentOutput):
    clause_id: str
    topic: Topic
    quote: str
    facts: list[ExtractedFact]


class ExtractionOutput(AgentOutput):
    provisions: list[ExtractedProvision]


AgentVerdict = Literal[
    Verdict.COMPLIANT, Verdict.NON_COMPLIANT, Verdict.UNMAPPED, Verdict.NEEDS_CLARIFICATION
]


# Each answer below covers several items. `ref` says which one, and code checks that every item
# was answered exactly once.


def _usable(items: Any, validate: ValidatorFunctionWrapHandler) -> list:
    """Every item must still be valid. A bad one is left out, so it is asked for again like any
    missing item, instead of costing its neighbours their answers."""
    if not isinstance(items, list):
        return validate(items)
    good: list = []
    for item in items:
        try:
            good += validate([item])
        except ValidationError:
            continue
    return good if good or not items else validate(items)


class AssessmentItem(AgentOutput):
    ref: str
    rule_id: str | None
    verdict: AgentVerdict
    rationale: str


class AssessmentOutput(AgentOutput):
    items: Annotated[list[AssessmentItem], WrapValidator(_usable)]


class RedlineItem(AgentOutput):
    ref: str
    replacement_text: str
    explanation: str


class RedlineOutput(AgentOutput):
    items: Annotated[list[RedlineItem], WrapValidator(_usable)]


class BlindVerdictItem(AgentOutput):
    """Validator output, produced without seeing the assessor's verdict."""

    ref: str
    quote_supports_topic: bool
    facts: list[ExtractedFact]
    rule_id: str | None
    verdict: AgentVerdict
    rationale: str


class BlindVerdictOutput(AgentOutput):
    items: Annotated[list[BlindVerdictItem], WrapValidator(_usable)]


class RedlineReviewItem(AgentOutput):
    ref: str
    facts: list[ExtractedFact]
    satisfies_rule: bool
    changes_unrelated_terms: bool
    rationale: str


class RedlineReviewOutput(AgentOutput):
    items: Annotated[list[RedlineReviewItem], WrapValidator(_usable)]
