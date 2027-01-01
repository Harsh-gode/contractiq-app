"""Requests wait for room in Groq's allowance, in order, and the progress shown is what happens."""

import json
import threading
import time

import pytest

from app.agents.agents import load_prompt
from app.api.routes import SAMPLE
from app.core.config import Settings
from app.core.observability import Tracer
from app.domain.agent_io import (
    AssessmentOutput, BlindVerdictOutput, ExtractionOutput, RedlineOutput, RedlineReviewOutput,
)
from app.llm.base import CallStats, LLMUnavailable
from app.llm.groq import GroqLLM, _without_titles
from app.llm.pacing import Pacer
from app.main import create_app
from app.store import repository as repo
from tests.integration.test_performance import groq_server, review, timing  # noqa: F401
from tests.scripted_model import AGENTS, Failure, ScriptedLLM, default_reply, message, serve
from tests.integration.test_app import signed_in, start

MINUTE = "Rate limit reached on tokens per minute (TPM): Limit 8000, Used 7000, Requested {}."


class Stop(Exception):
    pass


def enter(pacer, tokens, wait=5.0, ticket=None, again=False):
    ticket = ticket or pacer.ticket()
    pacer.enter(
        ticket, tokens, time.monotonic() + wait, again=again,
        too_late=lambda delay: TimeoutError(delay), closed=Stop,
    )
    return ticket


@pytest.fixture
def fast(monkeypatch):
    """A "minute" of 0.6 seconds, so 1,000 tokens a minute is 1,667 a second."""
    monkeypatch.setattr("app.llm.pacing.MINUTE", 0.6)


# --- The queue ------------------------------------------------------------------------


def test_nothing_is_held_back_until_groq_states_a_limit():
    pacer, started = Pacer(), time.monotonic()
    for _ in range(50):
        enter(pacer, 1e9)
    assert time.monotonic() - started < 0.5


def test_a_request_waits_until_it_fits(fast):
    pacer = Pacer()
    pacer.answered(enter(pacer, 500), 500, limit=1000, left=100)
    started = time.monotonic()
    enter(pacer, 600)  # 500 short, at 1,667 a second
    assert 0.25 <= time.monotonic() - started < 0.5


def test_a_request_larger_than_the_allowance_is_still_sent(fast):
    pacer = Pacer()
    pacer.answered(enter(pacer, 1), 1, limit=1000, left=500)
    enter(pacer, 99_999)


def test_requests_leave_in_order_one_at_a_time_after_a_refusal(fast):
    pacer, order = Pacer(), []
    first = enter(pacer, 400)
    threads = []
    for name in range(3):
        ticket = pacer.ticket()

        def later(name=name, ticket=ticket):
            enter(pacer, 400, ticket=ticket)
            order.append((name, time.monotonic()))
            pacer.answered(ticket, 400, 1000, None)

        threads.append(threading.Thread(target=later))
    pacer.refused(first, 0.3, 400, 1000)
    for thread in reversed(threads):  # the order of arrival must not depend on the threads
        thread.start()
    enter(pacer, 400, ticket=first, again=True)  # keeps its place, ahead of the others
    resumed = time.monotonic()
    pacer.answered(first, 400, 1000, None)
    for thread in threads:
        thread.join(5)
    assert [name for name, _ in order] == [0, 1, 2]
    times = [resumed, *(at for _, at in order)]
    assert all(b - a > 0.15 for a, b in zip(times, times[1:]))  # 400 tokens take 0.24 s


def test_a_wait_past_the_deadline_is_refused_at_once(fast):
    pacer = Pacer()
    pacer.refused(enter(pacer, 1), 30, 1, None)
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        enter(pacer, 1, wait=2)
    assert time.monotonic() - started < 0.5
    assert pacer.state()[0] == "processing"  # and it left the queue


