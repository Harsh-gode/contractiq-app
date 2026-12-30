"""The five model-backed roles. Each builds a structured input and returns a validated output."""

import hashlib
import time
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
from app.llm.base import LLM, LLMOutputError, LLMResult, Tool
from app.playbook.tool import lookup_tool, rule_for_agent

PROMPTS = Path(__file__).parent / "prompts"


@lru_cache
def load_prompt(name: str) -> tuple[str, str]:
    text = (PROMPTS / f"{name}.md").read_text(encoding="utf-8")
    return text, hashlib.sha256(text.encode()).hexdigest()[:10]


@dataclass
class AgentCall[T: BaseModel]:
    """An agent's result, or the reason there is none, plus the record to store."""

    result: LLMResult[T] | None
    error: str | None
    record: StageExecution


class Agents:
    def __init__(self, llm: LLM, playbook: Playbook) -> None:
        self._llm = llm
        self._playbook = playbook

    def extract(
        self, run_id: str, contract: ContractDocument, problems: list[str]
    ) -> AgentCall[ExtractionOutput]:
        payload = {
            "clauses": [
                {
                    "clause_id": c.id,
                    "heading": c.heading,
                    "text": contract.canonical_text[c.start : c.end],
                }
                for c in contract.clauses
                if c.kind == "CLAUSE"
            ]
        }
        if problems:
            payload["problems"] = problems
        return self._call(run_id, "extraction", "extractor", payload, ExtractionOutput)

    def assess(
        self, run_id: str, contract: ContractDocument, provision: Provision
    ) -> AgentCall[AssessmentOutput]:
        payload = _provision_payload(contract, provision)
        tools = (lookup_tool(self._playbook),)
        return self._call(run_id, "assessment", "assessor", payload, AssessmentOutput, tools)

    def validate(
        self, run_id: str, contract: ContractDocument, provision: Provision
    ) -> AgentCall[BlindVerdictOutput]:
        payload = _provision_payload(contract, provision)
        payload["playbook"] = [rule_for_agent(r) for r in self._playbook.rules]
        return self._call(run_id, "validation", "validator", payload, BlindVerdictOutput)

    def redline(
        self,
        run_id: str,
        contract: ContractDocument,
        provision: Provision,
        requirement: dict,
        problems: list[str],
    ) -> AgentCall[RedlineOutput]:
        payload = {
            "original": provision.evidence.text,
            "clause": _clause_text(contract, provision),
            "contract_opening": _opening(contract),
            **requirement,
        }
        if problems:
            payload["problems"] = problems
        return self._call(run_id, "redlining", "redliner", payload, RedlineOutput)

    def validate_redline(
        self,
        run_id: str,
        contract: ContractDocument,
        provision: Provision,
        requirement: dict,
        replacement: str,
    ) -> AgentCall[RedlineReviewOutput]:
        payload = {
            "original": provision.evidence.text,
            "replacement": replacement,
            "clause": _clause_text(contract, provision),
            "contract_opening": _opening(contract),
            **requirement,
        }
        return self._call(
            run_id, "redline_validation", "redline_validator", payload, RedlineReviewOutput
        )

    def _call[T: BaseModel](
        self,
        run_id: str,
        stage: str,
        prompt: str,
        payload: dict,
        schema: type[T],
        tools: tuple[Tool, ...] = (),
    ) -> AgentCall[T]:
        system, version = load_prompt(prompt)
        started = time.perf_counter()
        result, error = None, None
        try:
            result = self._llm.run(
                agent=prompt, system=system, payload=payload, schema=schema, tools=tools
            )
        except LLMOutputError as exc:
            error = str(exc)
        output = None
        if result:
            output = {
                "answer": result.parsed.model_dump(mode="json"),
                "tool_calls": [
                    {"tool": c.name, "input": c.input, "output": c.output}
                    for c in result.tool_calls
                ],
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
            input_tokens=result.input_tokens if result else None,
            output_tokens=result.output_tokens if result else None,
            duration_ms=int((time.perf_counter() - started) * 1000),
        )
        return AgentCall(result, error, record)


def _opening(contract: ContractDocument) -> str:
    preamble = [c for c in contract.clauses if c.kind == "PREAMBLE"]
    return "\n".join(contract.canonical_text[c.start : c.end] for c in preamble)[:3000]


def _clause_text(contract: ContractDocument, provision: Provision) -> str:
    clause = next(c for c in contract.clauses if c.id == provision.evidence.clause_id)
    return contract.canonical_text[clause.start : clause.end]


def _provision_payload(contract: ContractDocument, provision: Provision) -> dict:
    return {
        "topic": provision.topic,
        "quote": provision.evidence.text,
        "clause": _clause_text(contract, provision),
        "contract_opening": _opening(contract),
    }
