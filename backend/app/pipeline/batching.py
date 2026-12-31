"""Decides what goes into one request. Groq's limits count the prompt plus the longest possible
answer, and allow few requests a day, so requests should be full but never too large."""

from collections.abc import Callable
from dataclasses import dataclass

from app.domain.models import Clause, ContractDocument
from app.validation.evidence import sentences

# The answer repeats the text word for word, so its size follows the input. At about four
# characters a token this leaves over half of the completion limit for structure and reasoning.
CHARS_PER_COMPLETION_TOKEN = 1.5
MIN_SPLIT = 1_000


@dataclass(frozen=True)
class Part:
    """A clause, or a run of whole sentences from a long one."""

    clause: Clause
    start: int
    end: int


Batch = tuple[Part, ...]


def make_batches(contract: ContractDocument, limit: int) -> list[Batch]:
    batches: list[Batch] = []
    current: list[Part] = []
    size = 0
    for clause in contract.clauses:
        if clause.kind != "CLAUSE":
            continue
        for part in _split(contract, Part(clause, clause.start, clause.end), limit):
            length = part.end - part.start
            if current and size + length > limit:
                batches.append(tuple(current))
                current, size = [], 0
            current.append(part)
            size += length
    if current:
        batches.append(tuple(current))
    return batches


def halve(contract: ContractDocument, batch: Batch) -> list[Batch]:
    """Two smaller batches, or an empty list if it cannot usefully be divided."""
    if len(batch) > 1:
        middle = len(batch) // 2
        return [batch[:middle], batch[middle:]]
    length = batch[0].end - batch[0].start
    if length < MIN_SPLIT:
        return []
    parts = _split(contract, batch[0], length // 2 + 1)
    return [(p,) for p in parts] if len(parts) > 1 else []


def _split(contract: ContractDocument, part: Part, limit: int) -> list[Part]:
    """Cut between sentences. A single sentence over the limit is cut at a space."""
    if part.end - part.start <= limit:
        return [part]
    text = contract.canonical_text
    stops = [s.end for s in sentences(contract, part.clause) if part.start < s.end < part.end]
    parts, start = [], part.start
    while part.end - start > limit:
        cut = max((s for s in stops if start < s <= start + limit), default=0)
        if not cut:
            cut = text.rfind(" ", start + 1, start + limit)
            cut = cut if cut > start else start + limit
        parts.append(Part(part.clause, start, cut))
        start = cut
    parts.append(Part(part.clause, start, part.end))
    return parts


def make_groups[T](
    items: list[T], size: Callable[[list[T]], int], max_chars: int, max_items: int
) -> list[list[T]]:
    """Consecutive items that fit in one request. An item over the limit goes alone."""
    groups: list[list[T]] = []
    for item in items:
        if groups and len(groups[-1]) < max_items and size([*groups[-1], item]) <= max_chars:
            groups[-1].append(item)
        else:
            groups.append([item])
    return groups
