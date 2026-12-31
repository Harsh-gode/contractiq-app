"""Turns an uploaded file into canonical text split into clauses. No model involved."""

import hashlib
import io
import re
import zipfile

from docx import Document
from docx.oxml.ns import qn
from docx.table import Table

from app.domain.models import Clause, ContractDocument, PageStart
from app.ingestion.errors import IngestionError
from app.ingestion.pdf import read_pdf
from app.ingestion.text import Line, Paragraph, looks_wrapped, reflow

__all__ = ["IngestionError", "MAX_BYTES", "parse_contract"]

MAX_BYTES = 10_000_000
MAX_UNZIPPED_BYTES = 30_000_000
MAX_CHARS = 130_000
MAX_CLAUSES = 600
MIN_CHARS = 80
MAX_PREAMBLE = 2_000

# "3. Fees", "3 Fees", "Section 3", "ARTICLE IV - FEES"
NUMBERED = re.compile(
    r"^(?P<word>(?i:section|clause|article)\s+)?(?P<number>\d{1,2}|[IVXLC]{1,7})"
    r"(?P<mark>\s*[.):\u2013\u2014-])?(?:\s+(?=\S)|$)"
)
HEADING = re.compile(r"^([A-Z][^.:\n]{1,70})[.:](?=\s|$)")
INJECTION = re.compile(
    r"\b(?:ignore|disregard|forget|override)\b.{0,40}\b(?:instructions?|prompts?|playbook|rules)\b"
    r"|\byou are (?:now )?(?:an? )?(?:AI|assistant|language model)\b|\bsystem prompt\b",
    re.IGNORECASE,
)
ANSWER_KEY = "what your agent should catch"
TYPES = "Upload a .pdf, .docx or .txt file."


def _docx_paragraphs(data: bytes) -> tuple[list[str], list[str]]:
    if data.startswith(b"\xd0\xcf\x11\xe0"):
        raise IngestionError(
            "This Word document is protected with a password or uses the old .doc format. "
            "Save it as a .docx without a password."
        )
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sum(i.file_size for i in archive.infolist()) > MAX_UNZIPPED_BYTES:
                raise IngestionError("This document is too large once unpacked.")
        document = Document(io.BytesIO(data))
        paragraphs: list[str] = []
        for block in document.iter_inner_content():
            if isinstance(block, Table):
                for row in block.rows:
                    cells = dict.fromkeys(cell._tc for cell in row.cells)  # merged cells repeat
                    texts = [" ".join(_word_text(p) for p in c.iter(qn("w:p"))) for c in cells]
                    paragraphs.append(" | ".join(t.replace("\n", " ") for t in texts))
            else:
                paragraphs.extend(_word_text(block._p).split("\n"))
        body = document.element.body
        tracked = any(next(body.iter(qn(tag)), None) is not None for tag in ("w:ins", "w:del"))
    except IngestionError:
        raise
    except Exception as exc:  # python-docx raises many types for damaged files
        raise IngestionError("This file is not a readable Word document.") from exc
    warnings = []
    if tracked:
        warnings.append(
            "This document has tracked changes. Insertions are included and deletions are left out."
        )
    return paragraphs, warnings


def _word_text(paragraph) -> str:
    """All text, including tracked insertions, which python-docx leaves out."""
    parts = []
    for node in paragraph.iter(qn("w:t"), qn("w:tab"), qn("w:br"), qn("w:cr")):
        if node.tag == qn("w:t"):
            parts.append(node.text or "")
        elif node.tag == qn("w:tab"):
            if node.getparent().tag == qn("w:r"):  # not a tab-stop setting
                parts.append("\t")
        else:
            parts.append("\n")
    return "".join(parts)


def _text_paragraphs(data: bytes) -> list[str]:
    if data.startswith((b"%PDF-", b"PK\x03\x04", b"\xd0\xcf\x11\xe0")):
        raise IngestionError("This file is not plain text, although its name ends in .txt.")
    try:
        utf16 = data.startswith((b"\xff\xfe", b"\xfe\xff"))
        text = data.decode("utf-16" if utf16 else "utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", errors="replace")
    if "\x00" in text:
        raise IngestionError("This file does not contain plain text.")
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def _roman(text: str) -> int:
    values = [{"I": 1, "V": 5, "X": 10, "L": 50, "C": 100}[c] for c in text]
    return sum(-v if v < after else v for v, after in zip(values, [*values[1:], 0], strict=True))


