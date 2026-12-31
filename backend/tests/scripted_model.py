"""A rule-based stand-in for the AI model, for tests and offline UI work. It is not an AI model.

`ScriptedLLM` replaces the adapter inside a test. `serve` offers the same answers over HTTP in the
shape of Groq's Chat Completions API, so the real SDK adapter can be exercised without a key:

    python -m tests.scripted_model 8900
"""

import json
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from pydantic import ValidationError

from app.agents.agents import load_prompt
from app.llm.base import LLMOutputError, LLMResult, ToolCall
from app.validation.numeric import quantities

AGENTS = ("extractor", "assessor", "redliner", "validator", "redline_validator")
FACT = {
    "TERMINATION_CONVENIENCE": "notice_days",
    "AUTO_RENEWAL": "renewal_notice_days",
    "PAYMENT_TERMS": "payment_days",
    "LIABILITY_CAP": "cap_months",
}
RULE = {
    "LIABILITY_CAP": "P-01",
    "TERMINATION_CONVENIENCE": "P-02",
    "AUTO_RENEWAL": "P-03",
    "DATA_OWNERSHIP": "P-04",
    "INDEMNIFICATION": "P-05",
    "PAYMENT_TERMS": "P-06",
    "GOVERNING_LAW": "P-07",
}
KEYWORDS = [
    ("indemn", "INDEMNIFICATION"),
    ("convenience", "TERMINATION_CONVENIENCE"),
    ("renew", "AUTO_RENEWAL"),
    ("total liability", "LIABILITY_CAP"),
    ("indirect", "LIABILITY_EXCLUSION"),
    ("interest", "LATE_PAYMENT"),
    ("invoice", "PAYMENT_TERMS"),
    ("laws of", "GOVERNING_LAW"),
    ("insights", "DATA_OWNERSHIP"),
    ("confidential", "CONFIDENTIALITY"),
    ("entire agreement", "GENERAL"),
]


def _topic(sentence: str) -> str:
    return next((t for word, t in KEYWORDS if word in sentence.lower()), "OTHER")


def _facts(topic: str, text: str) -> list[dict]:
    name = FACT.get(topic)
    return [{"name": name, "value": v} for v in sorted(quantities(text, name))] if name else []


def _extract(payload: dict) -> dict:
    provisions: list[dict] = []
    for clause in payload["clauses"]:
        text = clause["text"]
        if clause["heading"] and clause["heading"] in text:  # a later part of a long clause has none
            text = text[text.index(clause["heading"]) + len(clause["heading"]) + 1 :].strip()
        for sentence in re.split(r"(?<=\.)\s+(?=[A-Z])", text):
            topic, last = _topic(sentence), provisions[-1] if provisions else None
            if last and last["clause_id"] == clause["clause_id"] and last["topic"] == topic:
                last["quote"] += " " + sentence
            else:
                provisions.append(
                    {"clause_id": clause["clause_id"], "topic": topic, "quote": sentence}
                )
    for p in provisions:
        p["facts"] = _facts(p["topic"], p["quote"])
        if p["topic"] == "AUTO_RENEWAL":
            p["facts"] = p["facts"][:1]
    return {"provisions": provisions}


def _judge(topic: str, quote: str) -> str:
    if topic not in RULE:
        return "UNMAPPED"
    if topic == "LIABILITY_CAP":
        return "NEEDS_CLARIFICATION"
    if topic in ("DATA_OWNERSHIP", "INDEMNIFICATION", "GOVERNING_LAW"):
        return "NON_COMPLIANT"
    enough = min(quantities(quote, FACT[topic]), default=0) >= 30
    if topic == "AUTO_RENEWAL":
        enough = enough and "without penalty" in quote
    return "COMPLIANT" if enough else "NON_COMPLIANT"


def _assess(payload: dict) -> dict:
    topic = payload["topic"]
    return {
        "rule_id": RULE.get(topic),
        "verdict": _judge(topic, payload["quote"]),
        "rationale": "Scripted test answer, not written by an AI model.",
    }


def _validate(payload: dict) -> dict:
    return {
        "quote_supports_topic": True,
        "facts": _facts(payload["topic"], payload["quote"]),
        **_assess(payload),
    }


def _redline(payload: dict) -> dict:
    text, topic = payload["original"], _topic(payload["original"])
    customer_data = "Customer shall own all data processed under this Agreement."
    if topic == "LIABILITY_CAP":
        text = re.sub(r"\b(six|three) \(\d\)", "twelve (12)", text, flags=re.IGNORECASE)
    elif topic == "DATA_OWNERSHIP":
        text = customer_data
    elif topic == "INDEMNIFICATION":
        text = "Each party shall indemnify the other against claims arising from its own acts."
    elif topic == "GOVERNING_LAW":
        text = "This Agreement is governed by the laws of {{jurisdiction}}."
    else:
        text = re.sub(r"\b\d+ days", "30 days", text)
        if topic == "AUTO_RENEWAL":
            text = text.replace(".", ", and either party may cancel without penalty.", 1)
    return {"replacement_text": text, "explanation": "Scripted test draft."}


