"""The review workflow as a LangGraph state graph.

    extract -> verify_evidence -> assess -> redline -> validate -> finalize
       ^______________|             |          ^_________|
       once, if quotes fail         |______________^
                                    if nothing needs a redline

Models read and draft. Quotes, numbers, rule references and routing are decided in code.
"""

import contextvars
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, ConfigDict

from app.agents.agents import AgentCall, Agents
from app.core.observability import Tracer
from app.store import repository as repo
from app.store.memory import Store
from app.domain.agent_io import (
    BlindVerdictOutput,
    ExtractedFact,
    ExtractedProvision,
    ExtractionOutput,
    RedlineReviewOutput,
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
from app.pipeline.compliance import choose_rule, resolve_verdict
from app.pipeline.disposition import decide
from app.validation.evidence import locate_quote, make_span, uncovered_sentences
from app.validation.numeric import compare, numbers_in, supported_facts


class WorkflowError(RuntimeError):
    """The run cannot continue. The message is shown to the user."""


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
    extraction: ExtractionOutput
    extraction_attempts: int
    problems: list[str]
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
    ) -> None:
        self._store = store
        self._agents = agents
        self._playbook = playbook
        self._tracer = tracer
        self._concurrency = concurrency
        self._graph = self._build()

    def run(self, run_id: str, contract: ContractDocument) -> None:
        with self._tracer.observe("contract-review", "chain", run_id=run_id) as span:
            state = self._graph.invoke(
                {
                    "run_id": run_id,
                    "contract": contract,
                    "problems": [],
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
                return node(state)

        return wrapped

    # --- Nodes ------------------------------------------------------------

    def _extract(self, state: ReviewState) -> dict:
        attempt = state["extraction_attempts"] + 1
        if attempt == 1:
            self._status(state["run_id"], RunStatus.EXTRACTING)
        call = self._agents.extract(state["run_id"], state["contract"], state["problems"])
        repo.save_stage(self._store, call.record)
        if call.result is None and attempt == 1:
            raise WorkflowError(f"The clause extraction agent failed: {call.error}.")
        extraction = call.result.parsed if call.result else state["extraction"]
        return {"extraction": extraction, "extraction_attempts": attempt}

    def _verify_evidence(self, state: ReviewState) -> dict:
        """Match every quote to the contract, and make sure no sentence was skipped."""
        started = time.perf_counter()
        contract, run_id = state["contract"], state["run_id"]
        clauses = {c.id: c for c in contract.clauses if c.kind == "CLAUSE"}
        final = state["extraction_attempts"] > 1
        provisions: list[Provision] = []
        notes: dict[str, tuple[bool, str]] = {}
        problems: list[str] = []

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
        for extracted in state["extraction"].provisions:
            clause = clauses.get(extracted.clause_id)
            span = locate_quote(contract, clause, extracted.quote) if clause else None
            if span is None:
                failed.append(extracted)
                where = f"clause {extracted.clause_id}"
                problems.append(f"This quote was not found exactly once in {where}: {extracted.quote}")
            else:
                note = "The quote matches the contract exactly."
                add(extracted.topic, span, extracted.facts, True, note)

        if final:
            # Show the reviewer the real clause rather than a quote that could not be found.
            for extracted in failed:
                if clause := clauses.get(extracted.clause_id):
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
                    problems.append(f"Not covered in clause {clause.id}: {sentence.text}")
            if final and not any(p.evidence.clause_id == clause.id for p in provisions):
                span = make_span(contract, clause, clause.start, clause.end)
                add(Topic.OTHER, span, [], True, "Added by the coverage check.")

        output = {"provisions": len(provisions), "problems": problems}
        self._code_stage(run_id, "evidence_verification", started, output)
        if problems and not final:
            return {"problems": problems}

        provisions.sort(key=lambda p: (p.evidence.start, p.evidence.end))
        with self._store.transaction():
            for provision in provisions:
                repo.save_provision(self._store, provision)
        return {"problems": [], "provisions": provisions, "evidence_notes": notes}

    def _assess(self, state: ReviewState) -> dict:
        run_id, contract = state["run_id"], state["contract"]
        self._status(run_id, RunStatus.ASSESSING)
        provisions = state["provisions"]
        calls = self._parallel(
            [lambda p=p: self._agents.assess(run_id, contract, p) for p in provisions]
        )
        return {
            "items": [
                self._assessed_item(p, call, state["evidence_notes"][p.id])
                for p, call in zip(provisions, calls, strict=True)
            ]
        }

    def _assessed_item(
        self, provision: Provision, call: AgentCall, evidence: tuple[bool, str]
    ) -> ReviewItem:
        finding_id = new_id()
        answer = call.result.parsed if call.result else None
        retrieved = {
            rule["rule_id"]
            for tool_call in (call.result.tool_calls if call.result else [])
            for rule in tool_call.output["rules"]
        }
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
            why = f"The assessment agent gave no usable answer: {call.error}."
            checks.append(_check(finding_id, CheckName.ASSESSMENT_COMPLETED, "CODE", False, why))
            summary = [why]
        else:
            # A rationale that argues for a verdict the code overruled would mislead.
            agrees = judged == resolution.verdict or rule is None or rule.clarification
            summary = [answer.rationale] if agrees else []

        readings = [r.reading_id for r in resolution.readings if r.verdict == Verdict.NON_COMPLIANT]
        slots = [DraftSlot(reading_id=r) for r in readings]
        if resolution.verdict == Verdict.NON_COMPLIANT:
            slots = [DraftSlot()]
        return ReviewItem(
            finding_id=finding_id,
            provision=provision,
            rule_id=rule.id if rule else None,
            verdict=resolution.verdict,
            summary=" ".join(resolution.notes + [s for s in summary if s.strip()]),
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
        calls = self._parallel(
            [
                lambda i=item, s=slot: self._agents.redline(
                    run_id, contract, i.provision, self._requirement(i, s), s.problems
                )
                for item, slot in work
            ]
        )
        for (item, slot), call in zip(work, calls, strict=True):
            slot.checks, slot.problems = [], []
            if call.result is None:
                slot.redline = None
                slot.problems = [f"No usable draft was returned: {call.error}."]
                continue
            text = call.result.parsed.replacement_text.strip()
            try:
                slot.redline = Redline(
                    finding_id=item.finding_id,
                    reading_id=slot.reading_id,
                    original=item.provision.evidence,
                    replacement_text=text,
                    explanation=call.result.parsed.explanation,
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
        calls = self._parallel(
            [lambda i=i: self._agents.validate(run_id, contract, i.provision) for i in unjudged]
            + [
                lambda i=i, s=s: self._agents.validate_redline(
                    run_id, contract, i.provision, self._requirement(i, s),
                    s.redline.replacement_text,
                )
                for i, s in drafts
            ]
        )
        for item, call in zip(unjudged, calls[: len(unjudged)], strict=True):
            item.checks.append(self._blind_check(item, call))
        for (item, slot), call in zip(drafts, calls[len(unjudged) :], strict=True):
            slot.checks = self._redline_checks(contract, item, slot, call)
            slot.problems = [c.detail for c in slot.checks if not c.passed]
        return {"items": items}

    def _finalize(self, state: ReviewState) -> dict:
        run_id = state["run_id"]
        bundles = [self._bundle(run_id, item) for item in state["items"]]
        applied = {i.rule_id for i in state["items"]}
        for rule in self._playbook.rules:
            if rule.id not in applied:
                bundles.append(self._silent_bundle(run_id, rule))
        repo.save_results(self._store, run_id, bundles, self._playbook)
        return {}

    # --- Checks -----------------------------------------------------------

    def _blind_check(
        self, item: ReviewItem, call: AgentCall[BlindVerdictOutput]
    ) -> ValidationCheck:
        """Compare the validator's own reading with the first one. Numbers are settled in code."""

        def result(passed: bool, detail: str) -> ValidationCheck:
            return _check(item.finding_id, CheckName.BLIND_VERDICT, "MODEL", passed, detail)

        if call.result is None:
            return result(False, f"The validator gave no usable answer: {call.error}.")
        answer = call.result.parsed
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
        call: AgentCall[RedlineReviewOutput],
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

        if call.result is None:
            why = f"The redline validator gave no usable answer: {call.error}."
            checks.append(check(CheckName.REDLINE_RULE, "MODEL", False, why))
            checks.append(check(CheckName.REDLINE_SCOPE, "MODEL", False, why))
            return checks

        answer = call.result.parsed
        if numeric:
            results = [compare(c, _facts(answer.facts, text)) for c in numeric]
            passed = all(r is not None and r.passed for r in results)
            limits = "; ".join(_limit(c) for c in numeric)
            detail = f"The new wording {'meets' if passed else 'does not clearly meet'}: {limits}."
            checks.append(check(CheckName.REDLINE_RULE, "CODE", passed, detail))
        checks.append(
            check(CheckName.REDLINE_RULE, "MODEL", answer.satisfies_rule, answer.rationale or "-")
        )
        checks.append(
            check(
                CheckName.REDLINE_SCOPE, "MODEL", not answer.changes_unrelated_terms,
                answer.rationale or "-",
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

    def _parallel(self, tasks: Iterable[Callable[[], AgentCall]]) -> list[AgentCall]:
        """Run agent calls at once. The database is touched only from this thread."""
        with ThreadPoolExecutor(self._concurrency) as pool:
            # Copying the context keeps each call under the right parent in the trace.
            futures = [pool.submit(contextvars.copy_context().run, task) for task in tasks]
            try:
                calls = []
                for future in futures:
                    calls.append(future.result())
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
