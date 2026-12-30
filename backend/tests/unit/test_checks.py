import pytest

from app.domain.enums import Topic, Verdict
from app.domain.models import NumericFact
from app.ingestion.parser import parse_contract
from app.pipeline.compliance import choose_rule, resolve_verdict
from app.playbook.loader import load_playbook
from app.validation.evidence import locate_quote, sentences, uncovered_sentences
from app.validation.numeric import numbers_in, quantities, supported_facts

TEXT = (
    "1. Notice. Northwind Pvt. Ltd. may leave on 7 days\u2019 written notice. It shall pay costs.\n"
    "2. Repeat. The fee is due. Then again the fee is due. Nothing else applies to either party."
)
CONTRACT = parse_contract("a.txt", TEXT.encode())
ONE, TWO = CONTRACT.clauses
PLAYBOOK = load_playbook()


def test_quote_returns_the_contracts_own_characters():
    span = locate_quote(CONTRACT, ONE, "may leave on  7 days' written\nnotice.")
    assert span.text == "may leave on 7 days\u2019 written notice."
    assert CONTRACT.canonical_text[span.start : span.end] == span.text


@pytest.mark.parametrize(
    "quote",
    ["may leave on 9 days' written notice.", "MAY LEAVE ON 7 DAYS' WRITTEN NOTICE.", "", "   ",
     "may leave ... written notice."],
)
def test_altered_quotes_are_not_found(quote):
    assert locate_quote(CONTRACT, ONE, quote) is None


def test_quote_must_be_in_its_clause_and_unique():
    assert locate_quote(CONTRACT, TWO, "It shall pay costs.") is None
    assert locate_quote(CONTRACT, TWO, "fee is due") is None


def test_sentences_skip_headings_and_abbreviations():
    assert [s.text for s in sentences(CONTRACT, ONE)] == [
        "Northwind Pvt. Ltd. may leave on 7 days\u2019 written notice.", "It shall pay costs.",
    ]


def test_uncovered_sentences_are_found():
    covered = [locate_quote(CONTRACT, ONE, "It shall pay costs.")]
    assert len(uncovered_sentences(CONTRACT, ONE, covered)) == 1


@pytest.mark.parametrize(
    ("text", "fact", "values"),
    [
        ("within thirty (30) days", "payment_days", {30}),
        ("Net 45", "payment_days", {45}),
        ("forty-five calendar days", "payment_days", {45}),
        ("THE THREE (3) MONTHS", "cap_months", {3}),
        ("a twelve-month period", "cap_months", {12}),
        ("30 hours", "notice_days", set()),
        ("2.5 months", "cap_months", set()),
        ("one month", "notice_days", set()),
    ],
)
def test_quantities(text, fact, values):
    assert quantities(text, fact) == values


def test_a_number_the_model_made_up_is_dropped():
    facts = [NumericFact(name="notice_days", value=v) for v in (7, 30)]
    assert supported_facts(facts, "on 7 days' notice") == [facts[0]]


def test_numbers_in_ignores_the_word_one():
    assert numbers_in("one party, thirty (30) days, 2%") == {30, 2}


def test_model_cannot_overrule_a_number():
    short = [NumericFact(name="notice_days", value=7)]
    long = [NumericFact(name="notice_days", value=30)]
    rule = PLAYBOOK.rule("P-02")
    assert resolve_verdict(rule, short, Verdict.COMPLIANT).verdict == Verdict.NON_COMPLIANT
    assert resolve_verdict(rule, long, Verdict.NON_COMPLIANT).verdict == Verdict.COMPLIANT
    assert resolve_verdict(rule, [], Verdict.COMPLIANT).verdict == Verdict.NEEDS_CLARIFICATION


def test_renewal_needs_both_the_number_and_the_penalty_condition():
    rule, ok = PLAYBOOK.rule("P-03"), [NumericFact(name="renewal_notice_days", value=60)]
    assert resolve_verdict(rule, ok, Verdict.COMPLIANT).verdict == Verdict.COMPLIANT
    assert resolve_verdict(rule, ok, Verdict.NON_COMPLIANT).verdict == Verdict.NON_COMPLIANT
    assert resolve_verdict(rule, ok, None).verdict == Verdict.NEEDS_CLARIFICATION


@pytest.mark.parametrize("judged", list(Verdict))
def test_liability_never_gets_a_firm_verdict(judged):
    facts = [NumericFact(name="cap_months", value=3)]
    result = resolve_verdict(PLAYBOOK.rule("P-01"), facts, judged)
    assert result.verdict == Verdict.NEEDS_CLARIFICATION
    assert len(result.readings) == 2


@pytest.mark.parametrize(
    ("topic", "claimed", "retrieved", "rule_id", "sound"),
    [
        (Topic.PAYMENT_TERMS, "P-06", {"P-06"}, "P-06", True),
        (Topic.PAYMENT_TERMS, "P-06", set(), "P-06", False),  # cited without looking it up
        (Topic.PAYMENT_TERMS, "P-99", {"P-06"}, "P-06", False),  # invented rule
        (Topic.PAYMENT_TERMS, None, {"P-06"}, "P-06", False),  # overlooked rule
        (Topic.GENERAL, None, set(), None, True),
        (Topic.GENERAL, "P-99", set(), None, False),
        (Topic.OTHER, "P-02", {"P-02"}, "P-02", True),  # agent found a better topic
    ],
)
def test_rule_references(topic, claimed, retrieved, rule_id, sound):
    rule, ok, _ = choose_rule(PLAYBOOK, topic, claimed, retrieved)
    assert (rule.id if rule else None, ok) == (rule_id, sound)


def test_special_hyphens_in_model_text_are_read_as_hyphens():
    assert quantities("a 30\u2011day notice period", "notice_days") == {30}
