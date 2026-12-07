"""One colour and width per contour reference across a document."""
from vellum.core.contours import unify_styles
from vellum.core.models import DiagramObject


def _contour(*levels) -> DiagramObject:
    return DiagramObject(kind="point_contour", points=[[0, 0]], levels=[
        {"reference": ref, "distance": d, "color": c} for ref, d, c in levels])


def test_first_style_wins_and_clash_is_reported():
    a = _contour(("1E-03 LSIR", 50.0, "#ff0000"), ("1E-04 LSIR", 80.0, "#00ff00"))
    b = _contour(("1e-03  lsir", 30.0, "#0000ff"))     # same reference, other colour
    clashes = unify_styles([a, b])
    assert clashes == ["1e-03  lsir"]
    assert b.levels[0]["color"] == "#ff0000"
    # Distances are each contour's own; only the style is shared.
    assert b.levels[0]["distance"] == 30.0


def test_new_contour_takes_existing_style():
    old = _contour(("1E-03", 50.0, "#ff0000"))
    new = _contour(("1E-03", 20.0, "#123456"), ("1E-05", 90.0, "#abcdef"))
    unify_styles([old, new])                 # new last: the document wins
    assert new.levels[0]["color"] == "#ff0000"
    assert new.levels[1]["color"] == "#abcdef"   # a reference of its own


def test_edited_contour_restyles_the_rest():
    old = _contour(("1E-03", 50.0, "#ff0000"))
    edited = _contour(("1E-03", 20.0, "#00ff00"))
    unify_styles([edited, old])              # edited first: its style wins
    assert old.levels[0]["color"] == "#00ff00"


def test_width_is_shared_too():
    a = _contour(("R", 1.0, "#000000")); a.levels[0]["width"] = 3.0
    b = _contour(("R", 2.0, "#000000"))
    assert unify_styles([a, b]) == ["R"]
    assert b.levels[0]["width"] == 3.0


def test_no_clash_returns_empty():
    assert unify_styles([_contour(("R", 1.0, "#000000")), _contour(("R", 2.0, "#000000"))]) == []
