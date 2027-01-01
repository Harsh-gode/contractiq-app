"""Fewer and smaller requests must give the same review, and the time must be accounted for."""

import json
import threading

import groq
import pytest

from app.api.routes import SAMPLE
from app.agents.agents import load_prompt
from app.core.config import Settings
from app.core.observability import Tracer
from app.domain.agent_io import AssessmentOutput
from app.domain.models import Run
from app.ingestion.parser import parse_contract
from app.llm.groq import GroqLLM
from app.pipeline.runner import ReviewRunner
from app.playbook.loader import load_playbook
from app.store import repository as repo
from tests.scripted_model import AGENTS, Failure, ScriptedLLM, default_reply, message, serve

MINUTE = "Rate limit reached on tokens per minute (TPM): Limit 8000."


@pytest.fixture
def review(store):
    def run_review(llm, settings=Settings()):
        contract = parse_contract(SAMPLE.name, SAMPLE.read_bytes())
        repo.save_contract(store, contract)
        run = Run(contract_id=contract.id, playbook_version=load_playbook().version)
        repo.create_run(store, run)
        ReviewRunner(settings, store, llm, Tracer()).execute(run.id)
        return repo.get_run(store, run.id), contract

    return run_review


@pytest.fixture
def groq_server(monkeypatch):
    """The real adapter and SDK against a local server. Nothing reaches Groq."""
    monkeypatch.setattr("app.llm.groq.BACKOFF", 0.01)
    servers = []

    def start(reply=default_reply, **options):
        requests = []

        def record(body):
            requests.append(body)
            return reply(body)

        server = serve(0, record)
        servers.append(server)
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        settings = Settings(
            groq_api_key="test", groq_base_url=f"http://127.0.0.1:{server.server_port}", **options
        )
        return GroqLLM(settings, Tracer()), requests

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def agent_of(request):
    return next(a for a in AGENTS if load_prompt(a)[0] == request["messages"][0]["content"])


def findings(store, run):
    """Everything a reviewer sees, without IDs."""
    where = {p.id: (p.topic, p.evidence) for p in repo.list_provisions(store, run.id)}
    return [
        (
            where.get(b.finding.provision_id), b.finding.rule_id, b.finding.verdict,
            b.finding.disposition, b.finding.escalation_reasons, b.finding.explanation,
            [(r.replacement_text, r.explanation) for r in b.redlines],
            [(c.check, c.method, c.passed, c.detail) for c in b.checks],
        )
        for b in repo.list_bundles(store, run.id)
    ]


# --- 1. A retry reads the whole batch again ------------------------------------------


def test_a_bad_quote_repeats_its_whole_batch_and_the_result_is_the_same(review, store):
    good, _ = review(ScriptedLLM())

    def misquote(payload, answer):
        if "problems" not in payload:
            for p in answer["provisions"]:
                if p["topic"] == "PAYMENT_TERMS":
                    p["quote"] = "Words that are not in the contract."
        return answer

    llm = ScriptedLLM(extractor=misquote)
    run, _ = review(llm)
    first, again = [p for agent, p in llm.requests if agent == "extractor"]
    assert again["clauses"] == first["clauses"] and len(first["clauses"]) == 10
    assert findings(store, run) == findings(store, good)


# --- 2. Tokens reserved for the answer ---------------------------------------------


def test_only_extraction_reserves_the_full_amount(review, groq_server):
    llm, requests = groq_server()
    run, _ = review(llm)
    assert run.status == "AWAITING_REVIEW"
    reserved = {(agent_of(r), r["max_completion_tokens"]) for r in requests}
    assert {(a, n) for a, n in reserved if a == "extractor" or n > 2048} == {("extractor", 4096)}
    assert {a for a, _ in reserved} == set(AGENTS) and min(n for _, n in reserved) >= 750


@pytest.mark.parametrize("cut", ["length", "json"])
@pytest.mark.parametrize("agent", [a for a in AGENTS if a != "extractor"])
def test_a_cut_off_answer_is_asked_for_again_with_the_full_amount(
    review, store, groq_server, agent, cut
):
    good, _ = review(ScriptedLLM())

    def reply(body):
        if agent_of(body) == agent and body["max_completion_tokens"] < 4096:
            if cut == "json":  # how Groq reports it for a strict schema
                return Failure(400, "json_validate_failed")
            return message('{"items": [{"ref": "p1", "ru', "length")
        return default_reply(body)

    llm, requests = groq_server(reply)
    run, _ = review(llm)
    reserved = [r["max_completion_tokens"] for r in requests if agent_of(r) == agent]
    assert reserved.count(4096) * 2 == len(reserved)  # each one was repeated with the full amount
    assert all(n == 4096 or n <= 2048 for n in reserved)
    assert findings(store, run) == findings(store, good)


