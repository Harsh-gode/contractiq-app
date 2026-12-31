import pytest

from app.ingestion.parser import IngestionError, parse_contract
from tests.pdfs import IMAGE, LOGO, encrypt, make_pdf

ONE = [
    "MASTER SERVICES AGREEMENT",
    "1. Termination. Either party may terminate this Agreement for convenience by giving",
    "30 days written notice to the other party, and shall then pay the fees that relate to",
    "12 months of service.",
    "2. Payment. Customer shall pay each invoice within 45 days of receipt. The parties agree",
]
TWO = [
    "that late amounts bear interest at the rate set out in the order form.",
    "3. General. This Agreement is the entire agreement between the parties and replaces all",
    "earlier agreements.",
]


def parse(pages, name="a.pdf"):
    return parse_contract(name, make_pdf(pages))


def clause(contract, number):
    found = next(c for c in contract.clauses if c.number == number)
    return contract.canonical_text[found.start : found.end]


def test_pages_stay_in_order_and_wrapped_lines_are_joined():
    contract = parse([ONE, TWO])
    assert [(c.number, c.heading) for c in contract.clauses] == [
        (None, None), ("1", "Termination"), ("2", "Payment"), ("3", "General"),
    ]
    assert "giving 30 days written notice" in clause(contract, "1")
    assert clause(contract, "1").endswith("relate to 12 months of service.")
    assert "The parties agree that late amounts" in clause(contract, "2")  # across the page break


def test_page_references():
    contract = parse([ONE, TWO])
    text = contract.canonical_text
    assert [contract.page_at(text.index(t)) for t in ("30 days", "that late", "3. General")] == [1, 2, 2]
    assert contract.pages[1].start == text.index("that late")


def test_headers_footers_and_page_numbers_are_removed_and_reported():
    body = [f"{n}. Term. Supplier shall provide service number {n} for the whole of the period."
            for n in range(1, 5)]
    contract = parse([["Acme Confidential Draft 7", line, f"Page {i} of 4"] for i, line in enumerate(body, 1)])
    assert contract.canonical_text == "\n".join(body)
    assert any("Acme Confidential Draft 7" in w for w in contract.warnings)


def test_bare_page_numbers_are_removed_but_a_number_in_a_sentence_is_not():
    pages = [[f"{n}. Term. The supplier must give the customer notice of a change of at least", "30",
              "days before it takes effect in any part of the service.", str(n + 4)] for n in (1, 2, 3)]
    contract = parse(pages)
    for n in "123":
        assert clause(contract, n).endswith("at least 30 days before it takes effect in any part of the service.")


def test_repeated_terms_in_the_middle_of_a_page_are_kept():
    term = "Supplier shall keep records of the service."
    contract = parse([[f"{n}. Part {n}.", "Opening words of the clause.", term, "Closing words.", "End."]
                      for n in range(1, 5)])
    assert contract.canonical_text.count(term) == 4


def test_scanned_pdf_is_refused():
    with pytest.raises(IngestionError, match="no selectable text.*scan"):
        parse([[IMAGE], [IMAGE]])


@pytest.mark.parametrize("page", [[IMAGE], ["Envelope ID: 4F2A-11", IMAGE]])
def test_a_scanned_page_among_text_pages_is_named_not_skipped(page):
    with pytest.raises(IngestionError, match="Page 2 has no readable text"):
        parse([ONE, page, TWO])


def test_text_drawn_as_shapes_is_not_mistaken_for_a_blank_page():
    data = make_pdf([ONE, ["DRAW"], TWO])
    shapes = b"0 0 m " + b"5 5 l " * 60
    old = b"BT /F1 10 Tf 50 760 Td (DRAW) Tj ET"
    data = data.replace(f"/Length {len(old)} >>\nstream\n".encode() + old,
                        f"/Length {len(shapes)} >>\nstream\n".encode() + shapes)
    with pytest.raises(IngestionError, match="Page 2 has no readable text"):
        parse_contract("a.pdf", data)


def test_blank_page_is_accepted_and_mentioned():
    contract = parse([ONE, [], TWO])
    assert "Page 2 has nothing on it." in contract.warnings
    assert [p.page for p in contract.pages] == [1, 3]


def test_logo_is_fine_and_a_large_picture_beside_text_is_mentioned():
    assert not any("image" in w for w in parse([[LOGO, *ONE], TWO]).warnings)
    assert any("Page 1 has a large image" in w for w in parse([[IMAGE, *ONE], TWO]).warnings)


def test_password_is_reported_and_editing_restrictions_are_not_a_problem():
    data = make_pdf([ONE, TWO])
    with pytest.raises(IngestionError, match="protected with a password"):
        parse_contract("a.pdf", encrypt(data, "secret"))
    assert parse_contract("a.pdf", encrypt(data, "")).canonical_text == parse([ONE, TWO]).canonical_text


def test_truncated_and_damaged_files_are_refused():
    data = make_pdf([ONE, TWO])
    with pytest.raises(IngestionError, match="incomplete"):
        parse_contract("a.pdf", data[: len(data) * 2 // 3])
    with pytest.raises(IngestionError, match="damaged|no pages"):
        parse_contract("a.pdf", b"%PDF-1.7\n" + b"garbage " * 50 + b"\n%%EOF")


def test_content_must_match_the_extension():
    with pytest.raises(IngestionError, match="not a PDF"):
        parse_contract("a.pdf", b"1. Payment. Customer shall pay." * 10)
    with pytest.raises(IngestionError, match="not plain text"):
        parse_contract("a.txt", make_pdf([ONE]))
    with pytest.raises(IngestionError, match="not a readable Word"):
        parse_contract("a.docx", make_pdf([ONE]))


def test_too_many_pages():
    with pytest.raises(IngestionError, match="more than 200 pages"):
        parse([["x"]] * 201)