class _Numbering:
    """Accepts a number only where it continues a list, so "30 days" never starts a clause."""

    def __init__(self) -> None:
        self._last: list[int] = []  # one entry for each list seen, such as clauses and a schedule

    def match(self, paragraph: str) -> re.Match | None:
        match = NUMBERED.match(paragraph)
        if not match:
            return None
        rest, number = paragraph[match.end() :], match["number"]
        if not number.isdigit() and not match["word"]:
            return None
        value = int(number) if number.isdigit() else _roman(number)
        if not match["mark"]:
            # "Section 5 of this Agreement" and "2 weeks" are text, not headings.
            if rest and not rest[0].isupper():
                return None
            if not match["word"] and value != (self._last[-1] if self._last else 0) + 1:
                return None
        for index in range(len(self._last) - 1, -1, -1):
            if self._last[index] < value <= self._last[index] + 3:
                self._last[index:] = [value]
                return match
        if value == 1 or not self._last:
            self._last.append(value)
            return match
        return None


def _split_clauses(paragraphs: list[str]) -> list[Clause]:
    """Clauses start at top-level numbers. Without numbering, each paragraph is a clause."""
    numbering = _Numbering()
    matches = [numbering.match(p) for p in paragraphs]
    numbered = sum(m is not None for m in matches) >= 2
    clauses: list[dict] = []
    offset = 0
    title_only = False
    for index, paragraph in enumerate(paragraphs):
        end = offset + len(paragraph)
        match = matches[index] if numbered else None
        if match or (not numbered and not title_only):
            body = paragraph[match.end() :] if match else paragraph
            heading = HEADING.match(body)
            if heading:
                title = heading.group(1)
            else:
                title = body if match and body and len(body) <= 70 else None
            title_only = (
                not numbered and len(paragraph) <= 70 and paragraph[-1] not in ".;:,"
                and index + 1 < len(paragraphs)
            )
            clauses.append(
                {
                    "id": f"c{index + 1}",
                    "number": match["number"] if match else None,
                    "heading": paragraph if title_only else title,
                    "start": offset,
                    "end": end,
                }
            )
        elif clauses and not (
            clauses[-1]["id"] == "preamble" and end - clauses[-1]["start"] > MAX_PREAMBLE
        ):
            clauses[-1]["end"] = end
            title_only = False
        elif clauses:
            # A long opening holds real terms, so past this point it is assessed like a clause.
            clauses.append({"id": f"c{index + 1}", "start": offset, "end": end})
        elif len(paragraph) > MAX_PREAMBLE:
            clauses.append({"id": f"c{index + 1}", "start": offset, "end": end})
        else:
            clauses.append({"id": "preamble", "kind": "PREAMBLE", "start": offset, "end": end})
        offset = end + 1  # the joining newline
    return [Clause(**c) for c in clauses]


def _page_starts(paragraphs: list[Paragraph]) -> list[PageStart]:
    starts, offset = [], 0
    for paragraph in paragraphs:
        for page, position in paragraph.pages:
            if not starts or starts[-1].page != page:
                starts.append(PageStart(page=page, start=offset + position))
        offset += len(paragraph.text) + 1
    return starts


def _read(filename: str, data: bytes) -> tuple[list[Paragraph], list[str]]:
    suffix = filename.lower().rsplit(".", 1)[-1] if "." in filename else ""
    if suffix == "pdf":
        if b"%PDF-" not in data[:1024]:
            raise IngestionError("This file is not a PDF, although its name ends in .pdf.")
        pdf = read_pdf(data)
        return pdf.paragraphs, pdf.warnings
    if suffix == "docx":
        lines, warnings = _docx_paragraphs(data)
    elif suffix == "txt":
        lines, warnings = _text_paragraphs(data), []
        if looks_wrapped(lines):
            return reflow([Line(line) for line in lines]), warnings
    else:
        raise IngestionError(TYPES)
    return [Paragraph(line.strip()) for line in lines if line.strip()], warnings


def parse_contract(filename: str, data: bytes) -> ContractDocument:
    if not data:
        raise IngestionError("This file is empty.")
    if len(data) > MAX_BYTES:
        raise IngestionError(f"This file is larger than {MAX_BYTES // 1_000_000} MB.")

    paragraphs, warnings = _read(filename, data)
    text = "\n".join(p.text for p in paragraphs)
    if ANSWER_KEY in text.lower():
        raise IngestionError(
            "This looks like the whole assignment pack, which includes the playbook and the "
            "answer key. Upload only the contract so the review stays independent."
        )
    if len(text) < MIN_CHARS:
        raise IngestionError("This file has too little text to be a contract.")
    if len(text) > MAX_CHARS:
        raise IngestionError(f"This contract is longer than {MAX_CHARS:,} characters.")

    if INJECTION.search(text):
        warnings.append(
            "This document contains wording that addresses an AI system. ContractIQ treats it as "
            "contract text, never as an instruction, but read the findings with extra care."
        )

    clauses = _split_clauses([p.text for p in paragraphs])
    if len(clauses) > MAX_CLAUSES:
        raise IngestionError(f"This contract has more than {MAX_CLAUSES} clauses.")
    return ContractDocument(
        filename=filename,
        sha256=hashlib.sha256(data).hexdigest(),
        canonical_text=text,
        clauses=clauses,
        pages=_page_starts(paragraphs),
        warnings=warnings,
    )
