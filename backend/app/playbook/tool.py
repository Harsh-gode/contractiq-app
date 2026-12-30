from pydantic import BaseModel, ConfigDict

from app.domain.enums import Topic
from app.domain.models import Playbook, PlaybookRule, QualitativeCheck
from app.llm.base import Tool


class LookupArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    topic: Topic


def rule_for_agent(rule: PlaybookRule) -> dict:
    """What an agent may see. An unclear rule is marked as such, without its readings."""
    return {
        "rule_id": rule.id,
        "topic": rule.topic,
        "text": rule.text,
        "rationale": rule.rationale,
        "questions": [c.question for c in rule.checks if isinstance(c, QualitativeCheck)],
        "status": "UNDER_CLARIFICATION" if rule.clarification else "ACTIVE",
    }


def lookup_tool(playbook: Playbook) -> Tool:
    return Tool(
        name="lookup_playbook_rules",
        description=(
            "Look up the organisation's playbook rules for one contract topic. Returns the exact "
            "rule text and rule_id, or an empty list if the playbook has no rule on that topic. "
            "This is the only source of rules. Call it once for "
            "each topic that could fit the quoted text."
        ),
        args=LookupArgs,
        run=lambda args: {"rules": [rule_for_agent(r) for r in playbook.for_topic(args.topic)]},
    )
