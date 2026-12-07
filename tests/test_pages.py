"""Page labels, page moves and paper-size naming.

Label cases are worked by hand from the page-label rules of ISO 32000-1,
12.4.2: a range starting at page s with prefix P, decimal style and first
number f labels page i as P + str(f + i - s); a range with no style labels
every page it covers P alone.
"""
import fitz
import pytest

from vellum.core import page_labels
from vellum.core.pages import moved_order, paper_name


def _doc(n: int) -> fitz.Document:
    doc = fitz.open()
    for _ in range(n):
        doc.new_page()
    return doc


def test_resolve_continues_numbering():
    assert page_labels.resolve([None, None, None]) == ["1", "2", "3"]
    assert page_labels.resolve(["Cover", None, None]) == ["Cover", "2", "3"]
    assert page_labels.resolve([None, "A-1", None, None]) == ["1", "A-1", "A-2", "A-3"]


def test_carry_is_inverse_of_resolve():
    for carried in ([None] * 4, ["Cover", None, "A-1", None], ["i", "ii", "1", None]):
        assert page_labels.resolve(page_labels.carry(page_labels.resolve(carried))) \
            == page_labels.resolve(carried)


def test_rules_reproduce_labels():
    labels = ["Cover", "i", "ii", "A-1", "A-2", "A-3", "Index", "Index"]
    doc = _doc(len(labels))
    doc.set_page_labels(page_labels.to_rules(labels))
    assert [p.get_label() for p in doc] == labels
    # One range each for Cover, i, ii, the A- run and the two Index pages.
    assert len(page_labels.to_rules(labels)) == 5


def test_plain_numbering_writes_no_labels():
    doc = _doc(3)
    page_labels.write(doc, ["X", None, None])
    assert [p.get_label() for p in doc] == ["X", "2", "3"]
    page_labels.write(doc, [None, None, None])
    assert doc.get_page_labels() == []
    assert page_labels.read(doc) == [None, None, None]


def test_labels_travel_with_moved_pages():
    # Labels stored by position would stay put; carried labels move.
    doc = _doc(4)
    page_labels.write(doc, ["Cover", None, None, "Index"])
    carried = page_labels.read(doc)
    order = [1, 2, 0, 3]
    doc.select(order)
    page_labels.write(doc, [carried[i] for i in order])
    assert [p.get_label() for p in doc] == ["1", "2", "Cover", "Index"]


def test_moved_order():
    # Pages 0..4; move 1 and 3 to the end, to the start, and into gap 3.
    assert moved_order(5, [1, 3], 5) == [0, 2, 4, 1, 3]
    assert moved_order(5, [1, 3], 0) == [1, 3, 0, 2, 4]
    assert moved_order(5, [1, 3], 3) == [0, 2, 1, 3, 4]
    assert moved_order(5, [2], 2) == [0, 1, 2, 3, 4]
    with pytest.raises(ValueError):
        moved_order(5, [5], 0)


def test_paper_name():
    # A4 is 210 x 297 mm = 595.28 x 841.89 pt (1 in = 25.4 mm = 72 pt).
    assert paper_name(595.28, 841.89) == "A4 portrait"
    assert paper_name(841.89, 595.28) == "A4 landscape"
    # Letter, 8.5 x 11 in = 612 x 792 pt.
    assert paper_name(612, 792) == "Letter portrait"
    assert paper_name(500, 500) is None
