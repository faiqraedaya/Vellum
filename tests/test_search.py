"""Text search in PDF pages.

Documents are built in the test. Locations are hand calculations: a point
(x, y) pt on the unrotated page shows, on a page rotated 90 deg clockwise of
height H pt, at (H - y, x) pt (ISO 32000-1, 7.7.3.3, /Rotate), and a point is
dpi / 72 image px per pt (8.3.2.3).
"""
import fitz
import pytest

from vellum.core.search import compile_query, find_text

DPI = 150
PX_PER_PT = DPI / 72


def _doc(lines, rotation=0, cropbox=None) -> fitz.Document:
    """A 200 x 100 pt page with each (x, y, text) written at size 10."""
    doc = fitz.open()
    page = doc.new_page(width=200, height=100)
    for x, y, text in lines:
        page.insert_text((x, y), text, fontsize=10)
    if cropbox:
        page.set_cropbox(fitz.Rect(cropbox))
    page.set_rotation(rotation)
    return doc


def _count(doc, query, **opts) -> int:
    return len(find_text(doc, compile_query(query, **opts), DPI))


def test_match_case():
    doc = _doc([(10, 20, "Fire pump"), (10, 40, "FIRE water")])
    assert _count(doc, "fire") == 2
    assert _count(doc, "fire", match_case=True) == 0
    assert _count(doc, "FIRE", match_case=True) == 1


def test_whole_words():
    doc = _doc([(10, 20, "pumps pump pumphouse")])
    assert _count(doc, "pump") == 3
    assert _count(doc, "pump", whole_words=True) == 1
    # Punctuation at the edge of the query still works whole-word.
    doc = _doc([(10, 20, "Tag P-101, P-1010")])
    assert _count(doc, "P-101", whole_words=True) == 1


def test_phrase_and_context():
    doc = _doc([(10, 20, "Fire water pump")])
    hits = find_text(doc, compile_query("water   pump"), DPI)
    assert len(hits) == 1
    h = hits[0]
    assert h.context[h.start:h.end] == "water pump"


def test_regex():
    doc = _doc([(10, 20, "P-101 P-102 V-201")])
    assert _count(doc, r"P-\d+", regex=True) == 2
    with pytest.raises(ValueError):
        compile_query("P-(", regex=True)
    with pytest.raises(ValueError):
        compile_query("   ")


def _contains(rect, x_pt, y_pt) -> bool:
    x, y = x_pt * PX_PER_PT, y_pt * PX_PER_PT
    return rect[0] <= x <= rect[2] and rect[1] <= y <= rect[3]


def test_location_plain():
    # Text at baseline (10, 20) pt: (12, 17) pt is inside its first glyph.
    hit, = find_text(_doc([(10, 20, "Valve")]), compile_query("valve"), DPI)
    assert _contains(hit.rect, 12, 17)


def test_location_rotated():
    # Rotated 90 deg, the 100 pt high page shows (12, 17) pt at
    # (100 - 17, 12) = (83, 12) pt.
    hit, = find_text(_doc([(10, 20, "Valve")], rotation=90), compile_query("valve"), DPI)
    assert _contains(hit.rect, 83, 12)
    assert not _contains(hit.rect, 12, 17)


def test_location_cropped():
    # Crop box from (5, 10): (12, 17) pt shows at (7, 7) pt.
    hit, = find_text(_doc([(10, 20, "Valve")], cropbox=(5, 10, 150, 90)),
                     compile_query("valve"), DPI)
    assert _contains(hit.rect, 7, 7)
