"""Several items share a request. One bad answer must not be lost, swapped or believed."""

import json
from collections import Counter

import pytest

from app.agents.agents import load_prompt
from app.api.routes import SAMPLE
from app.core.config import Settings
from app.core.observability import Tracer
from app.domain.models import Run
from app.ingestion.parser import parse_contract
from app.llm.base import LLMOutputError
from app.pipeline.batching import make_groups
from app.pipeline.runner import ReviewRunner
from app.playbook.loader import load_playbook
from app.store import repository as repo
from tests.scripted_model import ScriptedLLM

HIGH = {"LIABILITY_CAP", "DATA_OWNERSHIP", "INDEMNIFICATION"}


class Meddler(ScriptedLLM):
    """Changes a whole answer before the application sees it."""

    def __init__(self, agent, meddle):
        super().__init__()
        self._agent, self._meddle = agent, meddle

    def run(self, *, agent, payload, schema, **rest):
        result = super().run(agent=agent, payload=payload, schema=schema, **rest)
        if agent == self._agent:
            items = self._meddle([i.model_dump() for i in result.parsed.items], payload)
            result.parsed = schema.model_validate({"items": items})
        return result


@pytest.fixture
def review(store):
    def run_review(llm):
        contract = parse_contract(SAMPLE.name, SAMPLE.read_bytes())
        repo.save_contract(store, contract)
        run = Run(contract_id=contract.id, playbook_version=load_playbook().version)
        repo.create_run(store, run)
        ReviewRunner(Settings(), store, llm, Tracer()).execute(run.id)
        topics = {p.id: p.topic for p in repo.list_provisions(store, run.id)}
        return {
            topics.get(b.finding.provision_id): b.finding for b in repo.list_bundles(store, run.id)
        }

    return run_review


def verdicts(findings):
    return {t: (f.rule_id, f.verdict, f.disposition) for t, f in findings.items()}


def test_the_sample_needs_few_requests(review):
    llm = ScriptedLLM()
    review(llm)
    assert Counter(agent for agent, _ in llm.requests) == {
        "extractor": 1, "assessor": 2, "redliner": 1, "validator": 2, "redline_validator": 1,
    }


def test_high_severity_terms_are_validated_in_small_groups(review):
    llm = ScriptedLLM()
    review(llm)
    groups = [{p["topic"] for p in r["provisions"]} for a, r in llm.requests if a == "validator"]
    assert HIGH in groups and all(not g & HIGH for g in groups if g != HIGH)


def test_the_validator_never_sees_the_first_answer(review):
    llm = ScriptedLLM(assessor=lambda item, answer: answer | {"rationale": "FIRST-OPINION"})
    review(llm)
    sent = [r for a, r in llm.requests if a in ("validator", "redliner", "redline_validator")]
    assert sent and "FIRST-OPINION" not in str(sent)


def reverse(items, payload):
    return items[::-1]


def skip_once():
    skipped = []

    def meddle(items, payload):
        if skipped:
            return items
        skipped.append(items[0])
        return items[1:]

    return meddle


def duplicate_once():
    done = []

    def meddle(items, payload):
        if done:
            return items
        done.append(1)
        return [items[0] | {"verdict": "COMPLIANT"}, *items]

    return meddle


@pytest.mark.parametrize("agent", ["assessor", "validator"])
@pytest.mark.parametrize("meddle", [reverse, skip_once(), duplicate_once()])
def test_order_gaps_and_duplicates_do_not_change_the_result(review, store, agent, meddle):
    expected = verdicts(review(ScriptedLLM()))
    assert verdicts(review(Meddler(agent, meddle))) == expected


def test_an_invented_item_is_ignored(review):
    expected = verdicts(review(ScriptedLLM()))
    extra = {"ref": "p99", "rule_id": "P-02", "verdict": "NON_COMPLIANT", "rationale": "x"}
    assert verdicts(review(Meddler("assessor", lambda items, _: [*items, extra]))) == expected


def test_a_term_that_is_never_answered_is_escalated_not_dropped(review):
    llm = Meddler("assessor", lambda items, _: [i for i in items if i["ref"] != "p13"])
    findings = review(llm)
    assert len(findings) == 13 - 1  # two sample terms share a topic
    unanswered = [f for f in findings.values() if "did not answer" in f.explanation.summary]
    assert len(unanswered) == 1 and unanswered[0].disposition == "ESCALATE"
    assert sum(a == "assessor" for a, _ in llm.requests) == 4  # two groups, then two more tries


def test_a_group_that_fails_is_divided(review):
    class Limited(ScriptedLLM):
        def run(self, *, agent, payload, **rest):
            if agent == "assessor" and len(payload["provisions"]) > 4:
                self.requests.append((agent, payload))
                raise LLMOutputError("the model stopped early (length)")
            return super().run(agent=agent, payload=payload, **rest)

    assert verdicts(review(Limited())) == verdicts(review(ScriptedLLM()))


def test_every_request_fits_the_limit_for_a_minute(store):
    """Groq counts the prompt and the longest possible answer against 8,000 tokens a minute."""
    long = "Supplier shall keep the records listed in the schedule and " * 100
    extra = "\n".join(f"{n}. Records. {long}end {n}." for n in range(11, 14))
    text = SAMPLE.read_text(encoding="utf-8").strip() + "\n" + extra
    contract = parse_contract("long.txt", text.encode())

    def misquote(_, answer):
        for p in answer["provisions"]:
            if len(p["quote"]) > 1_000:
                p["quote"] = "Not in the contract."
        return answer

    def breach(item, answer):
        long_item = len(item["quote"]) > 1_000
        return answer | ({"rule_id": "P-04", "verdict": "NON_COMPLIANT"} if long_item else {})

    llm = ScriptedLLM(
        extractor=misquote, assessor=breach,
        redliner=lambda item, a: a | {"replacement_text": "Customer: " + item["original"]},
    )
    repo.save_contract(store, contract)
    run = Run(contract_id=contract.id, playbook_version=load_playbook().version)
    repo.create_run(store, run)
    ReviewRunner(Settings(), store, llm, Tracer()).execute(run.id)
    assert max(len(p.evidence.text) for p in repo.list_provisions(store, run.id)) > 5_500

    sizes = [
        len(load_prompt(agent)[0]) + len(json.dumps(payload, ensure_ascii=False)) + 1_400  # schema
        for agent, payload in llm.requests
    ]
    assert max(sizes) / 4 + Settings().max_completion_tokens < 8_000


def test_groups_respect_both_limits_and_lose_nothing():
    sizes = [10, 20, 90, 200, 5, 5, 5, 5, 5]
    groups = make_groups(list(range(9)), lambda g: sum(sizes[i] for i in g), max_chars=100, max_items=3)
    assert [i for g in groups for i in g] == list(range(9))
    assert groups == [[0, 1], [2], [3], [4, 5, 6], [7, 8]]
