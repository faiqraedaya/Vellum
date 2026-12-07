"""Find text in a PDF's pages, for the Search panel.

Matching runs on each text line as MuPDF extracts it, words joined by single
spaces, so a phrase is found however widely its words are set. A phrase that
breaks across two lines is not found. Each hit is located by the words it
touches: a match inside a word marks the whole word.

Rectangles are in image pixels of the page as displayed (rotated, cropped)
at `dpi`, the space the viewer's objects use. No Qt here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, List, Optional, Tuple

import fitz

# PDF user space unit is 1/72 inch (ISO 32000-1, 8.3.2.3).
PT_PER_INCH = 72.0


@dataclass
class TextHit:
    """One match. `context` is the line it was found on, and the match is
    context[start:end]."""
    page: int
    rect: Tuple[float, float, float, float]   # x0, y0, x1, y1 image px
    context: str
    start: int
    end: int


def compile_query(query: str, *, match_case: bool = False, whole_words: bool = False,
                  regex: bool = False) -> re.Pattern:
    """The pattern `find_text` searches with. Plain text matches literally,
    with any run of spaces in it matching any run of spaces on the page.
    Raises ValueError for an empty query or an invalid regular expression."""
    if not query.strip():
        raise ValueError("Type something to search for.")
    if regex:
        body = query
    else:
        body = r"\s+".join(re.escape(part) for part in query.split())
    if whole_words:
        # Not \b: that would fail a query starting or ending in punctuation.
        body = rf"(?<!\w)(?:{body})(?!\w)"
    try:
        return re.compile(body, 0 if match_case else re.IGNORECASE)
    except re.error as e:
        # e.msg, not e: its position counts the whole-word wrapper too.
        raise ValueError(f"Not a valid regular expression: {e.msg}.") from e


def _lines(page: fitz.Page) -> List[Tuple[str, List[Tuple[int, int, fitz.Rect]]]]:
    """Each text line as (text, [(start, end, word rect)]), in reading order."""
    grouped: dict = {}
    for x0, y0, x1, y1, word, block, line, _wno in page.get_text("words"):
        grouped.setdefault((block, line), []).append((word, fitz.Rect(x0, y0, x1, y1)))
    out = []
    for words in grouped.values():
        text, spans = "", []
        for word, rect in words:
            if text:
                text += " "
            spans.append((len(text), len(text) + len(word), rect))
            text += word
        out.append((text, spans))
    return out


def find_text(doc: fitz.Document, pattern: re.Pattern, dpi: float,
              pages: Optional[Iterable[int]] = None) -> List[TextHit]:
    """Every match of `pattern` (from `compile_query`) in `doc`, page by
    page, on `pages` (page indexes; all pages if None)."""
    hits: List[TextHit] = []
    for pno in (range(len(doc)) if pages is None else pages):
        page = doc[pno]
        # MuPDF gives text unrotated and relative to the crop box; turning
        # it by the page rotation lands it on the page as displayed.
        m = page.rotation_matrix * fitz.Matrix(dpi / PT_PER_INCH, dpi / PT_PER_INCH)
        for text, spans in _lines(page):
            for match in pattern.finditer(text):
                a, b = match.span()
                if a == b:
                    continue
                touched = [w for start, end, w in spans if start < b and end > a]
                rect = fitz.Rect(min(w.x0 for w in touched), min(w.y0 for w in touched),
                                 max(w.x1 for w in touched), max(w.y1 for w in touched))
                r = rect * m
                hits.append(TextHit(pno, (r.x0, r.y0, r.x1, r.y1), text, a, b))
    return hits
