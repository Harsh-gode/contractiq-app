"""Deterministic number handling. The model reads numbers; this code checks and compares them."""

import re

from app.domain.enums import Verdict
from app.domain.models import (
    Comparison,
    NumericCheck,
    NumericFact,
    PlaybookRule,
    ReadingOutcome,
)

UNITS = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
    "fifteen sixteen seventeen eighteen nineteen"
).split()
TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
WORDS = {w: i for i, w in enumerate(UNITS)} | {w: 20 + 10 * i for i, w in enumerate(TENS)}
WORDS |= {f"{t}-{u}": WORDS[t] + WORDS[u] for t in TENS for u in UNITS[1:10]}
WORD = "|".join(sorted(WORDS, key=len, reverse=True))
NUMBER = rf"(?<![\d.,])(?:\d{{1,4}}|\b(?:{WORD}))"
UNIT_OF = {"cap_months": "months?"}


def _value(token: str) -> int:
    return int(token) if token.isdigit() else WORDS[token.lower()]


def quantities(text: str, fact_name: str) -> set[int]:
    """Every value in the text stated in the fact's own unit, such as "30 days"."""
    text = re.sub("[\u2010-\u2015]", "-", text)  # models often write "30-day" with a special hyphen
    unit = UNIT_OF.get(fact_name, "days?")
    pattern = (
        rf"({NUMBER})(?:\s*\(\s*(\d{{1,4}})\s*\))?[\s-]+"
        rf"(?:(?:calendar|business|working|consecutive)\s+)?{unit}\b"
    )
    found: set[int] = set()
    for match in re.finditer(pattern, text, re.IGNORECASE):
        found |= {_value(g) for g in match.groups() if g}
    if unit == "days?":
        found |= {int(m) for m in re.findall(r"\bnet[\s-]*(\d{1,4})\b", text, re.IGNORECASE)}
    return found


def supported_facts(facts: list[NumericFact], text: str) -> list[NumericFact]:
    """Keep only facts whose value and unit really appear in the text."""
    return [f for f in facts if f.value in quantities(text, f.name)]


def numbers_in(text: str) -> set[int]:
    """All numbers in the text. "One" is ignored because it is usually not a quantity."""
    digits = {int(d) for d in re.findall(r"\d+", text)}
    words = {WORDS[w.lower()] for w in re.findall(rf"\b(?:{WORD})\b", text, re.IGNORECASE)}
    return digits | (words - {1})


def compare(check: NumericCheck, facts: list[NumericFact]) -> Comparison | None:
    """Compare a fact with a threshold. None if the fact is absent or contradictory."""
    values = {f.value for f in facts if f.name == check.fact}
    if len(values) != 1:
        return None
    actual = values.pop()
    return Comparison(
        fact=check.fact,
        actual=actual,
        operator=check.operator,
        threshold=check.threshold,
        unit=check.unit,
        passed=meets(check, actual),
    )


def meets(check: NumericCheck, value: int) -> bool:
    return value >= check.threshold if check.operator == "MIN" else value <= check.threshold


def evaluate_readings(rule: PlaybookRule, facts: list[NumericFact]) -> list[ReadingOutcome]:
    """Evaluate an ambiguous rule under every reading, without choosing one."""
    if rule.clarification is None:
        return []
    outcomes = []
    for reading in rule.clarification.readings:
        result = compare(reading.check, facts)
        if result is not None:
            verdict = Verdict.COMPLIANT if result.passed else Verdict.NON_COMPLIANT
            outcomes.append(
                ReadingOutcome(reading_id=reading.id, verdict=verdict, comparison=result)
            )
    return outcomes
