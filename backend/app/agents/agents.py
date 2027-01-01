"""The five model-backed roles. Each builds a structured input and returns a validated output."""

import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel

from app.domain.agent_io import (
    AssessmentOutput,
    BlindVerdictOutput,
    ExtractionOutput,
    RedlineOutput,
    RedlineReviewOutput,
)
from app.domain.models import ContractDocument, Playbook, Provision, StageExecution
from app.llm.base import LLM, CallStats, LLMOutputError, LLMResult, LLMUnavailable
from app.pipeline.batching import Batch
from app.pipeline.saved import SavedAnswers
from app.playbook.tool import rule_for_agent

PROMPTS = Path(__file__).parent / "prompts"
MAX_CLAUSE = 3_000  # characters; a longer clause is sent as an excerpt
MARGIN = 1_000  # characters of a long clause kept on each side of the provisions
MAX_OPENING = 1_500


@lru_cache
def load_prompt(name: str) -> tuple[str, str]:
    text = (PROMPTS / f"{name}.md").read_text(encoding="utf-8")
    return text, hashlib.sha256(text.encode()).hexdigest()[:10]


@dataclass(frozen=True)
class Draft:
    """One redline to write or, once it has a replacement, to check."""

    provision: Provision
    requirement: dict
    problems: tuple[str, ...] = ()
    replacement: str | None = None


@dataclass
class AgentCall[T: BaseModel]:
    """An agent's result, or the reason there is none, plus the record to store."""

    result: LLMResult[T] | None
    error: str | None
    record: StageExecution


class Agents:
    """`saved` keeps usable results by request, so a review that stopped can carry on.

    `guard` is called before each request and raises if the review must stop.
    """

    def __init__(
        self,
        llm: LLM,
        playbook: Playbook,
        saved: SavedAnswers | None = None,
        guard: Callable[[], None] = lambda: None,
    ) -> None:
        self._llm = llm
        self._playbook = playbook
        self._saved = saved
        self._guard = guard
        self.unfinished: list[CallStats] = []  # calls that ended the review, so have no record

    def extract(
        self, run_id: str, contract: ContractDocument, batch: Batch, problems: list[str]
    ) -> AgentCall[ExtractionOutput]:
        payload = {
            "clauses": [
                {
                    "clause_id": part.clause.id,
                    "heading": part.clause.heading,
                    "text": contract.canonical_text[part.start : part.end].strip(),
                }
                for part in batch
            ]
        }
        if problems:
            payload["problems"] = problems
        return self._call(run_id, "extraction", "extractor", payload, ExtractionOutput)

    def assess(
        self, run_id: str, contract: ContractDocument, group: list[tuple[str, Provision]]
    ) -> AgentCall[AssessmentOutput]:
        payload = self._judging_payload(contract, group)
        return self._call(run_id, "assessment", "assessor", payload, AssessmentOutput)

    def validate(
        self, run_id: str, contract: ContractDocument, group: list[tuple[str, Provision]]
    ) -> AgentCall[BlindVerdictOutput]:
        """The same input as the assessor's. The first verdict is never part of it."""
        payload = self._judging_payload(contract, group)
        return self._call(run_id, "validation", "validator", payload, BlindVerdictOutput)

    def redline(
        self, run_id: str, contract: ContractDocument, group: list[tuple[str, Draft]]
    ) -> AgentCall[RedlineOutput]:
        payload = _drafting_payload(contract, group)
        return self._call(run_id, "redlining", "redliner", payload, RedlineOutput)

    def validate_redline(
        self, run_id: str, contract: ContractDocument, group: list[tuple[str, Draft]]
    ) -> AgentCall[RedlineReviewOutput]:
        payload = _drafting_payload(contract, group)
        return self._call(
            run_id, "redline_validation", "redline_validator", payload, RedlineReviewOutput
        )

    def _judging_payload(
        self, contract: ContractDocument, group: list[tuple[str, Provision]]
    ) -> dict:
        # The part that never changes comes first, because Groq caches a repeated beginning.
        clauses, ids = _contexts(contract, group)
        return {
            "playbook": [rule_for_agent(r) for r in self._playbook.rules],
            "contract_opening": _opening(contract),
            "clauses": clauses,
            "provisions": [
                {"ref": ref, "topic": p.topic, "clause_id": ids[ref], "quote": p.evidence.text}
                for ref, p in group
            ],
        }

    def _call[T: BaseModel](
        self,
        run_id: str,
        stage: str,
        prompt: str,
        payload: dict,
        schema: type[T],
    ) -> AgentCall[T]:
        system, version = load_prompt(prompt)
        started = time.perf_counter()
        key = hashlib.sha256(
            json.dumps(
                # Any change to these could change the answer, so it must be asked for again.
                [
                    getattr(self._llm, "identity", self._llm.provider),
                    prompt, version, schema.model_json_schema(), payload,
                ],
                sort_keys=True,
            ).encode()
        ).hexdigest()
        result, error = self._saved.get(key, schema) if self._saved else None, None
        stats = None
        reused = result is not None
        if not reused:
            self._guard()
            try:
                result = self._llm.run(agent=prompt, system=system, payload=payload, schema=schema)
                stats = result.stats
                # A partial answer is not kept, because it must be asked for again.
                if self._saved and is_complete(payload, result.parsed):
                    self._saved.put(key, result)
            except LLMOutputError as exc:
                error, stats = str(exc), exc.stats
            except LLMUnavailable as exc:
                if exc.stats:
                    self.unfinished.append(exc.stats)
                raise
        output = None
        if result:
            output = {"answer": result.parsed.model_dump(mode="json")}
            if reused:
                output["reused"] = True  # from an earlier attempt, so it cost nothing now
        if stats:  # every attempt, so an answer that was cut off is counted too
            cost = {
                "input_tokens": stats.input_tokens,
                "output_tokens": stats.output_tokens,
                "cached_tokens": stats.cached_tokens,
                "estimated_tokens": stats.estimated_tokens,
                "waiting_ms": round(stats.waiting * 1000),
                "queued_ms": round(stats.queued * 1000),
                "limited_ms": round(stats.limited * 1000),
                "backing_off_ms": round(stats.backing_off * 1000),
                "answering_ms": round(stats.answering * 1000),
                "requests": stats.requests,
                "refused": stats.refused,
                "retries": stats.retries,
                "retry_reasons": stats.retry_reasons,
            }
        else:
            cost = {
                "input_tokens": (0 if reused else result.input_tokens) if result else None,
                "output_tokens": (0 if reused else result.output_tokens) if result else None,
            }
        record = StageExecution(
            run_id=run_id,
            stage=stage,
            actor=f"agent:{prompt}",
            status="SUCCEEDED" if result else "FAILED",
            input=payload,
            output=output,
            error=error,
            provider=self._llm.provider,
            model=result.model if result else None,
            prompt_version=version,
            **cost,
            duration_ms=int((time.perf_counter() - started) * 1000),
        )
        return AgentCall(result, error, record)


