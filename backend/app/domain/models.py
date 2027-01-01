"""Stored records. Model-facing schemas live in agent_io.py, so an LLM can never
set an ID, an offset, a severity, a disposition or an approval."""

from datetime import UTC, datetime
from typing import Annotated, Literal, Self
from uuid import uuid4

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from app.domain.enums import (
    CheckName,
    Disposition,
    EscalationReason,
    ReviewAction,
    RunStatus,
    Severity,
    Topic,
    Verdict,
)

NonEmpty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
# Contract text is never stripped: offsets depend on every character.
Verbatim = Annotated[str, StringConstraints(min_length=1)]


def new_id() -> str:
    return str(uuid4())


def now() -> datetime:
    return datetime.now(UTC)


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# --- Accounts -------------------------------------------------------------


class User(Record):
    id: str = Field(default_factory=new_id)
    email: NonEmpty
    name: NonEmpty
    password_hash: NonEmpty
    created_at: datetime = Field(default_factory=now)


class Session(Record):
    id: str  # a hash of the token, which only the browser holds
    user_id: str
    expires_at: datetime


class Guest(Record):
    """A visitor without an account. Nothing about the person is stored."""

    id: str  # a hash of the token, which only the browser holds
    owner_id: str = Field(default_factory=new_id)  # owns the guest's contracts
    created_at: datetime = Field(default_factory=now)
    seen_at: datetime = Field(default_factory=now)
    run_ids: list[str] = []  # reviews started, for the daily limit


class Usage(Record):
    """One review counted towards the daily limit. It outlives the review and names nobody."""

    id: str  # the run ID
    at: datetime = Field(default_factory=now)


# --- Contract -------------------------------------------------------------


class Clause(Record):
    id: NonEmpty
    kind: Literal["PREAMBLE", "CLAUSE"] = "CLAUSE"  # a preamble is shown, not assessed
    number: str | None = None
    heading: str | None = None
    start: int = Field(ge=0)
    end: int

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.end <= self.start:
            raise ValueError("clause end must be after start")
        return self


class PageStart(Record):
    """Where a page begins in the canonical text. Only PDFs have pages."""

    page: int = Field(ge=1)
    start: int = Field(ge=0)


class ContractDocument(Record):
    id: str = Field(default_factory=new_id)
    owner_id: str | None = None  # nobody can open a contract without an owner
    filename: NonEmpty
    sha256: NonEmpty
    canonical_text: Verbatim
    clauses: list[Clause] = Field(min_length=1)
    pages: list[PageStart] = []
    warnings: list[str] = []  # what the reader should check in the extracted text
    uploaded_at: datetime = Field(default_factory=now)

    @model_validator(mode="after")
    def _clauses_fit(self) -> Self:
        if len({c.id for c in self.clauses}) != len(self.clauses):
            raise ValueError("clause ids must be unique")
        if any(c.end > len(self.canonical_text) for c in self.clauses):
            raise ValueError("clause extends past the contract text")
        return self

    def page_at(self, offset: int) -> int | None:
        return max((p.page for p in self.pages if p.start <= offset), default=None)


class SourceSpan(Record):
    """An exact slice of the contract. `verify_span` proves it matches the source."""

    clause_id: NonEmpty
    start: int = Field(ge=0)
    end: int
    text: Verbatim

    @model_validator(mode="after")
    def _length_matches(self) -> Self:
        if self.end - self.start != len(self.text):
            raise ValueError("span offsets do not match the text length")
        return self


class NumericFact(Record):
    name: Literal["notice_days", "renewal_notice_days", "payment_days", "cap_months"]
    value: int = Field(ge=0)


class Provision(Record):
    id: str = Field(default_factory=new_id)
    run_id: str
    topic: Topic
    evidence: SourceSpan
    facts: list[NumericFact] = []


# --- Playbook -------------------------------------------------------------


class NumericCheck(Record):
    kind: Literal["NUMERIC"] = "NUMERIC"
    fact: Literal["notice_days", "renewal_notice_days", "payment_days", "cap_months"]
    operator: Literal["MIN", "MAX"]
    threshold: int
    unit: NonEmpty


class QualitativeCheck(Record):
    kind: Literal["QUALITATIVE"] = "QUALITATIVE"
    question: NonEmpty