def test_shutdown_wakes_everyone():
    pacer, caught = Pacer(), []
    pacer.refused(enter(pacer, 1), 30, 1, None)

    def wait():
        try:
            enter(pacer, 1, wait=60)
        except Stop:
            caught.append(1)

    threads = [threading.Thread(target=wait) for _ in range(4)]
    for thread in threads:
        thread.start()
    time.sleep(0.1)
    pacer.close()
    for thread in threads:
        thread.join(2)
    assert len(caught) == 4


def test_the_state_is_waiting_only_when_nothing_is_being_answered():
    pacer = Pacer()
    busy, held = enter(pacer, 1), enter(pacer, 1)
    pacer.refused(held, 20, 1, None)
    threading.Thread(target=lambda: pytest.raises(Stop, enter, pacer, 1, 60), daemon=True).start()
    time.sleep(0.1)
    assert pacer.state() == ("processing", 0.0)
    pacer.answered(busy, 0, None, None)
    name, seconds = pacer.state()
    assert name == "waiting" and 19 < seconds <= 20
    pacer.close()


# --- With the real adapter against a simulated limit -------------------------------------


class Allowance:
    """Groq's token bucket. `share` is the part of the longest answer that it checks first."""

    def __init__(self, share, minute, says_requested=True, limit=8000):
        self.share, self.rate, self.limit = share, limit / minute, limit
        self.level, self.at, self.lock = float(limit), time.monotonic(), threading.Lock()
        self.says_requested, self.refused, self.accepted = says_requested, 0, 0

    def __call__(self, body):
        prompt = len(json.dumps(body["messages"])) / 4.2 + 300
        need = min(prompt + self.share * body["max_completion_tokens"], self.limit)
        with self.lock:
            now = time.monotonic()
            self.level = min(self.limit, self.level + (now - self.at) * self.rate)
            self.at = now
            if self.level < need:
                self.refused += 1
                return Failure(
                    429,
                    text=MINUTE.format(int(need)) if self.says_requested else "tokens per minute",
                    headers={
                        "retry-after": f"{(need - self.level) / self.rate:.3f}",
                        "x-ratelimit-limit-tokens": str(self.limit),
                    },
                )
            self.accepted += 1
            self.level -= prompt + 500
        reply = default_reply(body)
        reply["usage"] = {"prompt_tokens": int(prompt), "completion_tokens": 500, "total_tokens": 0}
        return reply


@pytest.mark.parametrize("says_requested", [True, False])
@pytest.mark.parametrize("share", [0.0, 0.45, 1.0])
def test_few_requests_are_refused_and_the_findings_are_the_same(
    review, store, groq_server, monkeypatch, share, says_requested  # noqa: F811
):
    from tests.integration.test_performance import findings

    good, _ = review(ScriptedLLM())
    monkeypatch.setattr("app.llm.pacing.MINUTE", 1.0)
    limit = Allowance(share, 1.0, says_requested)
    llm, requests = groq_server(limit)
    run, _ = review(llm)
    got = timing(store, run)
    assert findings(store, run) == findings(store, good)
    assert limit.refused <= (3 if says_requested else 6)
    assert got["refused"] == got["retries"] == limit.refused
    assert got["succeeded"] == limit.accepted == len(requests) - limit.refused == 7
    assert got["estimated_tokens"] > 0


def test_a_refused_request_is_not_sent_again_before_the_time_groq_gave(groq_server):  # noqa: F811
    times = []

    def reply(body):
        times.append(time.monotonic())
        if len(times) == 1:
            return Failure(429, text=MINUTE.format(3000), headers={"retry-after": "0.5"})
        return message('{"items": []}')

    llm, _ = groq_server(reply)
    llm.run(agent="assessor", system="s", payload={}, schema=AssessmentOutput)
    assert len(times) == 2 and times[1] - times[0] >= 0.5


