import json
import logging
import random
import re
import threading
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Literal

import groq
from groq.types.chat import ChatCompletion
from pydantic import BaseModel, ValidationError

from app.core.config import Settings
from app.core.observability import Tracer
from app.llm.base import LLMOutputError, LLMResult, LLMTooLarge, LLMUnavailable, Tool, ToolCall

log = logging.getLogger(__name__)

ATTEMPTS = 2  # for an unusable answer
FAILURES = 4  # tries when Groq is down, unreachable or gives no waiting time
REQUEST_BUDGET = 300  # seconds one request may take, including every wait and retry
TIMEOUT = 60.0
BACKOFF = 1.0  # seconds; doubles with each failure
UNKNOWN_RESET = timedelta(minutes=15)  # when a daily limit comes without a time
# Models on which Groq guarantees that output follows the schema. Others only try to.
STRICT_MODELS = {"openai/gpt-oss-20b", "openai/gpt-oss-120b"}
# Groq reports unusable model output as a 400 with one of these codes.
OUTPUT_ERRORS = {"json_validate_failed", "tool_use_failed", "output_parse_failed"}


class RateGate:
    """Makes every thread wait together when Groq asks for a pause."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._resume_at = 0.0
        self._closed = threading.Event()

    def pause(self, seconds: float) -> None:
        with self._lock:
            self._resume_at = max(self._resume_at, time.monotonic() + seconds)

    def remaining(self) -> float:
        return max(self._resume_at - time.monotonic(), 0.0)

    def wait(self, deadline: float) -> None:
        """Return when requests may be sent. Raise if that is after the deadline."""
        while (delay := self.remaining()) > 0:
            if time.monotonic() + delay > deadline:
                raise _rate_limited(delay)
            self.sleep(delay)
        self.sleep(0)

    def sleep(self, seconds: float) -> None:
        if self._closed.wait(seconds):
            raise LLMUnavailable("The server is shutting down.", "stopped")

    def close(self) -> None:
        """Wake every waiting thread, so a shutdown is not held up."""
        self._closed.set()


class GroqLLM:
    provider = "groq"

    def __init__(self, settings: Settings, tracer: Tracer) -> None:
        self._client = groq.Groq(
            api_key=settings.groq_api_key,
            # The SDK adds /openai/v1 to every path itself.
            base_url=settings.groq_base_url.rstrip("/").removesuffix("/openai/v1"),
            timeout=TIMEOUT,
            # The SDK would retry on its own, unseen by the gate that pauses all threads.
            max_retries=0,
        )
        self._model = settings.model
        self._effort = settings.effort
        self._max_tokens = settings.max_completion_tokens
        self._tracer = tracer
        self._gate = RateGate()
        self._quota: LLMUnavailable | None = None

    def waiting_seconds(self) -> float:
        """How long requests are being held back by a rate limit."""
        return self._gate.remaining()

    def quota_block(self) -> LLMUnavailable | None:
        """The daily-limit error, for as long as Groq said it would last."""
        if self._quota and self._quota.retry_at > datetime.now(UTC):
            return self._quota
        return None

    def close(self) -> None:
        self._gate.close()

    def run[T: BaseModel](
        self, *, agent: str, system: str, payload: dict, schema: type[T], tools: Sequence[Tool] = ()
    ) -> LLMResult[T]:
        with self._tracer.observe(agent, "agent", content=payload) as span:
            for attempt in range(1, ATTEMPTS + 1):
                try:
                    result = self._attempt(agent, system, payload, schema, tools)
                except LLMOutputError as exc:
                    log.warning("%s attempt %d gave unusable output: %s", agent, attempt, exc)
                    if attempt == ATTEMPTS or isinstance(exc, LLMTooLarge):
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
        """Send one request. This is the only place that waits or retries.

        Errors are raised "from None" because Groq's messages can repeat the model's output.
        """
        deadline = time.monotonic() + REQUEST_BUDGET
        failures = 0
        while True:
            if blocked := self.quota_block():
                raise _copy(blocked)
            self._gate.wait(deadline)
            try:
                return self._client.chat.completions.create(**request)
            except groq.RateLimitError as exc:
                delay = _retry_after(exc)
                if _limit_period(exc) == "day":
                    self._quota = _daily_limit(delay)
                    raise _copy(self._quota) from None
                if delay is None:
                    failures += 1
                    if failures >= FAILURES:
                        raise _rate_limited(None) from None
                    delay = _backoff(failures)
                if time.monotonic() + delay > deadline:
                    raise _rate_limited(delay) from None
                log.info("Groq rate limit: pausing for %.0f seconds", delay)
                # The extra moment keeps threads from all returning at the same instant.
                self._gate.pause(delay + random.uniform(0, min(delay * 0.1, 1)))
                continue
            except groq.AuthenticationError:
                raise LLMUnavailable(
                    "Groq rejected the API key. Check GROQ_API_KEY.", "configuration", retryable=False
                ) from None
            except groq.PermissionDeniedError:
                raise LLMUnavailable(
                    "This API key may not use the configured model.", "configuration", retryable=False
                ) from None
            except groq.NotFoundError:
                raise LLMUnavailable(
                    f"The model {self._model!r} was not found. Check GROQ_MODEL.",
                    "configuration",
                    retryable=False,
                ) from None
            except groq.APIStatusError as exc:
                code = _error_code(exc)
                if exc.status_code == 422 or code in OUTPUT_ERRORS:
                    raise LLMOutputError(f"Groq rejected the model's output ({code})") from None
                log.error("Groq API error %s (%s)", exc.status_code, code)
                if exc.status_code == 413:
                    raise LLMTooLarge("the text is too large for your Groq plan's token limit") from None
                problem = f"Groq returned an error ({exc.status_code})."
                if exc.status_code < 500 and exc.status_code not in (408, 498):
                    raise LLMUnavailable(problem, "configuration", retryable=False) from None
                delay = _retry_after(exc)
            except groq.APITimeoutError:
                problem, delay = "Groq took too long to answer.", None
            except groq.APIConnectionError:
                problem, delay = "Groq could not be reached.", None

            failures += 1
            delay = _backoff(failures) if delay is None else delay
            if failures >= FAILURES or time.monotonic() + delay > deadline:
                raise LLMUnavailable(f"{problem} Try again in a few minutes.")
            log.info("%s Retrying in %.1f seconds", problem, delay)
            self._gate.sleep(delay)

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


def _error_text(exc: groq.APIStatusError) -> str:
    """For classification only. It can name the organisation, so it is never logged or shown."""
    body = exc.body if isinstance(exc.body, dict) else {}
    error = body.get("error", body)
    return str(error.get("message") or "") if isinstance(error, dict) else ""


def _limit_period(exc: groq.RateLimitError) -> Literal["day", "minute", "unknown"]:
    """Which limit was hit, from what Groq says and never from the length of the wait."""
    text = _error_text(exc)
    if re.search(r"\bper day\b|\b(?:RPD|TPD)\b", text, re.IGNORECASE):
        return "day"
    if re.search(r"\bper minute\b|\b(?:RPM|TPM)\b", text, re.IGNORECASE):
        return "minute"
    # Groq documents this header as the requests left today, not this minute.
    if exc.response.headers.get("x-ratelimit-remaining-requests", "").strip() == "0":
        return "day"
    return "unknown"


def _retry_after(exc: groq.APIStatusError) -> float | None:
    """Seconds to wait, from the header (a number or a date) or else from the message."""
    header = exc.response.headers.get("retry-after", "").strip()
    seconds = None
    try:
        seconds = float(header)
    except ValueError:
        try:
            seconds = (parsedate_to_datetime(header) - datetime.now(UTC)).total_seconds()
        except (TypeError, ValueError):
            found = re.search(
                r"try again in (?:(\d+)h)?(?:(\d+)m(?!s))?(?:([\d.]+)(ms|s))?", _error_text(exc)
            )
            if found and any(found.groups()):
                hours, minutes, rest, unit = found.groups()
                seconds = int(hours or 0) * 3600 + int(minutes or 0) * 60
                seconds += float(rest or 0) / (1000 if unit == "ms" else 1)
    if seconds is None or not 0 <= seconds < 7 * 86400:
        return None
    return max(seconds, 0.05)


def _backoff(failures: int) -> float:
    return BACKOFF * 2 ** (failures - 1) * random.uniform(0.75, 1.25)


def _daily_limit(delay: float | None) -> LLMUnavailable:
    wait = timedelta(seconds=delay) if delay is not None else UNKNOWN_RESET
    when = (
        f"Groq allows more requests in about {_duration(delay)}."
        if delay is not None
        else "Groq did not say when it resets."
    )
    return LLMUnavailable(
        f"Groq's daily limit for this account has been used up. {when}",
        "daily_quota",
        retry_at=datetime.now(UTC) + wait,
    )


def _rate_limited(delay: float | None) -> LLMUnavailable:
    if delay is None:
        return LLMUnavailable("Groq is limiting requests. Try again in a few minutes.", "rate_limited")
    return LLMUnavailable(
        f"Groq is limiting requests and asked for a pause of about {_duration(delay)}.",
        "rate_limited",
        retry_at=datetime.now(UTC) + timedelta(seconds=delay),
    )


def _copy(error: LLMUnavailable) -> LLMUnavailable:
    """A fresh exception for each thread, so tracebacks are not shared."""
    return LLMUnavailable(
        str(error), error.code, retryable=error.retryable, retry_at=error.retry_at
    )


def _duration(seconds: float) -> str:
    if seconds < 90:
        return f"{max(round(seconds), 1)} seconds"
    minutes = round(seconds / 60)
    return f"{minutes} minutes" if minutes < 90 else f"{round(minutes / 60)} hours"