class RuleReading(Record):
    id: NonEmpty
    description: NonEmpty
    check: NumericCheck


class RuleClarification(Record):
    background: NonEmpty  # shown to reviewers, never to agents
    questions: list[NonEmpty] = Field(min_length=1)
    readings: list[RuleReading] = Field(min_length=2)
    source_refs: list[NonEmpty] = Field(min_length=1)


class PlaybookRule(Record):
    id: NonEmpty
    topic: Topic
    text: NonEmpty  # verbatim from the source
    rationale: NonEmpty  # verbatim from the source
    severity: Severity  # ContractIQ configuration
    severity_basis: NonEmpty  # ContractIQ configuration
    mandates_escalation: bool
    required_inputs: list[NonEmpty] = []  # facts only a person can supply
    checks: list[Annotated[NumericCheck | QualitativeCheck, Field(discriminator="kind")]]
    clarification: RuleClarification | None = None

    @model_validator(mode="after")
    def _checks_or_clarification(self) -> Self:
        if bool(self.checks) == bool(self.clarification):
            raise ValueError("a rule has either checks or an open clarification")
        return self


class Playbook(Record):
    version: NonEmpty
    source: NonEmpty
    note: str = ""
    rules: list[PlaybookRule] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique(self) -> Self:
        if len({r.id for r in self.rules}) != len(self.rules):
            raise ValueError("rule ids must be unique")
        return self

    def rule(self, rule_id: str) -> PlaybookRule | None:
        return next((r for r in self.rules if r.id == rule_id), None)

    def for_topic(self, topic: Topic) -> list[PlaybookRule]:
        return [r for r in self.rules if r.topic == topic]


# --- Findings -------------------------------------------------------------


class Comparison(Record):
    """One numeric comparison made in code, kept so the verdict can be explained."""

    fact: str
    actual: int
    operator: Literal["MIN", "MAX"]
    threshold: int
    unit: str
    passed: bool


class ReadingOutcome(Record):
    reading_id: NonEmpty
    verdict: Literal[Verdict.COMPLIANT, Verdict.NON_COMPLIANT]
    comparison: Comparison


class RiskExplanation(Record):
    """What a reviewer needs to see why a finding was classified as it was."""

    summary: NonEmpty
    severity_basis: str | None = None
    comparisons: list[Comparison] = []


class Finding(Record):
    id: str = Field(default_factory=new_id)
    run_id: str
    provision_id: str | None
    rule_id: str | None
    playbook_version: NonEmpty
    verdict: Verdict
    severity: Severity | None
    disposition: Disposition
    escalation_reasons: list[EscalationReason] = []
    explanation: RiskExplanation
    reading_outcomes: list[ReadingOutcome] = []

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        v, reasons = self.verdict, self.escalation_reasons
        if (self.provision_id is None) != (v == Verdict.NOT_ADDRESSED):
            raise ValueError("only NOT_ADDRESSED findings have no provision")
        if (self.rule_id is None) != (v == Verdict.UNMAPPED):
            raise ValueError("only UNMAPPED findings have no rule")
        if (self.severity is None) != (self.rule_id is None):
            raise ValueError("severity comes from a playbook rule")
        if (self.disposition == Disposition.ESCALATE) != bool(reasons):
            raise ValueError("ESCALATE needs reasons, and reasons need ESCALATE")
        if self.severity == Severity.HIGH and self.disposition != Disposition.ESCALATE:
            raise ValueError("HIGH severity findings must be escalated")
        if self.disposition == Disposition.AUTO_SUGGEST and v != Verdict.NON_COMPLIANT:
            raise ValueError("AUTO_SUGGEST is only for non-compliant findings")
        if self.disposition == Disposition.NO_ACTION and v != Verdict.COMPLIANT:
            raise ValueError("NO_ACTION is only for compliant findings")
        ambiguous = {
            EscalationReason.RULE_AMBIGUOUS,
            EscalationReason.PROVISION_AMBIGUOUS,
            EscalationReason.ASSESSMENT_INCOMPLETE,
        }
        if (v == Verdict.NEEDS_CLARIFICATION) != bool(ambiguous & set(reasons)):
            raise ValueError("NEEDS_CLARIFICATION must state what is ambiguous")
        if self.reading_outcomes and EscalationReason.RULE_AMBIGUOUS not in reasons:
            raise ValueError("reading outcomes only apply to ambiguous rules")
        return self