def test_the_call_that_stops_a_review_is_in_the_timing(review, store, groq_server):  # noqa: F811
    def reply(body):
        is_assessor = body["messages"][0]["content"] == load_prompt("assessor")[0]
        return Failure(401) if is_assessor else default_reply(body)

    llm, requests = groq_server(reply)
    run, _ = review(llm)
    got = timing(store, run)
    assert run.status == "FAILED" and got["requests"] == len(requests) >= 2
    assert got["succeeded"] == 1


def test_a_timing_failure_is_logged_without_details(review, monkeypatch, caplog):  # noqa: F811
    def broken(*_):
        raise ValueError("SECRET CONTRACT TEXT")

    monkeypatch.setattr(repo, "list_stages", broken)
    run, _ = review(ScriptedLLM())
    assert run.status == "AWAITING_REVIEW"
    assert "ValueError" in caplog.text and "SECRET" not in caplog.text


def test_an_allowance_that_is_handed_back_is_used_again(groq_server):  # noqa: F811
    """Groq sets the longest answer aside and its header says so. Believing that figure as it stands
    made every later request wait for tokens that had long been returned."""
    llm, _ = groq_server(lambda _: message('{"items": []}'))
    usage = type("U", (), {"prompt_tokens": 1000, "completion_tokens": 200,
                           "prompt_tokens_details": None})
    response = type("R", (), {"usage": usage})
    headers = {"x-ratelimit-limit-tokens": "8000"}
    for left in (8000 - 3048, 6800 - 3048, 5600 - 3048):
        ticket = enter(llm._pacer, 0)
        llm._learn(
            ticket, 4500, 2500, 2048, response,
            {**headers, "x-ratelimit-remaining-tokens": str(left)}, CallStats(),
        )
    with llm._pacer._changed:
        assert 4390 <= llm._pacer._level(time.monotonic()) < 4500  # 8,000 less 3 x 1,200


def test_use_by_another_program_is_noticed():
    pacer = Pacer()
    pacer.answered(enter(pacer, 1), 100, 8000, 7900)
    pacer.answered(enter(pacer, 1), 100, 8000, 2000)
    with pacer._changed:
        assert 2000 <= pacer._level(time.monotonic()) < 2100


