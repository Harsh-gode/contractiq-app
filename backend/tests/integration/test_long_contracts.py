"""Long contracts are read in batches, and nothing in them may go missing."""

import json

import pytest

from app.agents.agents import MARGIN
from app.core.config import Settings
from app.core.observability import Tracer
from app.domain.models import Run
from app.ingestion.parser import parse_contract
from app.llm.base import LLMOutputError, LLMTooLarge
from app.pipeline.batching import make_batches
from app.pipeline.runner import ReviewRunner
from app.playbook.loader import load_playbook
from app.store import repository as repo
from app.validation.evidence import uncovered_sentences
from tests.scripted_model import ScriptedLLM

LIMIT = 6144  # what the default completion limit gives


def make_contract(size, clause_size=900):
    lines, number, total = ["SERVICES AGREEMENT"], 0, 0
    while total < size:
        number += 1
        body, item = "", 0
        while len(body) < clause_size:
            item += 1
            body += f" Supplier shall perform duty {number}-{item} within the agreed service window."
        lines.append(f"{number}. Duty {number}.{body}")
        total += len(lines[-1]) + 1
    if number > 99:
        raise ValueError("clause numbers have two digits")
    return parse_contract("long.txt", "\n".join(lines).encode())


def review(store, contract, llm):
    repo.save_contract(store, contract)
    run = Run(contract_id=contract.id, playbook_version=load_playbook().version)
    repo.create_run(store, run)
    ReviewRunner(Settings(), store, llm, Tracer()).execute(run.id)
    return repo.get_run(store, run.id)


def missing(store, contract, run):
    spans = [p.evidence for p in repo.list_provisions(store, run.id)]
    return [
        s
        for c in contract.clauses if c.kind == "CLAUSE"
        for s in uncovered_sentences(contract, c, [e for e in spans if e.clause_id == c.id])
    ]


@pytest.mark.parametrize("size", [2_000, 10_000, 40_000, 120_000])
def test_every_sentence_is_reviewed_at_any_length(store, size):
    contract = make_contract(size, clause_size=max(900, size // 80))
    llm = ScriptedLLM()
    run = review(store, contract, llm)
    assert run.status == "AWAITING_REVIEW"
    assert missing(store, contract, run) == []
    sent = [p for agent, p in llm.calls if agent == "extractor"]
    assert len(sent) == len(make_batches(contract, LIMIT)) >= size // LIMIT
    assert all(sum(len(c["text"]) for c in p["clauses"]) <= LIMIT for p in sent)
    # Clause order survives the merge, and no term is reported twice.
    spans = [(p.evidence.start, p.evidence.end) for p in repo.list_provisions(store, run.id)]
    assert spans == sorted(set(spans))


@pytest.mark.parametrize("limit", [700, 2_000, 6_144])
def test_batches_hold_the_whole_text_once(limit):
    contract = make_contract(20_000, clause_size=5_000)
    parts = [part for batch in make_batches(contract, limit) for part in batch]
    for clause in (c for c in contract.clauses if c.kind == "CLAUSE"):
        own = [p for p in parts if p.clause == clause]
        assert own[0].start == clause.start and own[-1].end == clause.end
        assert all(a.end == b.start for a, b in zip(own, own[1:], strict=False))
        assert all(p.end - p.start <= limit for p in own)


def test_one_clause_longer_than_a_batch(store):
    contract = make_contract(16_000, clause_size=15_000)
    llm = ScriptedLLM()
    run = review(store, contract, llm)
    assert run.status == "AWAITING_REVIEW" and missing(store, contract, run) == []
    assert sum(agent == "extractor" for agent, _ in llm.calls) > 1
    quoted = [p for agent, p in llm.calls if agent == "assessor"]
    assert all(p["quote"] in p["clause"] or "[the quoted text]" in p["clause"] for p in quoted)
    assert max(len(p["clause"]) for p in quoted) < 6_500 + 2 * MARGIN


def test_a_batch_that_fails_is_divided_and_the_rest_is_kept(store):
    contract = make_contract(18_000)
    sizes = []

    def small_only(payload, answer):
        size = sum(len(c["text"]) for c in payload["clauses"])
        sizes.append(size)
        if size > 3_500:
            raise LLMOutputError("the model stopped early (length)")
        return answer

    run = review(store, contract, ScriptedLLM(extractor=small_only))
    assert run.status == "AWAITING_REVIEW" and missing(store, contract, run) == []
    assert max(sizes) > 3_500


def test_a_part_that_cannot_be_read_stops_the_review_instead_of_leaving_a_gap(store):
    contract = make_contract(18_000)

    def fail_one(payload, answer):
        if "duty 12-3 " in json.dumps(payload):
            raise LLMTooLarge("too large")
        return answer

    llm = ScriptedLLM(extractor=fail_one)
    run = review(store, contract, llm)
    assert run.status == "FAILED" and "part of the contract would have been missing" in run.error
    assert repo.list_bundles(store, run.id) == []
    assert len(llm.calls) < 12  # division is bounded


def test_only_the_batch_with_a_problem_is_sent_again(store):
    contract = make_contract(18_000)

    def skip(payload, answer):
        if "problems" not in payload:
            answer["provisions"] = [p for p in answer["provisions"] if "duty 12-" not in p["quote"]]
        return answer

    llm = ScriptedLLM(extractor=skip)
    run = review(store, contract, llm)
    sent = [p for agent, p in llm.calls if agent == "extractor"]
    again = [p for p in sent if "problems" in p]
    assert len(again) == 1 and len(sent) == len(make_batches(contract, LIMIT)) + 1
    assert "duty 12-" in str(again[0]["clauses"])
    assert missing(store, contract, run) == []
