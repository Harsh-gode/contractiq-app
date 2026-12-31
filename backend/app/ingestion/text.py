"""Rebuilds paragraphs from text that was broken into printed lines."""

import re
from collections import Counter
from dataclasses import dataclass

# A line that starts a new numbered, lettered or bulleted item. "30 days" is not one.
MARKER = re.compile(
    r"^(?:"
    r"(?i:section|clause|article|schedule|exhibit|annex)\s+(?:\d+(?:\.\d+)*|[IVXLC]+|[A-Z])\b(?!\s+[a-z])"
    r"|\d{1,2}[.):]\s"
    r"|\d{1,2}(?:\.\d{1,2})+\.?\s+[A-Z(\"\u201c]"
    r"|\((?:[a-z]{1,4}|\d{1,2})\)\s"
    r"|[a-z]\)\s"
    r"|[\u2022\u25aa\u25cf\u2023]\s*"
    r")"
)
SENTENCE_END = re.compile(r"[.;:!?][\"\u201d')]*$")
PAGE_LABEL = re.compile(r"^(?:page\s+\d+(?:\s*(?:of|/)\s*\d+)?|[-\u2013]\s*\d+\s*[-\u2013]|\d+\s*(?:of|/)\s*\d+)$", re.I)
WORD = re.compile(r"[A-Za-z]+")


@dataclass(frozen=True)
class Line:
    text: str
    page: int | None = None


@dataclass(frozen=True)
class Paragraph:
    text: str
    pages: tuple[tuple[int, int], ...] = ()  # (page, offset within this paragraph)


def looks_wrapped(lines: list[str]) -> bool:
    """Whether a text file was saved with a fixed line width."""
    full = [line.strip() for line in lines if line.strip()]
    if len(full) < 8 or max(map(len, full)) > 120:
        return False
    # A break in the middle of a sentence: the next line carries on in lower case.
    carried = sum(
        not SENTENCE_END.search(a) and b[0].islower() for a, b in zip(full, full[1:], strict=False)
    )
    return carried >= len(full) * 0.25


def reflow(lines: list[Line]) -> list[Paragraph]:
    """Join wrapped lines. A blank line, a marker or a short finished line ends a paragraph."""
    lengths = sorted(len(line.text) for line in lines if line.text.strip())
    if not lengths:
        return []
    width = lengths[int(len(lengths) * 0.9)] if len(lengths) > 1 else lengths[0]
    known = Counter(w.lower() for line in lines for w in WORD.findall(line.text))

    groups: list[list[Line]] = []
    blank = True
    for line in lines:
        text = re.sub(r"[ \t\u00a0]+", " ", line.text).strip()
        if not text:
            # A page can end in the middle of a sentence, so a blank line alone is not enough.
            blank = True
            continue
        line = Line(text, line.page)
        if groups and not _starts_paragraph(groups[-1][-1], line, blank, width):
            groups[-1].append(line)
        else:
            groups.append([line])
        blank = False
    return [_join(group, known) for group in groups]


def _starts_paragraph(last: Line, line: Line, blank: bool, width: int) -> bool:
    if MARKER.match(line.text):
        return True
    unfinished = not SENTENCE_END.search(last.text)
    if unfinished and line.text[0].islower():
        return False
    if blank:
        # Across a page break, an unfinished full-width line carries on.
        return not (unfinished and last.page != line.page and len(last.text) >= width * 0.75)
    if unfinished:
        return _is_heading(last.text, width) and not line.text[0].isdigit()
    return len(last.text) < width * 0.85


def _is_heading(text: str, width: int) -> bool:
    words = [w for w in WORD.findall(text) if len(w) > 3]
    return (
        len(text) < width * 0.6
        and text[-1] not in ",-"
        and bool(words)
        and all(w[0].isupper() for w in words)
    )


def _join(group: list[Line], known: Counter) -> Paragraph:
    text, pages = "", []
    for line in group:
        if text.endswith("\u00ad"):
            text = text[:-1]
        elif re.search(r"[A-Za-z]-$", text) and line.text[0].islower():
            # "termi-" + "nation" loses its hyphen only if the document uses the whole word.
            left, right = WORD.findall(text)[-1], WORD.match(line.text).group()
            if known[(left + right).lower()]:
                text = text[:-1]
        elif text:
            text += " "
        if line.page is not None and (not pages or pages[-1][0] != line.page):
            pages.append((line.page, len(text)))
        text += line.text
    return Paragraph(text, tuple(pages))


def drop_furniture(pages: list[list[str]]) -> tuple[list[list[str]], list[str]]:
    """Remove running headers, footers and page numbers. Returns what was removed, for the reader."""
    edges = [_edges(lines) for lines in pages]
    used = [e for e in edges if e]
    seen = Counter(key for e in used for key in {_key(pages_line) for _, pages_line in e})
    needed = max(3, round(len(used) * 0.6))
    # A bare number is a page number only if it rises by one with each page.
    offsets = Counter(
        int(text) - index
        for index, e in enumerate(edges)
        for _, text in e
        if text.isdigit() and len(text) < 5
    )
    shift = next((o for o, count in offsets.most_common(1) if count >= 2), None)

    removed: dict[str, str] = {}
    result = []
    for index, lines in enumerate(pages):
        drop = set()
        for position, text in edges[index]:
            # A lone number can be a contract term, so repetition counts only for words.
            repeated = (
                seen[_key(text)] >= needed
                and WORD.search(text) is not None
                and not _is_sentence(text)
                and not MARKER.match(text)
            )
            numbered = text.isdigit() and shift is not None and int(text) - index == shift
            if repeated or numbered or PAGE_LABEL.match(text):
                drop.add(position)
                if not numbered and not PAGE_LABEL.match(text):
                    removed.setdefault(_key(text), text)
        result.append([line for i, line in enumerate(lines) if i not in drop])
    return result, list(removed.values())


def _is_sentence(text: str) -> bool:
    """Contract wording, which stays even if every page repeats it."""
    return bool(SENTENCE_END.search(text)) and (text[0].islower() or len(text.split()) > 8)


def _edges(lines: list[str]) -> list[tuple[int, str]]:
    """The first and last two printed lines of a page."""
    printed = [(i, line.strip()) for i, line in enumerate(lines) if line.strip()]
    return printed if len(printed) <= 4 else printed[:2] + printed[-2:]


def _key(text: str) -> str:
    return re.sub(r"\d+", "#", " ".join(text.lower().split()))
