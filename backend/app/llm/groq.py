import json
import logging
import random
import re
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
from app.llm.base import (
    CallStats,
    LLMOutputError,
    LLMResult,
    LLMTooLarge,
    LLMUnavailable,
    Tool,
    ToolCall,
)
from app.llm.pacing import Pacer
from app.pipeline.batching import CHARS_PER_COMPLETION_TOKEN

log = logging.getLogger(__name__)

ATTEMPTS = 2  # for an unusable answer
FAILURES = 4  # tries when Groq is down, unreachable or gives no waiting time
REQUEST_BUDGET = 300  # seconds one request may take, including every wait and retry
TIMEOUT = 60.0
BACKOFF = 1.0  # seconds; doubles with each failure
# Groq checks the prompt plus part of the longest possible answer against the limit. It does not say
# which part. This share is from a refusal in a real review; later refusals correct it.
ANSWER_SHARE = 0.72
BASE_ANSWER, ITEM_ANSWER = 600, 150  # tokens for reasoning, and for each term judged
CHARS_PER_TOKEN = 4.5  # for the first estimate; real counts replace it
UNKNOWN_RESET = timedelta(minutes=15)  # when a daily limit comes without a time
# Models on which Groq guarantees that output follows the schema. Others only try to.
STRICT_MODELS = {"openai/gpt-oss-20b", "openai/gpt-oss-120b"}
# Groq reports unusable model output as a 400 with one of these codes.
OUTPUT_ERRORS = {"json_validate_failed", "tool_use_failed", "output_parse_failed"}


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
        self._tier = settings.service_tier
        self._max_tokens = settings.max_completion_tokens
        self._short_tokens = min(settings.short_completion_tokens, self._max_tokens)
        self._tracer = tracer
        self._pacer = Pacer()
        self._answer_share = ANSWER_SHARE
        self._chars_per_token = CHARS_PER_TOKEN
        self._quota: LLMUnavailable | None = None

    @property
    def identity(self) -> str:
        """Everything here that can change an answer, so that saved ones are not reused wrongly."""
        return f"{self.provider}/{self._model}/{self._effort}"

    def clock(self) -> dict[str, float]:
        return self._pacer.clock()

    def state(self) -> tuple[str, float]:
        """"processing", "retrying" or "waiting" for capacity, and the seconds until it goes on."""
        return self._pacer.state()

    def quota_block(self) -> LLMUnavailable | None:
        """The daily-limit error, for as long as Groq said it would last."""
        if self._quota and self._quota.retry_at > datetime.now(UTC):
            return self._quota
        return None

    def close(self) -> None:
        self._pacer.close()

    def run[T: BaseModel](
        self, *, agent: str, system: str, payload: dict, schema: type[T], tools: Sequence[Tool] = ()
    ) -> LLMResult[T]:
        started, stats = time.monotonic(), CallStats()
        try:
            return self._run(agent, system, payload, schema, tools, stats)
        except LLMUnavailable as exc:
            exc.stats = stats
            raise
        finally:
            log.info(
                "%s took %.1f s: %.1f waiting, %.1f answering; %d request(s), %d retries %s; "
                "tokens: %d in (%d cached), %d out",
                agent, time.monotonic() - started, stats.waiting, stats.answering,
                stats.requests, stats.retries, stats.retry_reasons,
                stats.input_tokens, stats.cached_tokens, stats.output_tokens,
            )

    def _run[T: BaseModel](
        self, agent: str, system: str, payload: dict, schema: type[T], tools: Sequence[Tool],
        stats: CallStats,
    ) -> LLMResult[T]:
        budget = self._budget(agent, payload)
        with self._tracer.observe(agent, "agent", content=payload) as span:
            for attempt in range(1, ATTEMPTS + 1):
                try:
                    result = self._attempt(agent, system, payload, schema, tools, budget, stats)
                except LLMOutputError as exc:
                    exc.stats = stats
                    log.warning("%s attempt %d gave unusable output: %s", agent, attempt, exc)
                    if attempt == ATTEMPTS or isinstance(exc, LLMTooLarge):
                        span.update(level="ERROR", status_message=str(exc))
                        raise
                    # It may have been cut off, which Groq can also report as bad JSON.
                    budget = self._max_tokens
                    stats.retry(exc.reason)
                else:
                    result.stats = stats
                    span.update(
                        content=result.parsed.model_dump(mode="json"),
                        metadata={"attempts": attempt, "tool_calls": len(result.tool_calls)},
                    )
                    return result
        raise AssertionError("unreachable")

    def _budget(self, agent: str, payload: dict) -> int:
        """The longest answer to allow. Answers that repeat the contract need the full amount."""
        if agent == "extractor":
            return self._max_tokens
        copied = 0
        if agent == "redliner":  # its answer repeats each passage, like the extractor's
            copied = sum(len(draft["original"]) for draft in payload.get("drafts", []))
            if copied > self._short_tokens * CHARS_PER_COMPLETION_TOKEN:
                return self._max_tokens
        items = len(payload.get("provisions") or payload.get("drafts") or [])
        if not items or self._short_tokens == self._max_tokens:
            return self._short_tokens
        # Groq sets the longest answer aside before it accepts a request, so a request about one
        # term should not have to wait for room for ten. Real answers used about half of this.
        enough = BASE_ANSWER + items * ITEM_ANSWER + int(copied / CHARS_PER_COMPLETION_TOKEN)
        return min(enough, self._short_tokens)

    def _attempt[T: BaseModel](
        self, agent: str, system: str, payload: dict, schema: type[T], tools: Sequence[Tool],
        budget: int, stats: CallStats,
    ) -> LLMResult[T]:
        """Groq cannot combine tools with a structured answer, so they are separate requests."""
        messages: list[dict] = [
            {"role": "system", "content": system},
            {"role": "user", "content": _compact(payload)},
        ]
        calls: list[ToolCall] = []
        responses: list[ChatCompletion] = []
        if tools:
            response = self._create(
                agent, messages, budget, stats,
                tools=[_tool_schema(t) for t in tools], tool_choice="required",
            )
            responses.append(response)
            results = self._run_tools(response, tools, calls)
            messages.append(
                {
                    "role": "user",
                    "content": "Tool results:\n" + _compact(results),
                }
            )
        response = self._create(
            agent, messages, budget, stats, response_format=self._response_format(schema)
        )
        responses.append(response)

        choice = response.choices[0]
        # Read the answer only at the one stop that means it is complete.
        if choice.finish_reason != "stop":
            reason = "answer_cut_off" if choice.finish_reason == "length" else "stopped_early"
            raise LLMOutputError(f"the model stopped early ({choice.finish_reason})", reason)
        if not choice.message.content:
            raise LLMOutputError("the model returned no answer", "empty_answer")
        try:
            parsed = schema.model_validate_json(choice.message.content)
        except ValidationError as exc:
            # "from None": the original error quotes contract text, which must not reach logs.
            raise LLMOutputError(
                f"the answer did not match the expected format ({exc.error_count()} problems)",
                "wrong_format",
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
                "schema": _without_titles(schema.model_json_schema()),
            },
        }

    def _create(
        self, agent: str, messages: list[dict], budget: int, stats: CallStats, **options
    ) -> ChatCompletion:
        request = {
            "model": self._model,
            "messages": messages,
            "max_completion_tokens": budget,
            **options,
        }
        if self._effort:
            request |= {"reasoning_effort": self._effort, "include_reasoning": False}
        if self._tier:
            request["service_tier"] = self._tier
        with self._tracer.observe(f"{agent}.groq", "generation", model=self._model) as span:
            response = self._send(request, stats)
            if usage := response.usage:  # a cut-off answer is paid for as well
                stats.input_tokens += usage.prompt_tokens
                stats.output_tokens += usage.completion_tokens
                details = getattr(usage, "prompt_tokens_details", None)
                stats.cached_tokens += getattr(details, "cached_tokens", None) or 0
            if not response.choices:
                raise LLMOutputError("the model returned no answer", "empty_answer")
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

    def _send(self, request: dict, stats: CallStats) -> ChatCompletion:
        """Send one request. This is the only place that waits or retries.

        Errors are raised "from None" because Groq's messages can repeat the model's output.
        """
        deadline = time.monotonic() + REQUEST_BUDGET
        failures, again, refused = 0, False, False
        ticket = self._pacer.ticket()
        size = sum(len(m["content"]) for m in request["messages"])
        size += len(_compact([request.get("response_format"), request.get("tools")]))
        while True:
            if blocked := self.quota_block():
                raise _copy(blocked)
            prompt = size / self._chars_per_token
            needed = prompt + self._answer_share * request["max_completion_tokens"]
            with stats.time("limited" if refused else "queued"):
                self._pacer.enter(
                    ticket, needed, deadline, again=again, too_late=_rate_limited, closed=_stopping
                )
            stats.requests += 1
            again, refused = True, False
            try:
                with stats.time("answering"):
                    raw = self._client.chat.completions.with_raw_response.create(**request)
                    response = raw.parse()
                longest = request["max_completion_tokens"]
                self._learn(ticket, size, needed, longest, response, raw.headers, stats)
                return response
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
                reason = _limit_reason(exc)
                if reason == "tokens_per_minute":
                    self._correct_share(exc, prompt, request["max_completion_tokens"])
                    needed = prompt + self._answer_share * request["max_completion_tokens"]
                # A moment more than asked, so that another server does not return at the same time.
                pause = delay + random.uniform(0, min(delay * 0.1, 1))
                limit = _number(exc.response.headers, "x-ratelimit-limit-tokens")
                self._pacer.refused(ticket, pause, needed, limit)
                if time.monotonic() + delay > deadline:
                    raise _rate_limited(delay) from None
                log.info("Groq rate limit: pausing for %.0f seconds", delay)
                stats.retry(reason)
                refused = True
                continue
            except groq.AuthenticationError:
                raise LLMUnavailable(
                    "Groq rejected the API key. Check GROQ_API_KEY.", "configuration", retryable=False
                ) from None
            except groq.PermissionDeniedError:
                raise LLMUnavailable(
                    "This API key may not use the configured model"
                    + (" or service tier." if self._tier else "."), "configuration", retryable=False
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
                    raise LLMOutputError(
                        f"Groq rejected the model's output ({code})", "rejected_by_groq"
                    ) from None
                log.error("Groq API error %s (%s)", exc.status_code, code)
                if exc.status_code == 413:
                    raise LLMTooLarge("the text is too large for your Groq plan's token limit") from None
                if exc.status_code == 498 and request.pop("service_tier", None):
                    # Flex has no room now. The normal tier has lower limits, but it does answer.
                    log.info("Groq Flex is full: using the normal tier for this request")
                    stats.retry("flex_full")
                    continue
                problem = f"Groq returned an error ({exc.status_code})."
                if self._tier and exc.status_code == 400:
                    problem += " Check that your Groq plan allows GROQ_SERVICE_TIER."
                reason = f"groq_error_{exc.status_code}"
                if exc.status_code < 500 and exc.status_code not in (408, 498):
                    raise LLMUnavailable(problem, "configuration", retryable=False) from None
                delay = _retry_after(exc)
            except groq.APITimeoutError:
                problem, delay, reason = "Groq took too long to answer.", None, "timeout"
            except groq.APIConnectionError:
                problem, delay, reason = "Groq could not be reached.", None, "connection_failed"
            finally:
                self._pacer.failed(ticket)  # does nothing if the outcome is already recorded

            failures += 1
            delay = _backoff(failures) if delay is None else delay
            if failures >= FAILURES or time.monotonic() + delay > deadline:
                raise LLMUnavailable(f"{problem} Try again in a few minutes.")
            log.info("%s Retrying in %.1f seconds", problem, delay)
            with stats.time("backing_off"):
                self._pacer.back_off(ticket, delay, _stopping)
            stats.retry(reason)

    def _learn(
        self, ticket: int, size: int, needed: float, longest: int, response: ChatCompletion,
        headers, stats: CallStats,
    ) -> None:
        """Correct the estimates with what Groq reports."""
        stats.estimated_tokens += round(needed)
        used = 0.0
        if usage := response.usage:
            details = getattr(usage, "prompt_tokens_details", None)
            cached = getattr(details, "cached_tokens", None) or 0
            used = usage.prompt_tokens + usage.completion_tokens - cached
            if usage.prompt_tokens:
                # Halfway, so that one unusual text does not upset the next estimate.
                measured = min(max(size / usage.prompt_tokens, 1.0), 8.0)
                self._chars_per_token = (self._chars_per_token + measured) / 2
        left = _number(headers, "x-ratelimit-remaining-tokens")
        if left is not None and usage:
            # Groq took this figure when it accepted the request, with the longest possible answer
            # set aside. What was not used comes back. Without this, the estimate only ever falls.
            left += max(usage.prompt_tokens + longest - used, 0.0)
        self._pacer.answered(ticket, used, _number(headers, "x-ratelimit-limit-tokens"), left)

    def _correct_share(self, exc: groq.RateLimitError, prompt: float, longest: int) -> None:
        """Groq's refusal often says how many tokens it counted. Without that, assume more."""
        found = re.search(r"\bRequested ~?(\d+)", _error_text(exc))
        share = (int(found[1]) - prompt) / longest if found else self._answer_share + 0.1
        self._answer_share = min(max(share, 0.0), 1.0)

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


def _compact(value: object) -> str:
    """JSON without indentation or spaces between its parts. Text inside it is unchanged."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _without_titles(schema: dict) -> dict:
    """Pydantic names every field twice, as "rule_id" and as "Rule Id". Groq counts both copies in
    every request, and the second one says nothing."""

    def clean(node, names=False):
        if isinstance(node, dict):
            return {
                key: clean(value, names=not names and key in ("properties", "$defs"))
                for key, value in node.items()
                if names or key != "title"  # a field may itself be called "title"
            }
        return [clean(value) for value in node] if isinstance(node, list) else node

    return clean(schema)


def _number(headers, name: str) -> float | None:
    try:
        value = float(headers.get(name, ""))
    except ValueError:
        return None
    return value if 0 <= value < float("inf") else None


def _stopping() -> LLMUnavailable:
    return LLMUnavailable("The server is shutting down.", "stopped")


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


def _limit_reason(exc: groq.RateLimitError) -> str:
    text = _error_text(exc)
    if re.search(r"\btokens per minute\b|\bTPM\b", text, re.IGNORECASE):
        return "tokens_per_minute"
    if re.search(r"\brequests per minute\b|\bRPM\b", text, re.IGNORECASE):
        return "requests_per_minute"
    return "rate_limit"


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
