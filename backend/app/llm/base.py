import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol

from pydantic import BaseModel


LIMITS = {"tokens_per_minute", "requests_per_minute", "rate_limit"}  # reasons for a refusal


@dataclass
class CallStats:
    """What one agent call cost, with every attempt. It never holds contract text."""

    requests: int = 0
    # Why requests were sent again, and how often. Fixed names only, never Groq's own text.
    retry_reasons: dict[str, int] = field(default_factory=dict)
    queued: float = 0.0  # seconds in ContractIQ's own queue, so that the request would fit
    limited: float = 0.0  # seconds held back after Groq refused it because of a limit
    backing_off: float = 0.0  # seconds between an outage and the next try
    answering: float = 0.0  # seconds between sending requests and receiving their answers
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0  # part of the input; Groq does not count these towards its limits
    estimated_tokens: int = 0  # input and output expected for the requests that were answered

    @property
    def waiting(self) -> float:
        return self.queued + self.limited + self.backing_off

    @property
    def refused(self) -> int:
        """Requests that Groq turned away because of a limit."""
        return sum(n for reason, n in self.retry_reasons.items() if reason in LIMITS)

    @property
    def retries(self) -> int:
        return sum(self.retry_reasons.values())

    def retry(self, reason: str) -> None:
        self.retry_reasons[reason] = self.retry_reasons.get(reason, 0) + 1

    @contextmanager
    def time(self, name: Literal["queued", "limited", "backing_off", "answering"]) -> Iterator[None]:
        started = time.monotonic()
        try:
            yield
        finally:
            setattr(self, name, getattr(self, name) + time.monotonic() - started)


class LLMUnavailable(RuntimeError):
    """The provider cannot be used at all, so the run must stop. Shown to the user.

    `retryable` says whether trying again can work without someone changing the setup, and
    `retry_at` when. The interface offers a retry only on that basis.
    """

    stats: CallStats | None = None

    def __init__(
        self,
        message: str,
        code: str = "provider_unavailable",
        *,
        retryable: bool = True,
        retry_at: datetime | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.retry_at = retry_at


class LLMOutputError(RuntimeError):
    """One response was incomplete, refused or malformed. Only that item is affected."""

    stats: CallStats | None = None

    def __init__(self, message: str, reason: str = "unusable_answer") -> None:
        super().__init__(message)
        self.reason = reason  # a fixed name for the timing record


class LLMTooLarge(LLMOutputError):
    """The request exceeds a token limit. Sending it again unchanged cannot work."""


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    args: type[BaseModel]
    run: Callable[[Any], Any]


@dataclass
class ToolCall:
    name: str
    input: Any
    output: Any


@dataclass
class LLMResult[T: BaseModel]:
    parsed: T
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    tool_calls: list[ToolCall] = field(default_factory=list)
    stats: CallStats | None = None


class LLM(Protocol):
    provider: str

    def run[T: BaseModel](
        self, *, agent: str, system: str, payload: dict, schema: type[T], tools: Sequence[Tool] = ()
    ) -> LLMResult[T]: ...
