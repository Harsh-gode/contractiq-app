import re

from app.domain.models import Clause, ContractDocument, SourceSpan

MIN_SENTENCE = 15
QUOTES = {"'": "['\u2018\u2019]", '"': '["\u201c\u201d]', "-": "[-\u2010\u2011\u2013\u2014]"}
QUOTES |= {c: QUOTES["'"] for c in "\u2018\u2019"} | {c: QUOTES['"'] for c in "\u201c\u201d"}
QUOTES |= {c: QUOTES["-"] for c in "\u2010\u2011\u2013\u2014"}
ABBREVIATION = re.compile(r"\b(?:Pvt|Ltd|Inc|Co|Corp|No|Nos|Sec|Art|Mr|Ms|Dr|vs|e\.g|i\.e)\.$")


class EvidenceError(ValueError):
    pass


def verify_span(contract: ContractDocument, span: SourceSpan) -> None:
    """Raise unless the span is an exact slice of the clause it names."""
    clause = next((c for c in contract.clauses if c.id == span.clause_id), None)
    if clause is None:
        raise EvidenceError(f"unknown clause {span.clause_id!r}")
    if span.start < clause.start or span.end > clause.end:
        raise EvidenceError("quoted text lies outside its clause")
    if contract.canonical_text[span.start : span.end] != span.text:
        raise EvidenceError("quoted text does not match the contract")


def make_span(contract: ContractDocument, clause: Clause, start: int, end: int) -> SourceSpan:
    return SourceSpan(
        clause_id=clause.id, start=start, end=end, text=contract.canonical_text[start:end]
    )


def locate_quote(contract: ContractDocument, clause: Clause, quote: str) -> SourceSpan | None:
    """Find a model's quote in its clause and return the contract's own text.

    Only whitespace and typographic quote or dash styles may differ. A quote that is
    absent, or that appears more than once, returns None.
    """
    words = quote.split()
    if not words:
        return None
    pattern = r"\s+".join("".join(QUOTES.get(c, re.escape(c)) for c in w) for w in words)
    body = contract.canonical_text[clause.start : clause.end]
    matches = list(re.finditer(pattern, body))
    if len(matches) != 1:
        return None
    start, end = matches[0].span()
    return make_span(contract, clause, clause.start + start, clause.start + end)


def sentences(contract: ContractDocument, clause: Clause) -> list[SourceSpan]:
    """The clause's sentences, without its number and heading."""
    body = contract.canonical_text[clause.start : clause.end]
    start = 0
    if clause.number:
        # As a whole word: the "I" of "ARTICLE I" also occurs inside "ARTICLE".
        start = re.search(rf"\b{re.escape(clause.number)}\b", body).end()
    if clause.heading:
        start = body.index(clause.heading, start) + len(clause.heading)
    result = []
    for match in re.finditer(r"[.;](?=\s+[A-Z(\"\u201c\d])|\n|$", body):
        end = match.end()
        if end <= start or ABBREVIATION.search(body[start:end]):
            continue
        lead = re.match(r"[\s.):;]*(?:\d+(?:\.\d+)+\s*)?", body[start:end]).end()
        text = body[start + lead : end].rstrip()
        if len(text) >= MIN_SENTENCE:
            begin = clause.start + start + lead
            result.append(make_span(contract, clause, begin, begin + len(text)))
        start = end
    return result


def uncovered_sentences(
    contract: ContractDocument, clause: Clause, covered: list[SourceSpan]
) -> list[SourceSpan]:
    """Sentences that no extracted provision touches."""
    return [
        s
        for s in sentences(contract, clause)
        if not any(c.start < s.end and s.start < c.end for c in covered)
    ]