class Redline(Record):
    """A draft. It has no approval field: approval exists only as a ReviewDecision."""

    id: str = Field(default_factory=new_id)
    finding_id: str
    reading_id: str | None = None
    original: SourceSpan
    replacement_text: NonEmpty
    explanation: NonEmpty
    required_inputs: list[NonEmpty] = []

    @model_validator(mode="after")
    def _changes_something(self) -> Self:
        if self.replacement_text == self.original.text.strip():
            raise ValueError("a redline must change the original text")
        if ("{{" in self.replacement_text) != bool(self.required_inputs):
            raise ValueError("{{placeholders}} and required_inputs must appear together")
        return self


class ValidationCheck(Record):
    id: str = Field(default_factory=new_id)
    finding_id: str
    redline_id: str | None = None
    check: CheckName
    method: Literal["CODE", "MODEL"]
    passed: bool
    detail: NonEmpty

    @model_validator(mode="after")
    def _redline_checks_name_a_redline(self) -> Self:
        about_redline = self.check in (CheckName.REDLINE_RULE, CheckName.REDLINE_SCOPE)
        if about_redline != (self.redline_id is not None):
            raise ValueError("redline checks, and only those, reference a redline")
        return self


class FindingBundle(Record):
    """A finding with its drafts and checks; saved in one transaction."""

    finding: Finding
    redlines: list[Redline] = []
    checks: list[ValidationCheck] = []


# --- Human review and audit ----------------------------------------------


def _require_human(name: str) -> str:
    if name.lower() == "system" or name.lower().startswith("agent:"):
        raise ValueError("decisions must be made by a human reviewer")
    return name


Reviewer = Annotated[NonEmpty, AfterValidator(_require_human)]


class DecisionRequest(Record):
    reviewer: Reviewer
    action: ReviewAction
    redline_id: str | None = None
    final_text: NonEmpty | None = None
    selected_reading_id: str | None = None
    reason: NonEmpty | None = None


class CompleteRequest(Record):
    reviewer: Reviewer


class ReviewDecision(DecisionRequest):
    id: str = Field(default_factory=new_id)
    finding_id: str
    account: str | None = None  # who was signed in; the reviewer name is typed
    policy_warnings: list[str] = []
    decided_at: datetime = Field(default_factory=now)


class Run(Record):
    id: str = Field(default_factory=new_id)
    contract_id: str
    playbook_version: NonEmpty
    status: RunStatus = RunStatus.QUEUED
    error: str | None = None
    error_code: str | None = None
    retryable: bool = False
    retry_at: datetime | None = None  # a retry before this moment cannot succeed
    created_at: datetime = Field(default_factory=now)


class SavedAnswer(Record):
    """A finished agent answer, kept so that a stopped review can carry on. Removed at the end."""

    id: str
    contract_id: str
    answer: dict
    model: str
    input_tokens: int
    output_tokens: int


class StageExecution(Record):
    """Structured input and output of one stage or agent call."""

    id: str = Field(default_factory=new_id)
    run_id: str
    stage: NonEmpty
    actor: NonEmpty
    status: Literal["SUCCEEDED", "FAILED"]
    input: dict
    output: dict | None = None
    error: str | None = None
    provider: str | None = None
    model: str | None = None
    prompt_version: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    duration_ms: int = Field(ge=0)
    # For agent calls that reached the provider. Waiting and answering are parts of the duration.
    waiting_ms: int | None = None
    queued_ms: int | None = None  # the three parts of waiting
    limited_ms: int | None = None
    backing_off_ms: int | None = None
    answering_ms: int | None = None
    requests: int | None = None
    refused: int | None = None  # requests turned away because of a limit
    retries: int | None = None
    retry_reasons: dict[str, int] | None = None  # how many retries each reason caused
    cached_tokens: int | None = None
    estimated_tokens: int | None = None  # input and output expected before sending
    finished_at: datetime = Field(default_factory=now)


class AuditEvent(Record):
    id: int
    run_id: str
    at: datetime
    actor: str
    event_type: str
    entity_id: str | None
    payload: dict
