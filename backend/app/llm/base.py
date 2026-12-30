from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from pydantic import BaseModel


class LLMUnavailable(RuntimeError):
    """The provider cannot be used at all, so the run must stop. Shown to the user."""


class LLMOutputError(RuntimeError):
    """One response was incomplete, refused or malformed. Only that item is affected."""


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
