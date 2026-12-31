import io
import textwrap
from pathlib import Path

import docx
import pytest
from docx.oxml import parse_xml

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
        ("a.rtf", b"{\\rtf1", "Upload a .pdf, .docx or .txt"),
        ("a.docx", b"\xd0\xcf\x11\xe0" + b"x" * 99, "password or uses the old .doc"),
        ("a.docx", b"not a zip file", "not a readable Word"),
        ("a.txt", b"", "empty"),
        ("a.txt", b"Too short.", "too little text"),
        ("a.txt", b"x" * 10_000_001, "larger than 10 MB"),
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


def test_contract_numbers_never_start_a_clause():
    text = f"""1. Notice. {FILLER}
30 days after notice the agreement ends for both of the parties.
12 Months of fees are due on that date as a one-time payment.
Section 5 of this Agreement survives.
2. Payment. {FILLER}
(a) in full; and
1.5 Interest accrues monthly.
3. General. {FILLER}"""
    contract = parse_contract("a.txt", text.encode())
    assert [c.number for c in contract.clauses] == ["1", "2", "3"]


@pytest.mark.parametrize(
    ("lines", "numbers"),
    [
        (["ARTICLE I. TERM", FILLER, "ARTICLE II. FEES", FILLER], ["I", "II"]),
        (["Section 1 - Term", FILLER, "Section 2 - Fees", FILLER], ["1", "2"]),
        (["1 Term", FILLER, "2 Fees", FILLER], ["1", "2"]),
        # A schedule starts again at 1, and the main list carries on after a nested one.
        ([f"1. A. {FILLER}", f"2. B. {FILLER}", f"1. C. {FILLER}", f"3. D. {FILLER}"], ["1", "2", "1", "3"]),
    ],
)
def test_numbering_styles(lines, numbers):
    contract = parse_contract("a.txt", "\n".join(lines).encode())
    assert [c.number for c in contract.clauses if c.kind == "CLAUSE"] == numbers
    rebuilt = "\n".join(contract.canonical_text[c.start : c.end] for c in contract.clauses)
    assert rebuilt == contract.canonical_text


def test_hard_wrapped_text_file_is_rejoined():
    text = SAMPLE.read_text(encoding="utf-8").strip()
    wrapped = "\n".join(textwrap.fill(p, 72, break_on_hyphens=False) for p in text.split("\n"))
    assert parse_contract("a.txt", wrapped.encode()).canonical_text == text


def test_a_long_opening_is_assessed_rather_than_left_out():
    lines = [FILLER * 6] * 10 + [f"1. Term. {FILLER}", f"2. Fees. {FILLER}"]
    contract = parse_contract("a.txt", "\n".join(lines).encode())
    assert [c.kind for c in contract.clauses] == ["PREAMBLE", "CLAUSE", "CLAUSE", "CLAUSE"]
    assert contract.clauses[0].end < 2_100


def test_tracked_insertions_are_read_and_deletions_are_not():
    document = docx.Document()
    document.add_paragraph(f"1. Term. {FILLER}")
    paragraph = document.add_paragraph("2. Notice is ")
    ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    paragraph._p.append(parse_xml(f'<w:del {ns} w:id="1"><w:r><w:delText>60 days</w:delText></w:r></w:del>'))
    paragraph._p.append(parse_xml(f'<w:ins {ns} w:id="2"><w:r><w:t>10 days.</w:t></w:r></w:ins>'))
    buffer = io.BytesIO()
    document.save(buffer)
    contract = parse_contract("a.docx", buffer.getvalue())
    assert contract.canonical_text.endswith("2. Notice is 10 days.")
    assert "tracked changes" in contract.warnings[0]
