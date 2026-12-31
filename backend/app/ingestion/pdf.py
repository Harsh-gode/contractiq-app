"""Reads the selectable text of a PDF, page by page. It never skips a page it cannot read."""

import io
import logging
import re
import time
from dataclasses import dataclass, field

from pypdf import PdfReader
from pypdf.errors import DependencyError

from app.ingestion.errors import IngestionError
from app.ingestion.text import Line, Paragraph, drop_furniture, reflow

MAX_PAGES = 200
MAX_SECONDS = 90
LITTLE_TEXT = 100  # characters; a scan often carries only a stamp or an envelope ID
SCAN_PIXELS = 500_000  # logos and signatures are smaller than this
DAMAGED = "This PDF is damaged and cannot be read. Export it again and upload the new copy."
LIGATURES = {0xFB00: "ff", 0xFB01: "fi", 0xFB02: "fl", 0xFB03: "ffi", 0xFB04: "ffl"}
LAYOUT = (
    "PDFs do not store reading order. If this contract has columns or tables, check that the "
    "text below reads correctly."
)
logging.getLogger("pypdf").setLevel(logging.ERROR)  # it warns about every small file defect


@dataclass
class PdfText:
    paragraphs: list[Paragraph]
    warnings: list[str] = field(default_factory=list)


def read_pdf(data: bytes) -> PdfText:
    if b"%%EOF" not in data[-4096:]:
        raise IngestionError(
            "This PDF is incomplete: the end of the file is missing. Download or export it again."
        )
    try:
        reader = _open(data)
        count = len(reader.pages)
        if count == 0:
            raise IngestionError("This PDF has no pages.")
        if count > MAX_PAGES:
            raise IngestionError(f"This PDF has more than {MAX_PAGES} pages.")
        return _read_pages(reader)
    except IngestionError:
        raise
    except Exception as exc:  # pypdf raises many types for damaged files
        raise IngestionError(DAMAGED) from exc


def _open(data: bytes) -> PdfReader:
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        try:
            # Many PDFs are encrypted only to restrict editing and open without a password.
            opened = reader.decrypt("")
        except (DependencyError, NotImplementedError):
            opened = 0
        if not opened:
            raise IngestionError(
                "This PDF is protected with a password. Upload a copy without the password."
            )
    return reader


def _read_pages(reader: PdfReader) -> PdfText:
    deadline = time.monotonic() + MAX_SECONDS
    pages: list[list[str]] = []
    unreadable, garbled, blank, pictures = [], [], [], []
    for number, page in enumerate(reader.pages, 1):
        if time.monotonic() > deadline:
            raise IngestionError("This PDF takes too long to read. Upload it as a Word document.")
        text = (page.extract_text() or "").translate(LIGATURES)
        letters = sum(c.isalnum() for c in text)
        largest = _largest_image(page.get("/Resources"))
        if letters < LITTLE_TEXT and largest >= SCAN_PIXELS:
            unreadable.append(number)
        elif letters == 0:
            # Text drawn as shapes or as an inline image leaves drawing commands but no letters.
            (unreadable if largest or _draws(page) else blank).append(number)
        elif _is_garbled(text):
            garbled.append(number)
        elif largest >= SCAN_PIXELS:
            pictures.append(number)
        pages.append(text.split("\n"))

    if len(unreadable) + len(blank) == len(pages):
        raise IngestionError(
            "This PDF has no selectable text. It looks like a scan, which ContractIQ cannot read. "
            "Upload the original document or a copy with a text layer."
        )
    if unreadable:
        raise IngestionError(
            f"{_pages(unreadable)} no readable text and may be scanned. Reviewing the rest would "
            "leave a gap, so upload a copy in which every page has selectable text."
        )
    if garbled:
        raise IngestionError(
            f"{_pages(garbled)} text that cannot be decoded. Export the PDF again, or upload the "
            "Word document."
        )

    warnings = [LAYOUT]
    if blank:
        warnings.append(f"{_pages(blank)} nothing on {'it' if len(blank) == 1 else 'them'}.")
    if pictures:
        warnings.append(f"{_pages(pictures)} a large image. Any words inside it were not read.")
    kept, removed = drop_furniture(pages)
    if removed:
        quoted = "; ".join(f'"{r[:80]}"' for r in removed)
        warnings.append(f"Repeated page headers or footers were left out: {quoted}.")
    lines = [Line(text, n) for n, page in enumerate(kept, 1) for text in [*page, ""]]
    return PdfText(reflow(lines), warnings)


def _pages(numbers: list[int]) -> str:
    listed = ", ".join(map(str, numbers[:10])) + (" and others" if len(numbers) > 10 else "")
    return f"Page {listed} has" if len(numbers) == 1 else f"Pages {listed} have"


def _is_garbled(text: str) -> bool:
    """Fonts without a character map give symbols instead of letters."""
    visible = [c for c in text if not c.isspace()]
    bad = sum(c == "\ufffd" or "\ue000" <= c <= "\uf8ff" or ord(c) < 32 for c in visible)
    return bad > len(visible) * 0.1


def _largest_image(resources, depth: int = 0) -> int:
    """Pixels in the biggest image the page uses, including images inside nested forms."""
    if resources is None or depth > 4:
        return 0
    objects = resources.get_object().get("/XObject")
    largest = 0
    for ref in (objects.get_object() if objects else {}).values():
        item = ref.get_object()
        if item.get("/Subtype") == "/Image":
            largest = max(largest, int(item.get("/Width", 0)) * int(item.get("/Height", 0)))
        elif item.get("/Subtype") == "/Form":
            largest = max(largest, _largest_image(item.get("/Resources"), depth + 1))
    return largest


def _draws(page) -> bool:
    contents = page.get_contents()
    if contents is None:
        return False
    data = contents.get_data()
    curves = len(re.findall(rb"\s(?:c|v|y|l)\s", data))
    return curves > 40 or re.search(rb"\bBI\s.*?\bID\s", data, re.S) is not None
