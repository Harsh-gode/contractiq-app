import io
from pathlib import Path

import docx
import pytest

from app.api.routes import SAMPLE
from app.ingestion.parser import IngestionError, parse_contract

FILLER = "The parties agree to the terms that are set out in this document in full."


def make_docx(paragraphs):
    document, buffer = docx.Document(), io.BytesIO()
    for p in paragraphs:
        document.add_paragraph(p)
    document.save(buffer)
    return buffer.getvalue()


def test_docx_and_text_give_the_same_clauses():
    lines = ["AGREEMENT", f"1. Payment. {FILLER}", FILLER, f"2. General. {FILLER}"]
    a = parse_contract("a.docx", make_docx(lines))
    b = parse_contract("a.txt", "\r\n".join(lines).encode())
    assert a.canonical_text == b.canonical_text
    assert a.clauses == b.clauses
    assert [(c.kind, c.number, c.heading) for c in a.clauses] == [
        ("PREAMBLE", None, None), ("CLAUSE", "1", "Payment"), ("CLAUSE", "2", "General"),
    ]
    assert a.canonical_text[a.clauses[1].start : a.clauses[1].end].endswith(FILLER)


def test_every_character_belongs_to_a_clause():
    contract = parse_contract(SAMPLE.name, SAMPLE.read_bytes())
    rebuilt = "\n".join(contract.canonical_text[c.start : c.end] for c in contract.clauses)
    assert rebuilt == contract.canonical_text
    assert len(contract.clauses) == 11


def test_unnumbered_contract_is_split_by_paragraph():
    contract = parse_contract("a.txt", f"{FILLER}\n\n{FILLER}".encode())
    assert [c.kind for c in contract.clauses] == ["CLAUSE", "CLAUSE"]


@pytest.mark.parametrize(
    ("name", "data", "message"),
    [
        ("a.pdf", b"%PDF-1.7", "Upload a .docx or .txt"),
        ("a.docx", b"not a zip file", "not a readable Word"),
        ("a.txt", b"", "empty"),
        ("a.txt", b"Too short.", "too little text"),
        ("a.txt", b"x" * 2_000_001, "larger than 2 MB"),
        ("a.txt", b"word " * 30_000, "longer than"),
        ("a.txt", f"4. What your agent should catch\n{FILLER}\n{FILLER}".encode(), "answer key"),
    ],
)
def test_unusable_files_are_refused(name, data, message):
    with pytest.raises(IngestionError, match=message):
        parse_contract(name, data)


PACK = Path(__file__).parents[3] / "reference_docs" / "Zycus_TrackB_Sample_Redlining.docx"


@pytest.mark.skipif(not PACK.exists(), reason="reference documents are not in the repository")
def test_real_assignment_pack_is_refused():
    with pytest.raises(IngestionError, match="answer key"):
        parse_contract(PACK.name, PACK.read_bytes())
