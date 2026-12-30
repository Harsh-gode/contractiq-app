"""Schemas the LLM fills in. Treat every value as untrusted until code checks it."""

from typing import Literal

from pydantic import BaseModel, ConfigDict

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


class AssessmentOutput(AgentOutput):
    rule_id: str | None
    verdict: Literal[
        Verdict.COMPLIANT, Verdict.NON_COMPLIANT, Verdict.UNMAPPED, Verdict.NEEDS_CLARIFICATION
    ]
    rationale: str


class RedlineOutput(AgentOutput):
    replacement_text: str
    explanation: str


class BlindVerdictOutput(AgentOutput):
    """Validator output, produced without seeing the assessor's verdict."""

    quote_supports_topic: bool
    facts: list[ExtractedFact]
    rule_id: str | None
    verdict: Literal[
        Verdict.COMPLIANT, Verdict.NON_COMPLIANT, Verdict.UNMAPPED, Verdict.NEEDS_CLARIFICATION
    ]
    rationale: str


class RedlineReviewOutput(AgentOutput):
    facts: list[ExtractedFact]
    satisfies_rule: bool
    changes_unrelated_terms: bool
    rationale: str