def test_an_answer_that_never_fits_is_divided_and_nothing_is_lost(review, store, groq_server):
    good, _ = review(ScriptedLLM())

    def reply(body):
        payload = json.loads(body["messages"][1]["content"])
        if agent_of(body) == "assessor" and len(payload["provisions"]) > 5:
            return message(None, "length")
        return default_reply(body)

    llm, _ = groq_server(reply)
    run, _ = review(llm)
    assert findings(store, run) == findings(store, good)


@pytest.mark.parametrize(
    ("agent", "original", "options", "expected"),
    [
        ("redliner", 300, {}, 950),  # one term: 600 for reasoning, 150 for it, 200 to repeat it
        ("redliner", 3_000, {}, 2048),
        ("redliner", 3_200, {}, 4096),  # the answer repeats the passage, so it needs the room
        ("redline_validator", 3_200, {}, 750),
        ("assessor", 0, {"max_completion_tokens": 700}, 700),
        ("assessor", 0, {"short_completion_tokens": 4096}, 4096),  # switches the saving off
    ],
)
def test_the_amount_for_each_kind_of_request(groq_server, agent, original, options, expected):
    llm, _ = groq_server(**options)
    assert llm._budget(agent, {"drafts": [{"original": "x" * original}]}) == expected


def test_a_full_group_still_gets_the_whole_short_amount(groq_server):
    llm, _ = groq_server()
    assert llm._budget("validator", {"provisions": [{}] * 10}) == 2048
    assert llm._budget("validator", {"provisions": [{}] * 3}) == 1050


# --- 3. Compact data -----------------------------------------------------------------


def test_compact_data_holds_exactly_the_same_content(groq_server):
    llm, requests = groq_server(lambda _: message('{"items": []}'))
    payload = {
        "playbook": [{"text": 'A "quoted"  rule,\n with: two  spaces'}],
        "provisions": [], "clauses": [{"text": "\tÜber § 5 – हाँ\u00a0“x”\r\n  indented"}],
    }
    llm.run(agent="assessor", system="s", payload=payload, schema=AssessmentOutput)
    [request] = requests
    content = request["messages"][1]["content"]
    assert json.loads(content) == payload and list(json.loads(content)) == list(payload)
    assert "Über § 5 – हाँ" in content and '": ' not in content and ", \"" not in content
    assert request["messages"][0]["content"] == "s"


# --- 4. Timing -------------------------------------------------------------------------


def timing(store, run):
    [record] = [s for s in repo.list_stages(store, run.id) if s.stage == "timing"]
    return record.output


def test_a_review_records_where_its_time_went(review, store, groq_server, caplog):
    caplog.set_level("INFO")
    llm, requests = groq_server()
    run, _ = review(llm)
    got = timing(store, run)
    assert set(got["stage_seconds"]) == {
        "extraction", "evidence_check", "assessment", "redline", "second_check", "redline_check",
        "finalisation",
    }
    assert 0 < sum(got["stage_seconds"].values()) <= got["total_seconds"]
    assert got["requests"] == len(requests) == 7 and got["retries"] == 0
    assert (got["input_tokens"], got["output_tokens"]) == (700, 140)
    calls = [s for s in repo.list_stages(store, run.id) if s.actor.startswith("agent:")]
    assert len(calls) == 7
    for call in calls:
        assert call.requests == 1 and 0 <= call.waiting_ms <= call.duration_ms
        assert 0 < call.answering_ms <= call.duration_ms + 1
    lines = [r.getMessage() for r in caplog.records]
    assert sum("answering; 1 request(s)" in line for line in lines) == 7
    assert sum(f"Run {run.id} timing" in line for line in lines) == 1
    assert "Supplier" not in caplog.text