def is_complete(payload: dict, answer: BaseModel) -> bool:
    asked = [i["ref"] for i in payload.get("provisions", payload.get("drafts", []))]
    return not asked or sorted(asked) == sorted(i.ref for i in answer.items)


def _drafting_payload(contract: ContractDocument, group: list[tuple[str, Draft]]) -> dict:
    clauses, ids = _contexts(contract, [(ref, draft.provision) for ref, draft in group])
    drafts = []
    for ref, draft in group:
        entry = {
            "ref": ref,
            "clause_id": ids[ref],
            "original": draft.provision.evidence.text,
            **draft.requirement,
        }
        if draft.replacement is not None:
            entry["replacement"] = draft.replacement
        elif draft.problems:
            entry["problems"] = draft.problems
        drafts.append(entry)
    return {"contract_opening": _opening(contract), "clauses": clauses, "drafts": drafts}


def _opening(contract: ContractDocument) -> str:
    preamble = [c for c in contract.clauses if c.kind == "PREAMBLE"]
    if not preamble:
        return contract.canonical_text[:MAX_OPENING]
    text = "\n".join(contract.canonical_text[c.start : c.end] for c in preamble)
    return text[:MAX_OPENING]


def _contexts(
    contract: ContractDocument, group: list[tuple[str, Provision]]
) -> tuple[list[dict], dict[str, str]]:
    """The clauses around the provisions, each sent once, and which one belongs to each item."""
    ids = {ref: p.evidence.clause_id for ref, p in group}
    texts = clause_contexts(contract, [p for _, p in group])
    return [{"clause_id": key, "text": text} for key, text in texts.items()], ids


def clause_contexts(contract: ContractDocument, provisions: list[Provision]) -> dict[str, str]:
    """The text of each clause used. From a very long one, only the part around the provisions,
    marked as an excerpt."""
    known = {c.id: c for c in contract.clauses}
    texts = {}
    for clause_id in dict.fromkeys(p.evidence.clause_id for p in provisions):
        clause = known[clause_id]
        start, end = clause.start, clause.end
        if end - start > MAX_CLAUSE:
            spans = [p.evidence for p in provisions if p.evidence.clause_id == clause_id]
            start = max(start, min(s.start for s in spans) - MARGIN)
            end = min(end, max(s.end for s in spans) + MARGIN)
        text = contract.canonical_text[start:end]
        for p in provisions:  # a very long quote is in the item itself, so it is not sent twice
            if p.evidence.clause_id == clause_id and len(p.evidence.text) > MARGIN:
                text = text.replace(p.evidence.text, "[the quoted text]")
        before, after = start > clause.start, end < clause.end
        texts[clause_id] = f"{'[...] ' if before else ''}{text}{' [...]' if after else ''}"
    return texts
