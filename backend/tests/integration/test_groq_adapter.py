"""The real Groq SDK and adapter, talking to a local server instead of Groq.

This proves request format and error handling. It says nothing about real model quality:
`tests/evals/live_check.py` covers that.
"""

import logging
import threading
import time
from pathlib import Path

import pytest

from app.core.config import Settings
from app.core.observability import Tracer
from app.domain.agent_io import AssessmentOutput
from app.llm.base import LLMOutputError, LLMUnavailable
from app.llm.groq import GroqLLM
from app.playbook.loader import load_playbook
from app.playbook.tool import lookup_tool
from tests.scripted_model import (
    Failure,
    default_reply,
    load_prompt,
    message,
    serve,
    tool_message,
)

PAYLOAD = {"topic": "PAYMENT_TERMS", "quote": "Customer shall pay each invoice within 15 days."}
KEY = "gsk_test_do_not_leak"


@pytest.fixture
def ask():
    servers = []

    def run(reply, tools=True, **options):
        requests = []

        def record(body):
            requests.append(body)
            return reply(body) if callable(reply) else reply

        server = serve(0, record)
        servers.append(server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        settings = Settings(
            groq_api_key=KEY,
            groq_base_url=f"http://127.0.0.1:{server.server_port}/openai/v1",
            **options,
        )
        llm = GroqLLM(settings, Tracer())
        llm._client = llm._client.with_options(max_retries=0)
        used = (lookup_tool(load_playbook()),) if tools else ()

        def call():
            return llm.run(
                agent="assessor", system=load_prompt("assessor")[0], payload=PAYLOAD,
                schema=AssessmentOutput, tools=used,
            )

        return call, requests

    yield run
    for server in servers:
        server.shutdown()
        server.server_close()


def test_tool_loop_and_structured_answer(ask):
    call, requests = ask(default_reply)
    result = call()
    assert (result.parsed.rule_id, result.parsed.verdict) == ("P-06", "NON_COMPLIANT")
    assert result.tool_calls[0].output["rules"][0]["rule_id"] == "P-06"
    assert (result.input_tokens, result.output_tokens) == (200, 40)
    first, second = requests
    # Groq refuses tools and structured output in the same request.
    assert first["tool_choice"] == "required" and "response_format" not in first
    assert second["response_format"]["type"] == "json_schema" and "tools" not in second
    assert second["response_format"]["json_schema"]["strict"] is True
    assert "Net 30" in second["messages"][-1]["content"]
    for request in requests:
        assert request["model"] == "openai/gpt-oss-120b"
        assert (request["reasoning_effort"], request["include_reasoning"]) == ("medium", False)
        assert request["max_completion_tokens"] == 4096


def test_model_is_configurable(ask):
    call, requests = ask(default_reply, model="other/model", effort="")
    call()
    assert requests[1]["model"] == "other/model"
    assert requests[1]["response_format"]["json_schema"]["strict"] is False
    assert "reasoning_effort" not in requests[1] and "include_reasoning" not in requests[1]


@pytest.mark.parametrize(
    "reply",
    [
        message('{"rule_id": "P-0', "length"),
        message(None),
        Failure(400, "json_validate_failed"),
        message(""),
        message("not json"),
        message('{"rule_id": null, "verdict": "FINE"}'),
    ],
)
def test_incomplete_or_malformed_answers_are_rejected_after_one_retry(ask, reply):
    call, requests = ask(reply, tools=False)
    with pytest.raises(LLMOutputError):
        call()
    assert len(requests) == 2


def test_a_good_second_attempt_is_used(ask):
    attempts = []

    def flaky(body):
        attempts.append(body)
        return message(None, "length") if len(attempts) == 1 else default_reply(body)

    call, _ = ask(flaky)
    assert call().parsed.rule_id == "P-06"


def test_invalid_tool_call_is_reported_back_to_the_model(ask):
    def mixed(body):
        if not body.get("tools"):
            assert "Invalid tool call" in body["messages"][-1]["content"]
            return default_reply(body)
        reply = tool_message("NONSENSE")
        good = tool_message("PAYMENT_TERMS")["choices"][0]["message"]["tool_calls"]
        reply["choices"][0]["message"]["tool_calls"] += good
        return reply

    call, _ = ask(mixed)
    assert len(call().tool_calls) == 1


@pytest.mark.parametrize(
    "reply",
    [tool_message("NONSENSE"), tool_message("GENERAL", "other_tool"), message("P-06 applies."),
     Failure(400, "tool_use_failed")],
)
def test_an_answer_without_a_valid_lookup_is_never_accepted(ask, reply):
    call, requests = ask(lambda body: reply if body.get("tools") else default_reply(body))
    with pytest.raises(LLMOutputError):
        call()
    assert len(requests) == 2 and all(r.get("tools") for r in requests)


def test_endless_tool_use_is_stopped(ask):
    call, requests = ask(tool_message("PAYMENT_TERMS"))
    with pytest.raises(LLMOutputError, match="stopped early"):
        call()
    assert len(requests) == 4


@pytest.mark.parametrize(
    ("status", "text"),
    [(401, "API key"), (403, "may not use"), (404, "not found"), (429, "rate limit"),
     (500, "500"), (413, "too large"), (400, "400")],
)
def test_api_errors_stop_the_run_with_a_clear_message(ask, status, text):
    call, requests = ask(status)
    with pytest.raises(LLMUnavailable, match=text):
        call()
    assert len(requests) == 1


def test_unreachable_server():
    settings = Settings(groq_api_key=KEY, groq_base_url="http://127.0.0.1:9/openai/v1")
    llm = GroqLLM(settings, Tracer())
    llm._client = llm._client.with_options(max_retries=0)
    with pytest.raises(LLMUnavailable, match="could not be reached"):
        llm.run(agent="assessor", system="x", payload={}, schema=AssessmentOutput)


def test_timeout_is_reported(ask):
    def slow(body):
        time.sleep(1)
        return default_reply(body)

    call, _ = ask(slow)
    llm = call.__closure__  # the adapter is private to the fixture, so shorten its client timeout
    adapter = next(c.cell_contents for c in llm if isinstance(c.cell_contents, GroqLLM))
    adapter._client = adapter._client.with_options(timeout=0.2)
    with pytest.raises(LLMUnavailable, match="could not be reached"):
        call()


def test_per_minute_limit_is_waited_out(ask):
    started = time.monotonic()
    replies = [Failure(429, headers={"retry-after": "0.3"})]
    call, requests = ask(lambda body: replies.pop() if replies else default_reply(body))
    assert call().parsed.rule_id == "P-06"
    assert len(requests) == 3 and time.monotonic() - started >= 0.3


def test_daily_limit_stops_at_once_and_says_when_to_return(ask):
    call, requests = ask(Failure(429, headers={"retry-after": "7200"}))
    with pytest.raises(LLMUnavailable, match="daily rate limit.*2 hours"):
        call()
    assert len(requests) == 1


@pytest.mark.parametrize(
    "reply",
    [Failure(400, "json_validate_failed", "SECRET CONTRACT TEXT"),
     Failure(500, "x", "SECRET CONTRACT TEXT"), message("SECRET CONTRACT TEXT"), 401],
)
def test_errors_and_logs_never_contain_the_key_or_contract_text(ask, caplog, reply):
    caplog.set_level(logging.INFO)
    call, _ = ask(reply, tools=False)
    with pytest.raises((LLMOutputError, LLMUnavailable)) as caught:
        call()
    assert caught.value.__suppress_context__ or caught.value.__context__ is None
    for text in (str(caught.value), caplog.text):
        assert KEY not in text and "SECRET" not in text


def test_all_five_agent_roles_use_strict_compatible_schemas():
    from app.domain import agent_io

    def check(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert node["additionalProperties"] is False
                assert set(node["required"]) == set(node["properties"])
            for value in node.values():
                check(value)
        elif isinstance(node, list):
            for value in node:
                check(value)

    for name in ("ExtractionOutput", "AssessmentOutput", "RedlineOutput", "BlindVerdictOutput",
                 "RedlineReviewOutput"):
        check(getattr(agent_io, name).model_json_schema())


def test_secrets_are_not_shown_in_settings():
    settings = Settings(groq_api_key="gsk-1", langfuse_secret_key="lf-1")
    assert not any(secret in repr(settings) for secret in ("gsk-1", "lf-1"))


def test_settings_from_environment(monkeypatch):
    monkeypatch.setattr("app.core.config.load_dotenv", lambda path: None)
    for name in ("GROQ_MODEL", "GROQ_BASE_URL", "GROQ_REASONING_EFFORT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GROQ_API_KEY", KEY)
    settings = Settings.from_env()
    assert settings.groq_api_key == KEY
    assert settings.model == "openai/gpt-oss-120b"
    assert settings.groq_base_url == "https://api.groq.com/openai/v1"
    assert str(GroqLLM(settings, Tracer())._client.base_url) == "https://api.groq.com"
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-20b")
    monkeypatch.setenv("GROQ_REASONING_EFFORT", "")
    settings = Settings.from_env()
    assert (settings.model, settings.effort) == ("openai/gpt-oss-20b", "")


@pytest.mark.parametrize("script", ["evals/live_check.py", "e2e/browser_check.py"])
def test_scripts_that_pytest_does_not_run_still_compile(script):
    path = Path(__file__).parents[1] / script
    compile(path.read_text(encoding="utf-8"), str(path), "exec")
