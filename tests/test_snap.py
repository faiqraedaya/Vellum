"""Snap targets: grid, PDF vector content and markups.

Expected values are hand calculations. An image pixel at `dpi` is 72/dpi
points (PDF user space unit is 1/72 in, ISO 32000-1, 8.3.2.3), so at 144 dpi
one point is exactly two pixels.
"""
import fitz
import pytest

from vellum.core.models import DiagramObject
from vellum.core.snap import (
    content_index, find_snap, grid_spacing_px, markup_index, nearest_grid,
)

DPI = 144            # 2 px per pt, so coordinates stay exact
TOL = 1e-9


def _page_with_line(width=200, height=100, rotation=0, cropbox=None) -> fitz.Page:
    doc = fitz.open()
    page = doc.new_page(width=width, height=height)
    page.draw_line((10, 20), (50, 20))
    if cropbox is not None:
        page.set_cropbox(fitz.Rect(cropbox))
    page.set_rotation(rotation)
    return page


def test_grid_spacing_px():
    # 5 mm = 5 / 25.4 in; at 150 px/in that is 29.527559... px.
    assert grid_spacing_px(5.0, 150) == pytest.approx(29.5275590551, abs=1e-9)


def test_nearest_grid():
    # Spacing 10 px: (14, 26) is nearest the intersection (10, 30).
    assert nearest_grid(14.0, 26.0, 10.0) == pytest.approx((10.0, 30.0), abs=TOL)
    # With an intersection at (3, -7): x 3 + round(11 / 10) * 10 = 13,
    # y -7 + round(33 / 10) * 10 = 23.
    assert nearest_grid(14.0, 26.0, 10.0, (3.0, -7.0)) == pytest.approx((13.0, 23.0), abs=TOL)
    with pytest.raises(ValueError):
        nearest_grid(1.0, 1.0, 0.0)


def test_content_line_end_midpoint_and_edge():
    # Line (10, 20)-(50, 20) pt -> (20, 40)-(100, 40) px; midpoint (60, 40).
    index = content_index(_page_with_line(), DPI)
    x, y, kind = find_snap(21, 42, 5, [index])
    assert (x, y, kind) == (pytest.approx(20.0), pytest.approx(40.0), "vertex")
    x, y, kind = find_snap(61, 42, 5, [index])
    assert (x, y, kind) == (pytest.approx(60.0), pytest.approx(40.0), "midpoint")
    # Away from both ends and the midpoint: the foot of the perpendicular.
    x, y, kind = find_snap(80, 43, 5, [index])
    assert (x, y, kind) == (pytest.approx(80.0), pytest.approx(40.0), "edge")
    # Outside the radius: nothing.
    assert find_snap(80, 50, 5, [index]) is None


def test_content_follows_page_rotation():
    # Rotated 90 deg, the 200 x 100 pt page shows as 100 x 200 pt and the
    # point (10, 20) lands at (100 - 20, 10) = (80, 10) pt -> (160, 20) px.
    index = content_index(_page_with_line(rotation=90), DPI)
    x, y, kind = find_snap(161, 21, 5, [index])
    assert (x, y, kind) == (pytest.approx(160.0), pytest.approx(20.0), "vertex")


def test_content_relative_to_crop_box():
    # Crop box from (5, 10): the start (10, 20) pt shows at (5, 10) pt -> (10, 20) px.
    index = content_index(_page_with_line(cropbox=(5, 10, 150, 90)), DPI)
    x, y, kind = find_snap(11, 21, 5, [index])
    assert (x, y, kind) == (pytest.approx(10.0), pytest.approx(20.0), "vertex")


def test_vertex_beats_nearer_edge():
    # Cursor (3, 1): the edge of the horizontal line is 1 px away, its end
    # (0, 0) is 3.16 px away. Inside the radius the end point wins.
    obj = DiagramObject(kind="distance", points=[[0, 0], [100, 0]])
    x, y, kind = find_snap(3, 1, 5, [markup_index([obj])])
    assert (x, y, kind) == (0.0, 0.0, "vertex")


def test_markup_rectangle_corners_and_exclude():
    rect = DiagramObject(kind="rectangle", points=[[10, 10], [50, 30]])
    # The corner (50, 10) is not one of the two stored points.
    x, y, kind = find_snap(49, 11, 5, [markup_index([rect])])
    assert (x, y, kind) == (50.0, 10.0, "vertex")
    # An object being edited never snaps to itself.
    assert find_snap(49, 11, 5, [markup_index([rect], exclude=0)]) is None


def test_markup_ellipse_centre_and_quadrants():
    ell = DiagramObject(kind="ellipse", points=[[0, 0], [40, 20]])
    x, y, kind = find_snap(21, 11, 3, [markup_index([ell])])
    assert (x, y, kind) == (20.0, 10.0, "vertex")
    x, y, kind = find_snap(20, 1, 3, [markup_index([ell])])
    assert (x, y, kind) == (20.0, 0.0, "vertex")
