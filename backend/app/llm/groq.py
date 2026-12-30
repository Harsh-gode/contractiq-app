import json
import logging
import threading
import time
from collections.abc import Sequence

import groq
from groq.types.chat import ChatCompletion
from pydantic import BaseModel, ValidationError

from app.core.config import Settings
from app.core.observability import Tracer
from app.llm.base import LLMOutputError, LLMResult, LLMUnavailable, Tool, ToolCall

log = logging.getLogger(__name__)

ATTEMPTS = 2
MAX_RATE_WAIT = 120  # seconds; a longer wait means a daily limit, not a per-minute one
RATE_DEADLINE = 600
# Models on which Groq guarantees that output follows the schema. Others only try to.
STRICT_MODELS = {"openai/gpt-oss-20b", "openai/gpt-oss-120b"}
# Groq reports unusable model output as a 400 with one of these codes.
OUTPUT_ERRORS = {"json_validate_failed", "tool_use_failed", "output_parse_failed"}


class RateGate:
    """Makes every thread wait together when Groq asks for a pause."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._resume_at = 0.0

    def pause(self, seconds: float) -> None:
        with self._lock:
            self._resume_at = max(self._resume_at, time.monotonic() + seconds)

    def wait(self) -> None:
        while (delay := self._resume_at - time.monotonic()) > 0:
            time.sleep(delay)


class GroqLLM:
    provider = "groq"

    def __init__(self, settings: Settings, tracer: Tracer) -> None:
        self._client = groq.Groq(
            api_key=settings.groq_api_key,
            # The SDK adds /openai/v1 to every path itself.
            base_url=settings.groq_base_url.rstrip("/").removesuffix("/openai/v1"),
            timeout=120.0,
        )
        self._model = settings.model
        self._effort = settings.effort
        self._max_tokens = settings.max_completion_tokens
        self._tracer = tracer
        self._gate = RateGate()

    def run[T: BaseModel](
        self, *, agent: str, system: str, payload: dict, schema: type[T], tools: Sequence[Tool] = ()
    ) -> LLMResult[T]:
        with self._tracer.observe(agent, "agent", content=payload) as span:
            for attempt in range(1, ATTEMPTS + 1):
                try:
                    result = self._attempt(agent, system, payload, schema, tools)
                except LLMOutputError as exc:
                    log.warning("%s attempt %d gave unusable output: %s", agent, attempt, exc)
                    if attempt == ATTEMPTS:
                        span.update(level="ERROR", status_message=str(exc))
                        raise
                else:
                    span.update(
                        content=result.parsed.model_dump(mode="json"),
                        metadata={"attempts": attempt, "tool_calls": len(result.tool_calls)},
                    )
                    return result
        raise AssertionError("unreachable")

    def _attempt[T: BaseModel](
        self, agent: str, system: str, payload: dict, schema: type[T], tools: Sequence[Tool]
    ) -> LLMResult[T]:
        """Groq cannot combine tools with a structured answer, so they are separate requests."""
        messages: list[dict] = [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False, indent=1)},
        ]
        calls: list[ToolCall] = []
        responses: list[ChatCompletion] = []
        if tools:
            response = self._create(
                agent, messages, tools=[_tool_schema(t) for t in tools], tool_choice="required"
            )
            responses.append(response)
            results = self._run_tools(response, tools, calls)
            messages.append(
                {
                    "role": "user",
                    "content": "Tool results:\n" + json.dumps(results, ensure_ascii=False, indent=1),
                }
            )
        response = self._create(agent, messages, response_format=self._response_format(schema))
        responses.append(response)

        choice = response.choices[0]
        # Read the answer only at the one stop that means it is complete.
        if choice.finish_reason != "stop":
            raise LLMOutputError(f"the model stopped early ({choice.finish_reason})")
        if not choice.message.content:
            raise LLMOutputError("the model returned no answer")
        try:
            parsed = schema.model_validate_json(choice.message.content)
        except ValidationError as exc:
            # "from None": the original error quotes contract text, which must not reach logs.
            raise LLMOutputError(
                f"the answer did not match the expected format ({exc.error_count()} problems)"
            ) from None
        usage = [r.usage for r in responses if r.usage]
        return LLMResult(
            parsed,
            response.model,
            sum(u.prompt_tokens for u in usage),
            sum(u.completion_tokens for u in usage),
            calls,
        )

    def _response_format(self, schema: type[BaseModel]) -> dict:
        return {
            "type": "json_schema",
            "json_schema": {
                "name": schema.__name__,
                "strict": self._model in STRICT_MODELS,
                "schema": schema.model_json_schema(),
            },
        }

    def _create(self, agent: str, messages: list[dict], **options) -> ChatCompletion:
        request = {
            "model": self._model,
            "messages": messages,
            "max_completion_tokens": self._max_tokens,
            **options,
        }
        if self._effort:
            request |= {"reasoning_effort": self._effort, "include_reasoning": False}
        with self._tracer.observe(f"{agent}.groq", "generation", model=self._model) as span:
            response = self._send(request)
            if not response.choices:
                raise LLMOutputError("the model returned no answer")
            choice, usage = response.choices[0], response.usage
            span.update(
                content=choice.message.model_dump(mode="json", exclude={"reasoning"}),
                usage_details={
                    "input": usage.prompt_tokens if usage else 0,
                    "output": usage.completion_tokens if usage else 0,
                },
                metadata={"finish_reason": choice.finish_reason, "request_id": response.id},
            )
        return response

    def _send(self, request: dict) -> ChatCompletion:
        """Send one request, waiting out per-minute limits.

        Errors are raised "from None" because Groq's messages can repeat the model's output.
        """
        deadline = time.monotonic() + RATE_DEADLINE
        while True:
            self._gate.wait()
            try:
                return self._client.chat.completions.create(**request)
            except groq.RateLimitError as exc:
                delay = _retry_after(exc)
                if delay is None:
                    raise LLMUnavailable("Groq's rate limit was reached. Try again shortly.") from None
                if delay > MAX_RATE_WAIT:
                    raise LLMUnavailable(
                        "Groq's daily rate limit was reached. "
                        f"It allows more requests in about {_duration(delay)}."
                    ) from None
                if time.monotonic() + delay > deadline:
                    raise LLMUnavailable("Groq's rate limit kept blocking this review.") from None
                log.info("Groq rate limit: pausing for %.0f seconds", delay)
                self._gate.pause(delay)
            except groq.AuthenticationError:
                raise LLMUnavailable("Groq rejected the API key. Check GROQ_API_KEY.") from None
            except groq.PermissionDeniedError:
                raise LLMUnavailable("This API key may not use the configured model.") from None
            except groq.NotFoundError:
                raise LLMUnavailable(
                    f"The model {self._model!r} was not found. Check GROQ_MODEL."
                ) from None
            except groq.APIStatusError as exc:
                code = _error_code(exc)
                if exc.status_code == 422 or code in OUTPUT_ERRORS:
                    raise LLMOutputError(f"Groq rejected the model's output ({code})") from None
                log.error("Groq API error %s (%s)", exc.status_code, code)
                if exc.status_code == 413:
                    raise LLMUnavailable(
                        "This contract is too large for your Groq plan's token limit."
                    ) from None
                raise LLMUnavailable(f"Groq returned an error ({exc.status_code}).") from None
            except groq.APIConnectionError:
                raise LLMUnavailable("Groq could not be reached. Check the network.") from None

    def _run_tools(
        self, response: ChatCompletion, tools: Sequence[Tool], calls: list[ToolCall]
    ) -> list[dict]:
        choice = response.choices[0]
        if choice.finish_reason != "tool_calls" or not choice.message.tool_calls:
            raise LLMOutputError(f"the model did not call a tool ({choice.finish_reason})")
        by_name = {t.name: t for t in tools}
        results = []
        for call in choice.message.tool_calls:
            name, arguments = call.function.name, call.function.arguments
            with self._tracer.observe(name, "tool", input=arguments) as span:
                try:
                    tool = by_name[name]
                    output = tool.run(tool.args.model_validate_json(arguments))
                    failed = False
                except (KeyError, ValidationError):
                    output, failed = "Invalid tool call: unknown tool or arguments.", True
                span.update(output=output)
            if not failed:
                calls.append(ToolCall(name, json.loads(arguments), output))
            results.append({"tool": name, "input": arguments, "output": output})
        if not calls:
            raise LLMOutputError("the model made no valid tool call")
        return results


def _tool_schema(tool: Tool) -> dict:
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description,
            "parameters": tool.args.model_json_schema(),
        },
    }


def _error_code(exc: groq.APIStatusError) -> str:
    body = exc.body if isinstance(exc.body, dict) else {}
    error = body.get("error", body)
    if not isinstance(error, dict):
        return "unknown"
    return str(error.get("code") or error.get("type") or "unknown")


def _retry_after(exc: groq.RateLimitError) -> float | None:
    try:
        return max(float(exc.response.headers["retry-after"]), 0.05)
    except (KeyError, ValueError):
        return None


def _duration(seconds: float) -> str:
    minutes = round(seconds / 60)
    return f"{minutes} minutes" if minutes < 90 else f"{round(minutes / 60)} hours"
