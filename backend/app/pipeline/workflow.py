"""The review workflow as a LangGraph state graph.

    extract -> verify_evidence -> assess -> redline -> validate -> finalize
       ^______________|             |          ^_________|
       once, if quotes fail         |______________^
                                    if nothing needs a redline

Models read and draft. Quotes, numbers, rule references and routing are decided in code.
"""

import contextvars
import logging
import time
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, ConfigDict, ValidationError

from app.agents.agents import AgentCall, Agents, Draft, clause_contexts
from app.core.observability import Tracer
from app.store import repository as repo
from app.store.memory import Store
from app.domain.agent_io import (
    AssessmentItem,
    BlindVerdictItem,
    ExtractedFact,
    ExtractedProvision,
    RedlineReviewItem,
)
from app.domain.enums import CheckName, Disposition, RunStatus, Severity, Topic, Verdict
from app.domain.models import (
    Comparison,
    ContractDocument,
    Finding,
    FindingBundle,
    NumericCheck,
    NumericFact,
    Playbook,
    PlaybookRule,
    Provision,
    QualitativeCheck,
    ReadingOutcome,
    Redline,
    RiskExplanation,
    RuleReading,
    StageExecution,
    ValidationCheck,
    new_id,
)
from app.pipeline.batching import Batch, halve, make_batches, make_groups
from app.pipeline.compliance import choose_rule, explain, resolve_verdict, tidy
from app.pipeline.disposition import decide
from app.pipeline.topics import possible_rules
from app.validation.evidence import locate_quote, make_span, uncovered_sentences
from app.validation.numeric import compare, numbers_in, supported_facts

log = logging.getLogger(__name__)

MAX_SPLITS = 2  # how often a batch that fails is divided before giving up
# Quotes and clauses in one request. With the prompt, the playbook and the longest possible answer,
# this stays below 8,000 tokens, Groq's base limit for a minute.
GROUP_CHARS = 6_500
GROUP = 10
HIGH_GROUP = 3


STAGE_NAMES = {
    "extract": "extraction",
    "verify_evidence": "evidence_check",
    "assess": "assessment",
    "redline": "redline",
    "finalize": "finalisation",
}


class WorkflowError(RuntimeError):
    """The run cannot continue. The message is shown to the user."""


@dataclass(frozen=True)
class Reply[T]:
    """What an agent said about one item, or why there is nothing."""

    answer: T | None = None
    error: str = ""


