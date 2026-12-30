"""Turns an uploaded file into canonical text split into clauses. No model involved."""

import hashlib
import io
import re
import zipfile

from docx import Document
from docx.table import Table

from app.domain.models import Clause, ContractDocument

MAX_BYTES = 2_000_000
MAX_UNZIPPED_BYTES = 30_000_000
MAX_CHARS = 120_000
MAX_CLAUSES = 60
MIN_CHARS = 80

NUMBERED = re.compile(r"^(?:(?:section|clause|article)\s+)?(\d{1,2})[.):]?\s+(?=\S)", re.IGNORECASE)
HEADING = re.compile(r"^([A-Z][^.:\n]{1,70})[.:](?=\s|$)")
ANSWER_KEY = "what your agent should catch"


class IngestionError(ValueError):
    """The message is shown to the user."""


def _docx_paragraphs(data: bytes) -> list[str]:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sum(i.file_size for i in archive.infolist()) > MAX_UNZIPPED_BYTES:
                raise IngestionError("This document is too large once unpacked.")
        document = Document(io.BytesIO(data))
    except IngestionError:
        raise
    except Exception as exc:  # python-docx raises many types for damaged files
        raise IngestionError("This file is not a readable Word document.") from exc

    paragraphs: list[str] = []
    for block in document.iter_inner_content():
        if isinstance(block, Table):
            for row in block.rows:
                paragraphs.append(" | ".join(cell.text.replace("\n", " ") for cell in row.cells))
        else:
            paragraphs.extend(block.text.split("\n"))
    return paragraphs


def _text_paragraphs(data: bytes) -> list[str]:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", errors="replace")
    if "\x00" in text:
        raise IngestionError("This file does not contain plain text.")
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def _split_clauses(paragraphs: list[str]) -> list[Clause]:
    """Clauses start at top-level numbers. Without numbering, each paragraph is a clause."""
    numbered = sum(bool(NUMBERED.match(p)) for p in paragraphs) >= 2
    clauses: list[dict] = []
    offset = 0
    for index, paragraph in enumerate(paragraphs):
        end = offset + len(paragraph)
        match = NUMBERED.match(paragraph) if numbered else None
        if match or not numbered:
            body = paragraph[match.end() :] if match else paragraph
            heading = HEADING.match(body)
            if heading:
                title = heading.group(1)
            else:
                title = body if match and len(body) <= 70 else None
            clauses.append(
                {
                    "id": f"c{index + 1}",
                    "number": match.group(1) if match else None,
                    "heading": title,
                    "start": offset,
                    "end": end,
                }
            )
        elif clauses:
            clauses[-1]["end"] = end
        else:
            clauses.append({"id": "preamble", "kind": "PREAMBLE", "start": offset, "end": end})
        offset = end + 1  # the joining newline
    return [Clause(**c) for c in clauses]


def parse_contract(filename: str, data: bytes) -> ContractDocument:
    if not data:
        raise IngestionError("This file is empty.")
    if len(data) > MAX_BYTES:
        raise IngestionError("This file is larger than 2 MB.")

    suffix = filename.lower().rsplit(".", 1)[-1] if "." in filename else ""
    if suffix == "docx":
        paragraphs = _docx_paragraphs(data)
    elif suffix == "txt":
        paragraphs = _text_paragraphs(data)
    else:
        raise IngestionError("Upload a .docx or .txt file.")

    paragraphs = [p.strip() for p in paragraphs if p.strip()]
    text = "\n".join(paragraphs)
    if ANSWER_KEY in text.lower():
        raise IngestionError(
            "This looks like the whole assignment pack, which includes the playbook and the "
            "answer key. Upload only the contract so the review stays independent."
        )
    if len(text) < MIN_CHARS:
        raise IngestionError("This file has too little text to be a contract.")
    if len(text) > MAX_CHARS:
        raise IngestionError(f"This contract is longer than {MAX_CHARS:,} characters.")

    clauses = _split_clauses(paragraphs)
    if len(clauses) > MAX_CLAUSES:
        raise IngestionError(f"This contract has more than {MAX_CLAUSES} clauses.")
    return ContractDocument(
        filename=filename,
        sha256=hashlib.sha256(data).hexdigest(),
        canonical_text=text,
        clauses=clauses,
    )
