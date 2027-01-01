"""Notices wording that a playbook rule is about when no agent linked it to that rule.

The extractor can file a term under the wrong topic, and then both judging agents may find no rule.
This looks only at the words. It never picks a rule, a verdict or a severity: it adds a failed check
that names the rule, so the person who reviews the term knows where to look.
"""

import re

from app.domain.enums import Topic
from app.domain.models import Playbook, PlaybookRule

# Narrow on purpose. A miss changes nothing; a wrong hit costs the reviewer a moment.
SIGNS = {
    Topic.INDEMNIFICATION: r"\bindemnif|\bindemnit|\bhold\s+harmless\b",
    Topic.LIABILITY_CAP: r"\b(?:aggregate|total|maximum)\s+(?:aggregate\s+)?liability\b",
    Topic.TERMINATION_CONVENIENCE:
        r"\bterminat\w+\b[^.]*\b(?:for\s+(?:its\s+)?convenience|without\s+cause|for\s+any\s+reason)\b",
    Topic.AUTO_RENEWAL: r"\bautomatic(?:ally)?\s+(?:be\s+)?(?:renew|extend)|\bauto-?renew",
    Topic.DATA_OWNERSHIP:
        r"\bdata\b[^.]*\b(?:property\s+of|owned\s+by|belongs?\s+to)\b|\b(?:owns?|title\s+to)\b[^.]*\bdata\b",
    Topic.PAYMENT_TERMS:
        r"\bpay\b[^.]*\binvoices?\b[^.]*\bdays?\b|\binvoices?\b[^.]*\b(?:due|payable)\b[^.]*\bdays?\b"
        r"|\bnet\s+\d+\b",
    Topic.GOVERNING_LAW: r"\bgoverned\s+by\b[^.]*\blaws?\b|\bexclusive\s+jurisdiction\b",
}


def possible_rules(playbook: Playbook, text: str) -> list[PlaybookRule]:
    """The rules whose subject the text mentions in so many words."""
    return [
        rule
        for rule in playbook.rules
        if (sign := SIGNS.get(rule.topic)) and re.search(sign, text, re.IGNORECASE)
    ]
