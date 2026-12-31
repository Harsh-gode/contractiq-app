from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from pydantic import BaseModel


class LLMUnavailable(RuntimeError):
    """The provider cannot be used at all, so the run must stop. Shown to the user.

    `retryable` says whether trying again can work without someone changing the setup, and
    `retry_at` when. The interface offers a retry only on that basis.
    """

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


class LLM(Protocol):
    provider: str

    def run[T: BaseModel](
        self, *, agent: str, system: str, payload: dict, schema: type[T], tools: Sequence[Tool] = ()
    ) -> LLMResult[T]: ...