def test_the_clock_counts_overlapping_time_once():
    pacer = Pacer()
    first, second = enter(pacer, 1), enter(pacer, 1)
    time.sleep(0.2)
    pacer.failed(second)
    time.sleep(0.1)
    pacer.failed(first)
    time.sleep(0.2)  # nothing to do with Groq
    pacer.refused(enter(pacer, 1), 0.3, 1, None)
    threads = [threading.Thread(target=enter, args=(pacer, 1)) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    clock = pacer.clock()
    assert 0.3 <= clock["answering"] < 0.45 and 0.25 <= clock["waiting"] < 0.45


def test_the_timing_separates_every_kind_of_time(review, store, groq_server):  # noqa: F811
    replies = [
        Failure(429, text=MINUTE.format(3000), headers={"retry-after": "0.4"}),
        Failure(503, headers={"retry-after": "0.2"}),
    ]

    def reply(body):
        if replies:
            return replies.pop(0)
        time.sleep(0.05)
        return default_reply(body)

    llm, _ = groq_server(reply)
    run, _ = review(llm)
    got = timing(store, run)
    clock = got["clock_seconds"]
    assert got["limited_seconds"] >= 0.4 and got["backing_off_seconds"] >= 0.2
    assert clock["waiting"] >= 0.6 and clock["answering"] >= 0.3 and clock["application"] > 0
    assert sum(clock.values()) == pytest.approx(got["total_seconds"] - got["queued_before_start_seconds"], abs=0.05)
    assert got["retry_reasons"] == {"tokens_per_minute": 1, "groq_error_503": 1}


# --- Groq's Flex tier ---------------------------------------------------------------------


def test_flex_is_off_unless_it_is_switched_on(review, groq_server, monkeypatch):  # noqa: F811
    llm, requests = groq_server()
    review(llm)
    assert requests and not any("service_tier" in r for r in requests)
    monkeypatch.setattr("app.core.config.load_dotenv", lambda path: None)
    monkeypatch.delenv("GROQ_SERVICE_TIER", raising=False)
    assert Settings.from_env().service_tier == ""
    monkeypatch.setenv("GROQ_SERVICE_TIER", "fast")
    with pytest.raises(ValueError, match="empty or flex"):
        Settings.from_env()


def test_a_request_that_flex_has_no_room_for_uses_the_normal_tier(
    review, store, groq_server  # noqa: F811
):
    from tests.integration.test_performance import findings

    good, _ = review(ScriptedLLM())
    full = []

    def reply(body):
        if body.get("service_tier") == "flex" and len(full) < 2:
            full.append(1)
            return Failure(498, "capacity_exceeded")
        return default_reply(body)

    llm, requests = groq_server(reply, service_tier="flex")
    run, _ = review(llm)
    got = timing(store, run)
    assert sum("service_tier" not in r for r in requests) == 2
    assert got["retry_reasons"] == {"flex_full": 2} and got["succeeded"] == 7
    assert findings(store, run) == findings(store, good)


@pytest.mark.parametrize("status", [400, 403])
def test_a_plan_without_flex_gets_a_clear_message(groq_server, status):  # noqa: F811
    llm, requests = groq_server(lambda _: status, service_tier="flex")
    with pytest.raises(LLMUnavailable, match="tier|TIER") as caught:
        llm.run(agent="assessor", system="s", payload={}, schema=AssessmentOutput)
    assert len(requests) == 1 and not caught.value.retryable


# --- Smaller requests and safe reuse ------------------------------------------------------


@pytest.mark.parametrize(
    "schema",
    [ExtractionOutput, AssessmentOutput, RedlineOutput, BlindVerdictOutput, RedlineReviewOutput],
)
def test_only_automatic_titles_leave_the_schema(schema):
    full = schema.model_json_schema()
    lean = _without_titles(full)

    def compare(a, b, names=False):
        if isinstance(a, dict):
            assert set(a) - set(b) <= (set() if names else {"title"}) and set(b) <= set(a)
            for key in b:
                compare(a[key], b[key], not names and key in ("properties", "$defs"))
        elif isinstance(a, list):
            assert len(a) == len(b)
            for x, y in zip(a, b):
                compare(x, y)
        else:
            assert a == b

    compare(full, lean)
    assert len(json.dumps(lean)) < len(json.dumps(full))


def test_a_field_called_title_is_kept():
    schema = {"title": "X", "properties": {"title": {"title": "Title", "type": "string"}}}
    assert _without_titles(schema) == {"properties": {"title": {"type": "string"}}}


@pytest.mark.parametrize("change", [{}, {"model": "other/model"}, {"effort": "high"}])
def test_saved_answers_are_reused_only_for_the_same_model_and_settings(store, change):
    from app.agents.agents import Agents
    from app.ingestion.parser import parse_contract
    from app.pipeline.batching import make_batches
    from app.pipeline.saved import SavedAnswers
    from app.playbook.loader import load_playbook

    contract = parse_contract("a.txt", SAMPLE.read_bytes())
    batch = make_batches(contract, 6000)[0]
    repo.save_contract(store, contract)
    asked = []

    def extract(**options):
        llm = GroqLLM(Settings(groq_api_key="x", **options), Tracer())

        def run(**request):
            asked.append(1)
            return ScriptedLLM().run(**request)

        llm.run = run
        agents = Agents(llm, load_playbook(), SavedAnswers(store, contract.id))
        return agents.extract("r", contract, batch, [])

    extract()
    extract(**change)
    assert len(asked) == (2 if change else 1)


# --- What the page is told ------------------------------------------------------------------


@pytest.fixture
def live():
    """The application with the real adapter and a local stand-in for Groq."""
    servers = []

    def begin(reply):
        server = serve(0, reply)
        servers.append(server)
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        return create_app(
            Settings(groq_api_key="x", groq_base_url=f"http://127.0.0.1:{server.server_port}")
        )

    yield begin
    for server in servers:
        server.shutdown()
        server.server_close()


def watch(client, run_id, until, seconds=15):
    """Every different state the page would be told about."""
    views, deadline = [], time.monotonic() + seconds
    while time.monotonic() < deadline:
        view = client.get(f"/api/runs/{run_id}").json()
        views.append(view)
        if until(view):
            return views
        time.sleep(0.01)
    raise AssertionError(f"not reached; last was {views[-1]}")


FINISHED = ("AWAITING_REVIEW", "FAILED")


def test_progress_reports_waiting_retrying_and_processing_truthfully(live):
    seen = {}

    def reply(body):
        agent = next(a for a in AGENTS if load_prompt(a)[0] == body["messages"][0]["content"])
        seen[agent] = seen.get(agent, 0) + 1
        if agent == "assessor" and seen[agent] == 1:
            return Failure(429, text=MINUTE.format(3000), headers={"retry-after": "1.5"})
        if agent == "redliner" and seen[agent] == 1:
            return Failure(503)
        time.sleep(0.1)
        return default_reply(body)

    with signed_in(live(reply)) as client:
        contract = client.post("/api/contracts/sample").json()["id"]
        run_id = start(client, contract).json()["id"]
        assert start(client, contract).status_code == 409  # no second review of it meanwhile
        views = watch(client, run_id, lambda v: v["status"] in FINISHED)
    assert views[-1]["status"] == "AWAITING_REVIEW" and views[-1]["activity"] == ""
    waiting = [v for v in views if v["activity"] == "waiting"]
    assert {v["stage"] for v in waiting} == {"assessment"}
    assert {v["waiting_seconds"] for v in waiting} >= {1, 2}
    retrying = [v for v in views if v["activity"] == "retrying"]
    assert {"redline"} <= {v["stage"] for v in retrying} <= {"assessment", "redline"}
    processing = [v for v in views if v["activity"] == "processing"]
    assert {"extraction", "assessment", "second_check"} <= {v["stage"] for v in views if v["stage"]}
    assert processing and all(v["waiting_seconds"] == 0 for v in processing)
    for view in views[:-1]:
        assert view["stage"] not in view["stages_done"]
    done = [len(v["stages_done"]) for v in views[:-1]]
    assert done == sorted(done) and "percent" not in json.dumps(views)


def test_progress_says_when_the_contract_is_read_again():
    gate = threading.Event()

    def misread(payload, answer):
        if "problems" in payload:
            gate.wait(10)
        else:
            answer["provisions"] = answer["provisions"][1:]
        return answer

    with signed_in(create_app(Settings(), ScriptedLLM(extractor=misread))) as client:
        contract = client.post("/api/contracts/sample").json()["id"]
        run_id = start(client, contract).json()["id"]
        views = watch(client, run_id, lambda v: v["stage_round"] == 2)
        gate.set()
        assert views[-1]["stage"] == "extraction" and "evidence_check" in views[-1]["stages_done"]
        watch(client, run_id, lambda v: v["status"] == "AWAITING_REVIEW")


def test_a_failed_review_is_reported_as_failed(live):
    with signed_in(live(lambda body: Failure(401))) as client:
        contract = client.post("/api/contracts/sample").json()["id"]
        run_id = start(client, contract).json()["id"]
        last = watch(client, run_id, lambda v: v["status"] in FINISHED)[-1]
    assert (last["status"], last["activity"], last["stage"]) == ("FAILED", "", "")


def test_unavailable_errors_carry_their_cost(groq_server):  # noqa: F811
    llm, _ = groq_server(lambda _: 401)
    with pytest.raises(LLMUnavailable) as caught:
        llm.run(agent="assessor", system="s", payload={}, schema=AssessmentOutput)
    assert caught.value.stats.requests == 1