def _validate_redline(payload: dict) -> dict:
    return {
        "facts": _facts(_topic(payload["original"]), payload["replacement"]),
        "satisfies_rule": True,
        "changes_unrelated_terms": False,
        "rationale": "Scripted test check.",
    }


ANSWERS = dict(
    zip(AGENTS, (_extract, _assess, _redline, _validate, _validate_redline), strict=True)
)


def respond(agent: str, payload: dict, change=lambda item, answer: answer) -> dict:
    """The whole answer. `change` sees each item as if it had been asked about alone.

    An item for which `change` raises LLMOutputError is left out, as a model might do.
    """
    items = payload.get("provisions", payload.get("drafts"))
    if agent == "extractor" or items is None:
        return change(payload, ANSWERS[agent](payload))
    clauses = {c["clause_id"]: c["text"] for c in payload["clauses"]}
    answers = []
    for item in items:
        single = {**item, "clause": clauses[item["clause_id"]]}
        single["contract_opening"] = payload["contract_opening"]
        try:
            answers.append({"ref": item["ref"], **change(single, ANSWERS[agent](single))})
        except LLMOutputError:
            pass
    return {"items": answers}


class ScriptedLLM:
    """`overrides` maps an agent to a function that alters or replaces its normal answer."""

    provider = "scripted"

    def __init__(self, **overrides: Callable[[dict, dict], dict]) -> None:
        self.overrides = overrides
        self.calls: list[tuple[str, dict]] = []  # one entry per item
        self.requests: list[tuple[str, dict]] = []

    def run(self, *, agent, system, payload, schema, tools=()):
        self.requests.append((agent, payload))

        def change(item, answer):
            self.calls.append((agent, item))
            return self.overrides[agent](item, answer) if agent in self.overrides else answer

        answer = respond(agent, payload, change)
        tool_calls = []
        for tool in tools:
            args = {"topic": payload["topic"]}
            tool_calls.append(ToolCall(tool.name, args, tool.run(tool.args.model_validate(args))))
        try:
            parsed = schema.model_validate(answer)
        except ValidationError as exc:
            raise LLMOutputError("bad format") from exc
        return LLMResult(parsed, "scripted", 1, 1, tool_calls)


PATH = "/openai/v1/chat/completions"


@dataclass
class Failure:
    status: int
    code: str = "scripted"
    text: str = "scripted"
    headers: dict[str, str] = field(default_factory=dict)


def message(
    content: str | None, finish_reason: str = "stop", tool_calls: list[dict] | None = None
) -> dict:
    reply = {"role": "assistant", "content": content}
    if tool_calls:
        reply["tool_calls"] = tool_calls
    return {
        "id": "chatcmpl-scripted", "object": "chat.completion", "created": 0, "model": "scripted",
        "choices": [
            {"index": 0, "message": reply, "logprobs": None, "finish_reason": finish_reason}
        ],
        "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
    }


def tool_message(topic: str, name: str = "lookup_playbook_rules") -> dict:
    function = {"name": name, "arguments": json.dumps({"topic": topic})}
    return message(None, "tool_calls", [{"id": "call_1", "type": "function", "function": function}])


def default_reply(request: dict) -> dict:
    system, user = request["messages"][0]["content"], request["messages"][1]["content"]
    agent = next(a for a in AGENTS if load_prompt(a)[0] == system)
    payload = json.loads(user)
    if request.get("tools"):
        return tool_message(payload["topic"])
    return message(json.dumps(respond(agent, payload)))


def serve(
    port: int, reply: Callable[[dict], dict | int | Failure] = default_reply, delay: float = 0
) -> ThreadingHTTPServer:
    """`reply` returns a message body, or a status code or `Failure` to fail with."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            time.sleep(delay)
            answer = reply(body) if self.path == PATH else 404
            if isinstance(answer, int):
                answer = Failure(answer)
            failed = isinstance(answer, Failure)
            if failed:
                error = {"message": answer.text, "type": "scripted", "code": answer.code}
            data = json.dumps({"error": error} if failed else answer).encode()
            self.send_response(answer.status if failed else 200)
            for name, value in (answer.headers if failed else {}).items():
                self.send_header(name, value)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


if __name__ == "__main__":
    serve(int(sys.argv[1]), delay=0.4).serve_forever()
