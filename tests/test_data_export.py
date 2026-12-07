"""Export rows carry the page's calibration and full-precision measures."""
import pytest

from vellum.core.calibration import img_to_world
from vellum.core.data_export import FIELDNAMES, rows
from vellum.core.models import DiagramObject, ScaleInfo


def _rows(objects, check=None):
    scale = ScaleInfo(40.0, 20.0, "m")
    return rows(objects, document="plot.pdf", page="3", scale=scale,
                origin_image=(100.0, 100.0), origin_world=(500.0, 800.0),
                rotation_deg=90.0, check=check,
                to_world=lambda x, y: img_to_world((x, y), (100, 100), (500, 800), 0.5, 90.0))


def test_polygon_row():
    # 3 x 4 px rectangle at 0.5 m/px: 1.5 m x 2 m, area 3 m2, perimeter 7 m.
    poly = DiagramObject(kind="polygon", unit="m", value=3.0,
                         points=[[100, 100], [103, 100], [103, 104], [100, 104]],
                         measures={"area": 3.0, "perimeter": 7.0})
    (row,) = _rows([poly], check=(0.3, 1.5))
    assert list(row) == FIELDNAMES
    assert (row["document"], row["page"]) == ("plot.pdf", "3")
    assert (row["area"], row["perimeter"], row["length"]) == (3.0, 7.0, "")
    assert row["calibrated"] == "yes"
    assert row["rotation_deg"] == 90.0
    assert (row["check_error"], row["check_error_pct"]) == (0.3, 1.5)
    # First vertex is the origin; the second is 3 px right = 1.5 m north.
    assert row["world_points"].startswith("(500.0,800.0); (500.0,801.5)")


def test_contour_levels_in_separate_fields():
    c = DiagramObject(kind="point_contour", points=[[100, 100]], levels=[
        {"reference": "1E-03", "distance": 50.0, "color": "#ff0000"},
        {"reference": "1E-04", "distance": 82.5, "color": "#00ff00"}])
    (row,) = _rows([c])
    assert row["level_references"] == "1E-03; 1E-04"
    assert row["level_distances"] == "50.0; 82.5"
    assert row["level_colors"] == "#ff0000; #00ff00"
    assert row["value"] == "" and row["check_error"] == ""


def test_full_precision_kept():
    line = DiagramObject(kind="distance", unit="m", value=1 / 3,
                         points=[[0, 0], [1, 0]], measures={"length": 1 / 3})
    (row,) = _rows([line])
    assert row["length"] == pytest.approx(1 / 3, rel=1e-15)
    assert row["measurements"] == "0.3333 m"