class Stage(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DraftSlot(Stage):
    """One redline to write. An ambiguous rule has a slot per reading that needs a change."""

    reading_id: str | None = None
    redline: Redline | None = None
    checks: list[ValidationCheck] = []
    problems: list[str] = []


class ReviewItem(Stage):
    """Everything known about one provision as it moves through the stages."""

    finding_id: str
    provision: Provision
    rule_id: str | None
    verdict: Verdict
    summary: str
    comparisons: list[Comparison] = []
    readings: list[ReadingOutcome] = []
    checks: list[ValidationCheck] = []
    slots: list[DraftSlot] = []


class ReviewState(TypedDict, total=False):
    run_id: str
    contract: ContractDocument
    extractions: list[tuple[Batch, list[ExtractedProvision]]]
    extraction_attempts: int
    problems: dict[int, list[str]]  # by position in `extractions`
    provisions: list[Provision]
    evidence_notes: dict[str, tuple[bool, str]]
    items: list[ReviewItem]
    revisions: int


class ReviewWorkflow:
    def __init__(
        self,
        store: Store,
        agents: Agents,
        playbook: Playbook,
        tracer: Tracer,
        concurrency: int = 6,
        batch_chars: int = 6_000,
        progress: Callable[[int, int], None] = lambda done, total: None,
    ) -> None:
        self._store = store
        self._agents = agents
        self._playbook = playbook
        self._tracer = tracer
        self._concurrency = concurrency
        self._batch_chars = batch_chars
        self._progress = progress
        self.seconds: dict[str, float] = {}  # time spent in each finished stage so far
        self.stage = ""  # the one running now
        self.rounds: dict[str, int] = {}  # how often each stage was started
        self._graph = self._build()

    def run(self, run_id: str, contract: ContractDocument) -> None:
        with self._tracer.observe("contract-review", "chain", run_id=run_id) as span:
            state = self._graph.invoke(
                {
                    "run_id": run_id,
                    "contract": contract,
                    "problems": {},
                    "extraction_attempts": 0,
                    "revisions": 0,
                }
            )
            verdicts = [str(i.verdict) for i in state["items"]]
            span.update(metadata={"run_id": run_id, "verdicts": ", ".join(verdicts)})

    def _build(self):
        graph = StateGraph(ReviewState)
        for name, node in {
            "extract": self._extract,
            "verify_evidence": self._verify_evidence,
            "assess": self._assess,
            "redline": self._redline,
            "validate": self._validate,
            "finalize": self._finalize,
        }.items():
            graph.add_node(name, self._traced(name, node))
        graph.add_edge(START, "extract")
        graph.add_edge("extract", "verify_evidence")
        graph.add_conditional_edges(
            "verify_evidence",
            lambda s: "extract" if s["problems"] else "assess",
            ["extract", "assess"],
        )
        graph.add_conditional_edges(
            "assess",
            lambda s: "redline" if any(i.slots for i in s["items"]) else "validate",
            ["redline", "validate"],
        )
        graph.add_edge("redline", "validate")
        graph.add_conditional_edges(
            "validate",
            lambda s: "redline" if s["revisions"] < 2 and _rejected(s["items"]) else "finalize",
            ["redline", "finalize"],
        )
        graph.add_edge("finalize", END)
        return graph.compile()

    def _traced(self, name: str, node: Callable[[ReviewState], dict]):
        def wrapped(state: ReviewState) -> dict:
            with self._tracer.observe(f"stage.{name}", "chain"):
                if name == "validate":  # times its two parts itself
                    return node(state)
                with self._timed(STAGE_NAMES[name]):
                    return node(state)

        return wrapped

    @contextmanager
    def _timed(self, stage: str) -> Iterator[None]:
        """Add up the time of a stage, over every round. A stage that fails counts as well."""
        started = time.perf_counter()
        self.rounds[stage] = self.rounds.get(stage, 0) + 1
        self.stage = stage
        try:
            yield
        finally:
            spent = time.perf_counter() - started
            self.seconds[stage] = self.seconds.get(stage, 0.0) + spent

    # --- Nodes ------------------------------------------------------------

    def _extract(self, state: ReviewState) -> dict:
        attempt = state["extraction_attempts"] + 1
        if attempt == 1:
            self._status(state["run_id"], RunStatus.EXTRACTING)
            extractions = self._extract_all(state["run_id"], state["contract"])
        else:
            # Only the batches with problems are sent again. If that fails, the first answer
            # stays and the coverage check adds whatever it missed.
            extractions = list(state["extractions"])
            again = sorted(state["problems"])
            calls = self._parallel(
                [
                    lambda i=i: self._agents.extract(
                        state["run_id"], state["contract"], extractions[i][0], state["problems"][i]
                    )
                    for i in again
                ]
            )
            for i, call in zip(again, calls, strict=True):
                if call.result:
                    extractions[i] = (extractions[i][0], call.result.parsed.provisions)
        return {"extractions": extractions, "extraction_attempts": attempt}

    def _extract_all(
        self, run_id: str, contract: ContractDocument
    ) -> list[tuple[Batch, list[ExtractedProvision]]]:
        """Read every batch. One that fails is divided; if that fails too, the review stops."""
        done: list[tuple[Batch, list[ExtractedProvision]]] = []
        waiting = make_batches(contract, self._batch_chars)
        for split in range(MAX_SPLITS + 1):
            calls = self._parallel(
                [lambda b=b: self._agents.extract(run_id, contract, b, []) for b in waiting]
            )
            failed = []
            for batch, call in zip(waiting, calls, strict=True):
                if call.result:
                    done.append((batch, call.result.parsed.provisions))
                    continue
                halves = halve(contract, batch) if split < MAX_SPLITS else []
                if not halves:
                    raise WorkflowError(
                        f"The clause extraction agent failed: {call.error}. No review was made, "
                        "because part of the contract would have been missing."
                    )
                failed += halves
            if not failed:
                break
            waiting = failed
        return sorted(done, key=lambda item: item[0][0].start)

    def _verify_evidence(self, state: ReviewState) -> dict:
        """Match every quote to the contract, and make sure no sentence was skipped."""
        started = time.perf_counter()
        contract, run_id = state["contract"], state["run_id"]
        clauses = {c.id: c for c in contract.clauses if c.kind == "CLAUSE"}
        final = state["extraction_attempts"] > 1
        provisions: list[Provision] = []
        notes: dict[str, tuple[bool, str]] = {}
        problems: dict[int, list[str]] = {}

        def add(topic: Topic, span, facts: list[ExtractedFact], grounded: bool, note: str):
            if any(p.evidence == span and p.topic == topic for p in provisions):
                return
            claimed = [NumericFact(name=f.name, value=f.value) for f in facts if f.value >= 0]
            provision = Provision(
                run_id=run_id,
                topic=topic,
                evidence=span,
                facts=supported_facts(claimed, span.text),
            )
            provisions.append(provision)
            notes[provision.id] = (grounded, note)

        failed: list[ExtractedProvision] = []
        for index, (_, extracted_provisions) in enumerate(state["extractions"]):
            for extracted in extracted_provisions:
                clause = clauses.get(extracted.clause_id)
                span = locate_quote(contract, clause, extracted.quote) if clause else None
                if span is None:
                    failed.append(extracted)
                    where = f"clause {extracted.clause_id}"
                    problems.setdefault(index, []).append(
                        f"This quote was not found exactly once in {where}: {extracted.quote}"
                    )
                else:
                    note = "The quote matches the contract exactly."
                    add(extracted.topic, span, extracted.facts, True, note)

        if final:
            # Show the reviewer the real clause rather than a quote that could not be found.
            for extracted in failed:
                clause = clauses.get(extracted.clause_id)
                # In a very long clause the coverage check below points at the exact sentences.
                if clause and clause.end - clause.start <= self._batch_chars:
                    span = make_span(contract, clause, clause.start, clause.end)
                    note = "The agent's quote was not found, so the whole clause is shown."
                    add(extracted.topic, span, extracted.facts, False, note)

        for clause in clauses.values():
            covered = [p.evidence for p in provisions if p.evidence.clause_id == clause.id]
            for sentence in uncovered_sentences(contract, clause, covered):
                if final:
                    note = "No agent covered this sentence, so it was added by the coverage check."
                    add(Topic.OTHER, sentence, [], True, note)
                else:
                    index = next(
                        i
                        for i, (batch, _) in enumerate(state["extractions"])
                        for part in batch
                        if part.clause.id == clause.id and sentence.start < part.end
                    )
                    problems.setdefault(index, []).append(
                        f"Not covered in clause {clause.id}: {sentence.text}"
                    )
            if final and not any(p.evidence.clause_id == clause.id for p in provisions):
                span = make_span(contract, clause, clause.start, clause.end)
                add(Topic.OTHER, span, [], True, "Added by the coverage check.")

        output = {
            "provisions": len(provisions),
            "batches": len(state["extractions"]),
            "problems": [p for found in problems.values() for p in found],
        }
        self._code_stage(run_id, "evidence_verification", started, output)
        if problems and not final:
            return {"problems": problems}

        provisions.sort(key=lambda p: (p.evidence.start, p.evidence.end))
        with self._store.transaction():
            for provision in provisions:
                repo.save_provision(self._store, provision)
        return {"problems": {}, "provisions": provisions, "evidence_notes": notes}

    def _assess(self, state: ReviewState) -> dict:
        run_id, contract = state["run_id"], state["contract"]
        self._status(run_id, RunStatus.ASSESSING)
        provisions = state["provisions"]
        answers = self._ask_each(
            provisions,
            lambda group: self._agents.assess(run_id, contract, group),
            self._groups(contract, provisions, lambda p: p),
        )
        return {
            "items": [
                self._assessed_item(p, answer, state["evidence_notes"][p.id])
                for p, answer in zip(provisions, answers, strict=True)
            ]
        }

    def _assessed_item(
        self, provision: Provision, reply: Reply[AssessmentItem], evidence: tuple[bool, str]
    ) -> ReviewItem:
        finding_id = new_id()
        answer = reply.answer
        retrieved = {r.id for r in self._playbook.rules} if answer else set()
        rule, sound, detail = choose_rule(
            self._playbook, provision.topic, answer.rule_id if answer else None, retrieved
        )
        judged = answer.verdict if answer else None
        resolution = resolve_verdict(rule, provision.facts, judged)

        checks = [
            _check(finding_id, CheckName.QUOTE_GROUNDED, "CODE", *evidence),
            _check(finding_id, CheckName.RULE_RETRIEVED, "CODE", sound, detail),
        ]
        if answer is None:
            why = f"The assessment agent gave no usable answer: {reply.error}."
            checks.append(_check(finding_id, CheckName.ASSESSMENT_COMPLETED, "CODE", False, why))
            summary = " ".join([*resolution.notes, why])
        else:
            summary = explain(rule, judged, resolution, answer.rationale)
        if rule is None and (near := possible_rules(self._playbook, provision.evidence.text)):
            names = " and ".join(r.id for r in near)
            why = (
                f"No rule was applied, but this text uses wording that {names} is about. "
                "A person must compare them."
            )
            checks.append(_check(finding_id, CheckName.TOPIC_MATCH, "CODE", False, why))
            summary = f"{why} {summary}"

        readings = [r.reading_id for r in resolution.readings if r.verdict == Verdict.NON_COMPLIANT]
        slots = [DraftSlot(reading_id=r) for r in readings]
        if resolution.verdict == Verdict.NON_COMPLIANT:
            slots = [DraftSlot()]
        return ReviewItem(
            finding_id=finding_id,
            provision=provision,
            rule_id=rule.id if rule else None,
            verdict=resolution.verdict,
            summary=summary,
            comparisons=resolution.comparisons,
            readings=resolution.readings,
            checks=checks,
            slots=slots,
        )

    def _redline(self, state: ReviewState) -> dict:
        run_id, contract = state["run_id"], state["contract"]
        self._status(run_id, RunStatus.REDLINING)
        items = [i.model_copy(deep=True) for i in state["items"]]
        work = [
            (item, slot)
            for item in items
            for slot in item.slots
            if slot.redline is None or not _slot_passed(slot)
        ]
        drafts = [
            Draft(i.provision, self._requirement(i, s), tuple(s.problems)) for i, s in work
        ]
        answers = self._ask_each(
            drafts,
            lambda group: self._agents.redline(run_id, contract, group),
            self._groups(contract, drafts, lambda d: d.provision),
        )
        for (item, slot), answer in zip(work, answers, strict=True):
            slot.checks, slot.problems = [], []
            if answer.answer is None:
                slot.redline = None
                slot.problems = [f"No usable draft was returned: {answer.error}."]
                continue
            text = tidy(answer.answer.replacement_text)
            try:
                slot.redline = Redline(
                    finding_id=item.finding_id,
                    reading_id=slot.reading_id,
                    original=item.provision.evidence,
                    replacement_text=text,
                    # A good draft is kept even if the agent did not explain it.
                    explanation=tidy(answer.answer.explanation)
                    or f"Drafted to meet {item.rule_id}. The agent gave no explanation.",
                    required_inputs=_placeholders(text),
                )
            except ValueError:
                slot.redline = None
                slot.problems = ["The draft was empty or did not change the original text."]
        return {"items": items, "revisions": state["revisions"] + 1}

    def _validate(self, state: ReviewState) -> dict:
        run_id, contract = state["run_id"], state["contract"]
        self._status(run_id, RunStatus.VALIDATING)
        items = [i.model_copy(deep=True) for i in state["items"]]

        unjudged = [
            i for i in items if not any(c.check == CheckName.BLIND_VERDICT for c in i.checks)
        ]
        drafts = [
            (i, s) for i in items for s in i.slots if s.redline is not None and not s.checks
        ]
        # High-severity terms are judged in small groups, so each gets more of the model's attention.
        high = [i for i, item in enumerate(unjudged) if self._is_high(item)]
        rest = [i for i in range(len(unjudged)) if i not in high]
        provisions = [i.provision for i in unjudged]
        groups = self._groups(contract, provisions, lambda p: p, high, HIGH_GROUP)
        groups += self._groups(contract, provisions, lambda p: p, rest)
        with self._timed("second_check"):
            verdicts = self._ask_each(
                provisions, lambda group: self._agents.validate(run_id, contract, group), groups
            )
        for item, answer in zip(unjudged, verdicts, strict=True):
            item.checks.append(self._blind_check(item, answer))

        proposed = [
            Draft(i.provision, self._requirement(i, s), replacement=s.redline.replacement_text)
            for i, s in drafts
        ]
        with self._timed("redline_check"):
            reviews = self._ask_each(
                proposed,
                lambda group: self._agents.validate_redline(run_id, contract, group),
                self._groups(contract, proposed, lambda d: d.provision),
            )
        for (item, slot), answer in zip(drafts, reviews, strict=True):
            slot.checks = self._redline_checks(contract, item, slot, answer)
            slot.problems = [c.detail for c in slot.checks if not c.passed]
        return {"items": items}

    def _finalize(self, state: ReviewState) -> dict:
        run_id = state["run_id"]
        bundles = [self._safe_bundle(run_id, item) for item in state["items"]]
        applied = {i.rule_id for i in state["items"]}
        for rule in self._playbook.rules:
            if rule.id not in applied:
                bundles.append(self._silent_bundle(run_id, rule))
        repo.save_results(self._store, run_id, bundles, self._playbook)
        return {}

    # --- Checks -----------------------------------------------------------

    def _blind_check(
        self, item: ReviewItem, reply: Reply[BlindVerdictItem]
    ) -> ValidationCheck:
        """Compare the validator's own reading with the first one. Numbers are settled in code."""

        def result(passed: bool, detail: str) -> ValidationCheck:
            return _check(item.finding_id, CheckName.BLIND_VERDICT, "MODEL", passed, detail)

        answer = reply.answer
        if answer is None:
            return result(False, f"The validator gave no usable answer: {reply.error}.")
        if not answer.quote_supports_topic:
            return result(False, f"The validator doubts the evidence. {answer.rationale}")
        if answer.rule_id != item.rule_id:
            theirs = answer.rule_id or "no rule"
            ours = item.rule_id or "no rule"
            return result(
                False, f"The validator applied {theirs}, not {ours}. {answer.rationale}"
            )
        rule = self._rule(item)
        facts = _facts(answer.facts, item.provision.evidence.text)
        verdict = resolve_verdict(rule, facts, answer.verdict).verdict
        if verdict != item.verdict:
            return result(False, f"The validator reached {verdict}. {answer.rationale}")
        return result(True, "The validator independently reached the same rule and verdict.")

    def _redline_checks(
        self,
        contract: ContractDocument,
        item: ReviewItem,
        slot: DraftSlot,
        reply: Reply[RedlineReviewItem],
    ) -> list[ValidationCheck]:
        redline, rule = slot.redline, self._rule(item)
        text = redline.replacement_text

        def check(name: CheckName, method: str, passed: bool, detail: str) -> ValidationCheck:
            return _check(item.finding_id, name, method, passed, detail, redline.id)

        clause = next(c for c in contract.clauses if c.id == redline.original.clause_id)
        source = contract.canonical_text[clause.start : clause.end]
        allowed = numbers_in(source) | numbers_in(rule.text)
        invented = sorted(numbers_in(text) - allowed)
        missing = [f"{{{{{n}}}}}" for n in rule.required_inputs if f"{{{{{n}}}}}" not in text]
        extra = [n for n in redline.required_inputs if n not in rule.required_inputs]
        faults = []
        if invented:
            faults.append(f"It adds numbers found in neither the clause nor the rule: {invented}.")
        if missing:
            faults.append(f"It settles something only a person may decide. Use {missing}.")
        if extra:
            faults.append(f"It leaves unexpected placeholders: {extra}.")
        checks = [
            check(
                CheckName.REDLINE_SCOPE, "CODE", not faults,
                " ".join(faults) or "It adds no unsupported numbers or unexpected placeholders.",
            )
        ]
        numeric = self._numeric_checks(rule, slot.reading_id)

        answer = reply.answer
        if answer is None:
            why = f"The redline validator gave no usable answer: {reply.error}."
            checks.append(check(CheckName.REDLINE_RULE, "MODEL", False, why))
            checks.append(check(CheckName.REDLINE_SCOPE, "MODEL", False, why))
            return checks

        reason = tidy(answer.rationale) or "The redline validator gave no reason."
        if numeric:
            results = [compare(c, _facts(answer.facts, text)) for c in numeric]
            passed = all(r is not None and r.passed for r in results)
            limits = "; ".join(_limit(c) for c in numeric)
            detail = f"The new wording {'meets' if passed else 'does not clearly meet'}: {limits}."
            checks.append(check(CheckName.REDLINE_RULE, "CODE", passed, detail))
        checks.append(
            check(CheckName.REDLINE_RULE, "MODEL", answer.satisfies_rule, reason)
        )
        checks.append(
            check(
                CheckName.REDLINE_SCOPE, "MODEL", not answer.changes_unrelated_terms,
                reason,
            )
        )
        return checks

    # --- Helpers ----------------------------------------------------------

    def _rule(self, item: ReviewItem) -> PlaybookRule | None:
        return self._playbook.rule(item.rule_id) if item.rule_id else None

    @staticmethod
    def _reading(rule: PlaybookRule, reading_id: str) -> RuleReading:
        return next(r for r in rule.clarification.readings if r.id == reading_id)

    def _numeric_checks(self, rule: PlaybookRule, reading_id: str | None) -> list[NumericCheck]:
        if reading_id:
            return [self._reading(rule, reading_id).check]
        return [c for c in rule.checks if isinstance(c, NumericCheck)]

    def _requirement(self, item: ReviewItem, slot: DraftSlot) -> dict:
        """What the new wording must satisfy. The drafter and its validator both see this."""
        rule = self._rule(item)
        if slot.reading_id:
            text = self._reading(rule, slot.reading_id).description
        else:
            text = rule.text
        questions = [c.question for c in rule.checks if isinstance(c, QualitativeCheck)]
        limits = [_limit(c) for c in self._numeric_checks(rule, slot.reading_id)]
        return {
            "requirement": {"rule_text": text, "conditions": limits + questions},
            "required_inputs": rule.required_inputs,
        }

    def _safe_bundle(self, run_id: str, item: ReviewItem) -> FindingBundle:
        """One finding that cannot be recorded as it is must not end the review, and must not
        vanish. It goes to a person with its evidence, rule and severity, and without a verdict."""
        try:
            return self._bundle(run_id, item)
        except ValidationError as exc:
            # Only the fields: the values can hold contract text.
            fields = sorted({".".join(map(str, e["loc"])) or e["type"] for e in exc.errors()})
            log.error("Run %s: finding %s was reduced, bad %s", run_id, item.finding_id, fields)
        rule = self._rule(item)
        why = "ContractIQ could not record the result for this text, so a person must assess it."
        failed = _check(item.finding_id, CheckName.ASSESSMENT_COMPLETED, "CODE", False, why)
        reduced = item.model_copy(
            update={
                "verdict": Verdict.NEEDS_CLARIFICATION if rule else Verdict.UNMAPPED,
                "summary": " ".join(filter(None, [why, tidy(item.summary)])),
                "readings": item.readings if rule and rule.clarification else [],
                "checks": [*item.checks, failed],
                "slots": [],
            }
        )
        return self._bundle(run_id, reduced)

    def _bundle(self, run_id: str, item: ReviewItem) -> FindingBundle:
        rule = self._rule(item)
        redlines = [s.redline for s in item.slots if s.redline is not None]
        checks = item.checks + [c for s in item.slots if s.redline for c in s.checks]
        disposition, reasons = decide(item.verdict, rule, redlines, checks)
        finding = Finding(
            id=item.finding_id,
            run_id=run_id,
            provision_id=item.provision.id,
            rule_id=item.rule_id,
            playbook_version=self._playbook.version,
            verdict=item.verdict,
            severity=rule.severity if rule else None,
            disposition=disposition,
            escalation_reasons=reasons,
            explanation=RiskExplanation(
                summary=item.summary,
                severity_basis=rule.severity_basis if rule else None,
                comparisons=item.comparisons,
            ),
            reading_outcomes=item.readings,
        )
        checks += _escalation_check(finding, rule)
        return FindingBundle(finding=finding, redlines=redlines, checks=checks)

    def _silent_bundle(self, run_id: str, rule: PlaybookRule) -> FindingBundle:
        disposition, reasons = decide(Verdict.NOT_ADDRESSED, rule, [], [])
        return FindingBundle(
            finding=Finding(
                run_id=run_id,
                provision_id=None,
                rule_id=rule.id,
                playbook_version=self._playbook.version,
                verdict=Verdict.NOT_ADDRESSED,
                severity=rule.severity,
                disposition=disposition,
                escalation_reasons=reasons,
                explanation=RiskExplanation(
                    summary="No wording on this topic was found in the contract.",
                    severity_basis=rule.severity_basis,
                ),
            )
        )

    def _status(self, run_id: str, status: RunStatus) -> None:
        with self._store.transaction():
            repo.set_status(self._store, run_id, status)

    def _code_stage(self, run_id: str, stage: str, started: float, output: dict) -> None:
        repo.save_stage(
            self._store,
            StageExecution(
                run_id=run_id, stage=stage, actor="system", status="SUCCEEDED", input={},
                output=output, duration_ms=int((time.perf_counter() - started) * 1000),
            ),
        )

    def _is_high(self, item: ReviewItem) -> bool:
        rule = self._rule(item)
        return rule is not None and rule.severity == Severity.HIGH

    def _groups(
        self,
        contract: ContractDocument,
        items: list,
        provision_of: Callable[[Any], Provision],
        chosen: list[int] | None = None,
        max_items: int = GROUP,
    ) -> list[list[int]]:
        """Positions of the items that share a request."""

        def size(indexes: list[int]) -> int:
            provisions = [provision_of(items[i]) for i in indexes]
            context = clause_contexts(contract, provisions)
            drafts = [getattr(items[i], "replacement", None) or "" for i in indexes]
            quotes = [p.evidence.text for p in provisions]
            return sum(map(len, [*context.values(), *quotes, *drafts]))

        positions = list(range(len(items))) if chosen is None else chosen
        return make_groups(positions, size, GROUP_CHARS, max_items)

    def _ask_each(
        self, items: list, ask: Callable[[list], AgentCall], groups: list[list[int]]
    ) -> list[Reply]:
        """One reply per item. Items left out or answered twice are asked again, and a group that
        fails is divided, a fixed number of times. What is still missing is reported as such."""
        replies: list[Reply] = [Reply(error="it was not asked")] * len(items)
        for _ in range(MAX_SPLITS + 1):
            if not groups:
                break
            calls = self._parallel(
                [lambda g=g: ask([(f"p{i + 1}", items[i]) for i in g]) for g in groups]
            )
            again: list[list[int]] = []
            for group, call in zip(groups, calls, strict=True):
                if call.result is None:
                    for i in group:
                        replies[i] = Reply(error=call.error)
                    if len(group) > 1:
                        middle = len(group) // 2
                        again += [group[:middle], group[middle:]]
                    continue
                found = call.result.parsed.items
                missing = []
                for i in group:
                    own = [f for f in found if f.ref == f"p{i + 1}"]
                    if len(own) == 1:
                        replies[i] = Reply(own[0])
                    else:
                        replies[i] = Reply(error="the agent did not answer for this term")
                        missing.append(i)
                if missing:
                    again.append(missing)
            groups = again
        return replies

    def _parallel(self, tasks: Iterable[Callable[[], AgentCall]]) -> list[AgentCall]:
        """Run agent calls at once. The store is written to only from this thread."""
        tasks = list(tasks)
        self._progress(0, len(tasks))
        with ThreadPoolExecutor(self._concurrency) as pool:
            # Copying the context keeps each call under the right parent in the trace.
            futures = [pool.submit(contextvars.copy_context().run, task) for task in tasks]
            try:
                calls = []
                for future in futures:
                    calls.append(future.result())
                    self._progress(len(calls), len(tasks))
                    repo.save_stage(self._store, calls[-1].record)
                return calls
            except BaseException:
                pool.shutdown(wait=False, cancel_futures=True)
                raise


def _check(
    finding_id: str,
    name: CheckName,
    method: str,
    passed: bool,
    detail: str,
    redline_id: str | None = None,
) -> ValidationCheck:
    return ValidationCheck(
        finding_id=finding_id, redline_id=redline_id, check=name, method=method,
        passed=passed, detail=detail,
    )


def _escalation_check(finding: Finding, rule: PlaybookRule | None) -> list[ValidationCheck]:
    """Confirm, separately from the policy code, that a mandatory escalation was kept."""
    if rule is None:
        return []
    causes = []
    if rule.severity == Severity.HIGH:
        causes.append("the rule is high severity")
    if rule.clarification is not None:
        causes.append("the rule is unclear")
    if rule.mandates_escalation and finding.verdict == Verdict.NON_COMPLIANT:
        causes.append("the playbook requires it")
    if not causes:
        return []
    if finding.disposition != Disposition.ESCALATE:
        raise WorkflowError("A mandatory escalation was lost, so the review was stopped.")
    detail = f"Escalated to a person because {' and '.join(causes)}."
    return [_check(finding.id, CheckName.ESCALATION_KEPT, "CODE", True, detail)]


def _facts(facts: list[ExtractedFact], text: str) -> list[NumericFact]:
    claimed = [NumericFact(name=f.name, value=f.value) for f in facts if f.value >= 0]
    return supported_facts(claimed, text)


def _limit(check: NumericCheck) -> str:
    limit = "at least" if check.operator == "MIN" else "at most"
    return f"{check.fact} must be {limit} {check.threshold} {check.unit}"


def _placeholders(text: str) -> list[str]:
    names = [part.split("}}")[0].strip() for part in text.split("{{")[1:]]
    return list(dict.fromkeys(n for n in names if n))


def _slot_passed(slot: DraftSlot) -> bool:
    return bool(slot.checks) and all(c.passed for c in slot.checks)


def _rejected(items: list[ReviewItem]) -> bool:
    return any(not _slot_passed(s) for i in items for s in i.slots)