def test_waiting_retries_and_wasted_tokens_are_counted(groq_server):
    replies = [
        Failure(429, text=MINUTE, headers={"retry-after": "0.3"}),
        Failure(503),
        message('{"items": [', "length"),
        message('{"items": []}'),
    ]
    replies[-1]["usage"]["prompt_tokens_details"] = {"cached_tokens": 64}
    llm, _ = groq_server(lambda _: replies.pop(0))
    stats = llm.run(agent="assessor", system="s", payload={}, schema=AssessmentOutput).stats
    assert (stats.requests, stats.retries) == (4, 3)
    assert stats.retry_reasons == {
        "tokens_per_minute": 1, "groq_error_503": 1, "answer_cut_off": 1
    }
    assert (stats.input_tokens, stats.output_tokens, stats.cached_tokens) == (200, 40, 64)
    assert 0.3 <= stats.waiting < 2 and 0 < stats.answering < 1


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        (Failure(429, text=MINUTE, headers={"retry-after": "0.01"}), "tokens_per_minute"),
        (Failure(429, text="requests per minute (RPM)", headers={"retry-after": "0.01"}),
         "requests_per_minute"),
        (Failure(429, text="secret detail", headers={"retry-after": "0.01"}), "rate_limit"),
        (Failure(500, text="secret detail"), "groq_error_500"),
        (Failure(400, "json_validate_failed", "secret detail"), "rejected_by_groq"),
        (message("{}", "length"), "answer_cut_off"),
        (message("{}", "content_filter"), "stopped_early"),
        (message(""), "empty_answer"),
        (message("secret detail"), "wrong_format"),
    ],
)
def test_every_retry_has_a_reason_without_any_text_from_groq(groq_server, caplog, reply, reason):
    caplog.set_level("INFO")
    replies = [reply, message('{"items": []}')]
    llm, _ = groq_server(lambda _: replies.pop(0))
    stats = llm.run(agent="assessor", system="s", payload={}, schema=AssessmentOutput).stats
    assert stats.retry_reasons == {reason: 1} and stats.retries == 1
    assert reason in caplog.text and "secret detail" not in caplog.text


@pytest.mark.parametrize(
    ("error", "reason"),
    [(groq.APITimeoutError, "timeout"), (groq.APIConnectionError, "connection_failed")],
)
def test_network_failures_have_a_reason(groq_server, monkeypatch, error, reason):
    llm, _ = groq_server(lambda _: message('{"items": []}'))
    completions = llm._client.chat.completions.with_raw_response
    real, failures = completions.create, [error(request=None)]

    def create(**request):
        if failures:
            raise failures.pop()
        return real(**request)

    monkeypatch.setattr(completions, "create", create)
    stats = llm.run(agent="assessor", system="s", payload={}, schema=AssessmentOutput).stats
    assert stats.retry_reasons == {reason: 1}


def test_a_review_adds_up_its_retry_reasons(review, store, groq_server):
    failed = set()

    def reply(body):
        agent = agent_of(body)
        if agent in ("assessor", "redliner") and agent not in failed:
            failed.add(agent)
            return Failure(429, text=MINUTE, headers={"retry-after": "0.01"})
        return default_reply(body)

    llm, requests = groq_server(reply)
    run, _ = review(llm)
    got = timing(store, run)
    assert got["retry_reasons"] == {"tokens_per_minute": 2} and got["retries"] == 2
    assert got["requests"] == len(requests) == 9
    kept = [s.retry_reasons for s in repo.list_stages(store, run.id) if s.retry_reasons]
    assert kept == [{"tokens_per_minute": 1}] * 2


def test_a_call_that_fails_is_counted_too(review, store, groq_server):
    def reply(body):
        return message(None, "length") if agent_of(body) == "redliner" else default_reply(body)

    llm, _ = groq_server(reply)
    run, _ = review(llm)
    failed = [s for s in repo.list_stages(store, run.id) if s.status == "FAILED"]
    assert failed and all((s.requests, s.retries, s.input_tokens) == (2, 1, 200) for s in failed)


def test_a_review_that_stops_still_records_its_time(review, store, groq_server):
    def reply(body):
        return Failure(401) if agent_of(body) == "assessor" else default_reply(body)

    llm, _ = groq_server(reply)
    run, _ = review(llm)
    assert run.status == "FAILED"
    assert set(timing(store, run)["stage_seconds"]) == {"extraction", "evidence_check", "assessment"}


def test_a_problem_with_timing_never_fails_a_review(review, monkeypatch):
    monkeypatch.setattr(repo, "list_stages", lambda *_: 1 / 0)
    run, _ = review(ScriptedLLM())
    assert run.status == "AWAITING_REVIEW"
