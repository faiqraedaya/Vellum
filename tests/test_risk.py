"""Risk contours: risk per source, summing, and decade lines.

Expected values are hand calculations from the rule in core.risk: log10 of
the risk is linear in distance between criteria, held at the first
criterion's risk inside it, and zero beyond the last. Scale 1 px = 1 m.
"""
import json
import math

import fitz
import numpy as np
import pytest

from vellum.core import contours, legend, pdf_import, risk
from vellum.core.fonts import FontResolver
from vellum.core.models import DiagramObject, Point, ScaleInfo
from vellum.core.pdf_export import ExportStyle, PageMarkup, export_pdf
from vellum.core.pdf_import import import_markups

RAMP = ("#000001", "#000002", "#000003", "#000004", "#000005", "#000006",
        "#000007", "#000008")
CRITERIA = [{"distance": 50.0, "risk": 1e-4}, {"distance": 120.0, "risk": 1e-5},
            {"distance": 200.0, "risk": 1e-6}]


def _source(kind="point_risk_contour", points=((0.0, 0.0),), levels=CRITERIA, name=""):
    return DiagramObject(kind=kind, name=name, points=[list(p) for p in points],
                         unit="m", levels=[dict(lv) for lv in levels])


def _cell(extent: float) -> float:
    """The grid cell for sources spanning `extent` on their longer side."""
    return extent / risk.MAX_CELLS_LONG_SIDE


def _radii(group, cx=0.0, cy=0.0) -> list:
    return [math.hypot(x - cx, y - cy) for line, _ in group["polygons"] for x, y in line]


def test_risk_at_is_log_linear_between_criteria():
    # 80 m lies 30/70 of the way from 50 m (1E-04) to 120 m (1E-05):
    # log10 R = -4 - 30/70 = -4.428571, R = 3.7276E-05 /yr.
    criteria = [(50.0, 1e-4), (120.0, 1e-5), (200.0, 1e-6)]
    r = risk.risk_at(np.array([80.0]), criteria)
    assert r[0] == pytest.approx(10 ** (-4 - 30 / 70), rel=1e-12)
    assert r[0] == pytest.approx(3.7276e-5, rel=1e-4)


def test_risk_held_inside_first_criterion_and_zero_beyond_last():
    criteria = [(50.0, 1e-4), (120.0, 1e-5), (200.0, 1e-6)]
    r = risk.risk_at(np.array([0.0, 25.0, 50.0, 200.0, 200.001, 500.0]), criteria)
    assert r == pytest.approx([1e-4, 1e-4, 1e-4, 1e-6, 0.0, 0.0], rel=1e-12, abs=0)


def test_single_point_source_lines_lie_on_its_criteria():
    groups = risk.build_risk_groups([_source()], 1.0, RAMP)
    assert [g["reference"] for g in groups] == ["1E-04/yr", "1E-05/yr", "1E-06/yr"]
    cell = _cell(400.0)       # out to 200 m either side of the point
    for g, radius in zip(groups, (50.0, 120.0, 200.0)):
        # Each line runs along a change of slope in log10(R), where the
        # interpolation inside a cell is least exact: within one cell.
        r = _radii(g)
        assert min(r) >= radius - cell
        assert max(r) <= radius + cell


def test_coincident_sources_add():
    # Two identical sources on one point: the total is 1E-04 where each
    # gives 5E-05, at d = 50 + 70 log10(2) = 71.072 m. That is between
    # criteria, where the risk is smooth, so the line is much closer than a
    # cell. Inside 50 m the total is 2E-04, so 1E-04 is the highest decade.
    groups = risk.build_risk_groups([_source(), _source()], 1.0, RAMP)
    assert groups[0]["reference"] == "1E-04/yr"
    expected = 50.0 + 70.0 * math.log10(2.0)
    assert expected == pytest.approx(71.072, abs=1e-3)
    r = _radii(groups[0])
    assert min(r) == pytest.approx(expected, abs=0.05)
    assert max(r) == pytest.approx(expected, abs=0.05)


def test_polyline_source_measures_from_nearest_point_of_line():
    # A 100 m segment with one criterion, 1E-04 /yr out to 50 m: the line is
    # the 50 m offset of the segment (a stadium).
    src = _source("polyline_risk_contour", ((0.0, 0.0), (100.0, 0.0)),
                  [{"distance": 50.0, "risk": 1e-4}])
    groups = risk.build_risk_groups([src], 1.0, RAMP)
    assert groups[0]["reference"] == "1E-04/yr"
    cell = _cell(200.0)       # -50 to 150 m along the segment
    for line, _ in groups[0]["polygons"]:
        for x, y in line:
            t = min(max(x / 100.0, 0.0), 1.0)
            d = math.hypot(x - 100.0 * t, y)
            assert 50.0 - cell - 1e-9 <= d <= 50.0 + 1e-6


def test_grid_cell_is_never_coarser_than_extent_over_max_cells():
    # The cell comes from the ladder 2**(n/8) px: between 1000 and
    # 1000 x 2**(1/8) = 1090.5 cells along the longer side.
    for span in (37.0, 400.0, 1234.5, 2.0e5):
        cell = 2.0 ** (risk._cell_step(span) / risk._CELL_STEPS_PER_OCTAVE)
        assert risk.MAX_CELLS_LONG_SIDE <= span / cell <= risk.MAX_CELLS_LONG_SIDE * 2 ** 0.125


def test_kept_source_grids_give_the_lines_of_a_fresh_calculation(monkeypatch):
    # Each source's part of the grid is kept and reused (risk._contribution),
    # so the lines must not depend on what was calculated before.
    a, b = _source(), _source(points=((150.0, 0.0),))
    risk.build_risk_groups([a, b], 1.0, RAMP)
    b.levels = [{"distance": 60.0, "risk": 1e-4}, {"distance": 210.0, "risk": 1e-6}]
    reused = risk.build_risk_groups([a, b], 1.0, RAMP)
    monkeypatch.setattr(risk, "_cache", type(risk._cache)())
    monkeypatch.setattr(risk, "_cache_bytes", 0)
    fresh = risk.build_risk_groups([a, b], 1.0, RAMP)
    assert [g["reference"] for g in reused] == [g["reference"] for g in fresh]
    for g, h in zip(reused, fresh):
        assert len(g["polygons"]) == len(h["polygons"])
        for (line, _), (expected, _) in zip(g["polygons"], h["polygons"]):
            assert np.array_equal(line, expected)


def test_decades_stop_at_the_lowest_risk_given():
    # Lowest criterion 3E-07: a 1E-07 line would only trace the zero beyond
    # the last distance, so the lowest decade drawn is 1E-06.
    src = _source(levels=[{"distance": 50.0, "risk": 1e-4},
                          {"distance": 200.0, "risk": 3e-7}])
    refs = [g["reference"] for g in risk.build_risk_groups([src], 1.0, RAMP)]
    assert refs == ["1E-04/yr", "1E-05/yr", "1E-06/yr"]


def test_decade_colours_are_fixed_per_decade():
    assert risk.decade_color(-2, RAMP) == RAMP[0]
    assert risk.decade_color(-1, RAMP) == RAMP[0]       # above the ramp
    assert risk.decade_color(-4, RAMP) == RAMP[2]
    assert risk.decade_color(-12, RAMP) == RAMP[-1]     # below the ramp


def test_invalid_source_is_left_out_and_named():
    bad = _source(name="R2", levels=[{"distance": 50.0, "risk": 0.0}])
    groups = risk.build_risk_groups([_source(), bad], 1.0, RAMP)
    assert groups[-1]["reference"] == "Not included, invalid criteria: R2"
    assert groups[-1]["polygons"] == [] and groups[-1]["color"] == ""


def test_levels_error_and_warning():
    assert risk.levels_error(CRITERIA) is None
    assert risk.levels_error([]) is not None
    assert "distance" in risk.levels_error([{"distance": 0.0, "risk": 1e-4}])
    assert "risk" in risk.levels_error([{"distance": 10.0, "risk": 1.5}])
    assert "risk" in risk.levels_error([{"distance": 10.0, "risk": math.nan}])
    assert "same distance" in risk.levels_error(
        [{"distance": 10.0, "risk": 1e-4}, {"distance": 10.0, "risk": 1e-5}])
    assert risk.levels_warning(CRITERIA) is None
    assert risk.levels_warning([{"distance": 10.0, "risk": 1e-5},
                                {"distance": 20.0, "risk": 1e-4}]) is not None


def test_merged_contours_skip_risk_sources():
    assert contours.build_contour_groups([_source()], 1.0) == []
    src = _source()
    assert contours.unify_styles([src]) == []
    assert src.levels == CRITERIA


def test_risk_contour_round_trips_through_pdf(tmp_path):
    """The source is saved with its criteria; the decade lines and the
    legend are derived markups, rebuilt rather than read back."""
    blank = fitz.open()
    blank.new_page(width=600, height=400)
    path = tmp_path / "risk.pdf"
    src = _source(points=((300.0, 200.0),), name="Pump")
    style = ExportStyle(kind_colors={}, contour_color="#000000", guide_color="#57534E",
                        text_color="#1F2937", label_family="Helvetica", label_px=13.0,
                        risk_ramp=RAMP)
    export_pdf(blank.tobytes(), str(path),
               [PageMarkup(0, [src], ScaleInfo(1.0, 1.0, "m"), Point(0, 0))],
               150, style, FontResolver())

    saved = fitz.open(str(path))
    annots = list(saved[0].annots())
    # No reference contours, so the risk legend is the only one.
    assert [a.info["subject"] for a in annots] == ["Contour"] * 3 + ["Pump", "Risk Legend"]
    assert [a.info["content"] for a in annots[:3]] == ["1E-04/yr", "1E-05/yr", "1E-06/yr"]
    saved.close()

    back = import_markups(fitz.open("pdf", path.read_bytes()), 150)[0].objects
    assert len(back) == 1
    assert back[0].kind == "point_risk_contour"
    assert back[0].levels == CRITERIA


# -- Spread along the line ----------------------------------------------------
# Expected values from the spread rule: risk(P) = sum of R_i / L * l_i(P),
# l_i(P) the length of line within d_i of P.

LINE = [(0.0, 0.0), (100.0, 0.0)]


def _spread_risk(points, rows, x, y) -> float:
    return float(risk.spread_risk_at(np.array([x]), np.array([y]), points, rows)[0, 0])


def test_spread_on_and_beside_a_straight_line():
    rows = [(10.0, 1e-4)]
    # On the line, far from its ends: 20 m in reach, 1E-04 x 20/100.
    assert _spread_risk(LINE, rows, 50, 0) == pytest.approx(2.0e-5, rel=1e-12)
    # 6 m off the line: chord 2 sqrt(100 - 36) = 16 m.
    assert _spread_risk(LINE, rows, 50, 6) == pytest.approx(1.6e-5, rel=1e-12)
    # At either end: 10 m of line in reach.
    assert _spread_risk(LINE, rows, 0, 0) == pytest.approx(1.0e-5, rel=1e-12)
    assert _spread_risk(LINE, rows, 100, 0) == pytest.approx(1.0e-5, rel=1e-12)
    # Just out of reach.
    assert _spread_risk(LINE, rows, 50, 10.01) == 0.0


def test_spread_rows_add():
    # 1E-04 x 20/100 + 1E-05 x 40/100 = 2.4E-05.
    rows = [(10.0, 1e-4), (20.0, 1e-5)]
    assert _spread_risk(LINE, rows, 50, 0) == pytest.approx(2.4e-5, rel=1e-12)


def test_spread_whole_line_in_reach_gives_full_frequency():
    assert _spread_risk([(0.0, 0.0), (10.0, 0.0)], [(10.0, 1e-4)], 5, 0) == pytest.approx(
        1.0e-4, rel=1e-12)


def test_spread_at_a_corner_counts_both_legs():
    # L = 100 m; at the corner 10 m of each leg is in reach: 1E-04 x 20/100.
    pts = [(0.0, 0.0), (50.0, 0.0), (50.0, 50.0)]
    assert _spread_risk(pts, [(10.0, 1e-4)], 50, 0) == pytest.approx(2.0e-5, rel=1e-12)


def test_spread_risk_integrates_to_frequency_times_circle_area():
    # Over the plane, R x pi x d^2 = 1E-04 x pi x 100 = 3.1416E-02.
    src = _source("polyline_risk_contour", LINE, [{"distance": 10.0, "risk": 1e-4}])
    src.spread = True
    xs, ys, total = risk.risk_grid([src], 1.0)
    cell = xs[1] - xs[0]
    assert total.sum() * cell * cell == pytest.approx(1e-4 * math.pi * 100.0, rel=0.01)


def test_shared_reach_allowed_only_when_spread():
    rows = [{"distance": 10.0, "risk": 1e-4}, {"distance": 10.0, "risk": 1e-5}]
    assert risk.levels_error(rows, spread=True) is None
    assert "same distance" in risk.levels_error(rows)
    # Independent rows: no note when the frequency does not fall with reach.
    assert risk.levels_warning([{"distance": 10.0, "risk": 1e-5},
                                {"distance": 20.0, "risk": 1e-4}], spread=True) is None


def test_spread_source_draws_its_decade():
    src = _source("polyline_risk_contour", LINE, [{"distance": 10.0, "risk": 1e-4}],
                  name="Section 1")
    src.spread = True
    groups = risk.build_risk_groups([src], 1.0, RAMP)
    # Peak 1E-04 x 20/100 = 2E-05: the 1E-05 decade is the only one.
    assert [g["reference"] for g in groups] == ["1E-05/yr"]


def test_spread_round_trips_through_pdf_as_format_3(tmp_path):
    blank = fitz.open()
    blank.new_page(width=600, height=400)
    path = tmp_path / "spread.pdf"
    src = _source("polyline_risk_contour", ((100.0, 200.0), (400.0, 200.0)),
                  [{"distance": 10.0, "risk": 1e-4}], name="Section 1")
    src.spread = True
    style = ExportStyle(kind_colors={}, contour_color="#000000", guide_color="#57534E",
                        text_color="#1F2937", label_family="Helvetica", label_px=13.0,
                        risk_ramp=RAMP)
    export_pdf(blank.tobytes(), str(path),
               [PageMarkup(0, [src], ScaleInfo(1.0, 1.0, "m"), Point(0, 0))],
               150, style, FontResolver())

    saved = fitz.open(str(path))
    source = next(a for a in saved[0].annots() if a.info["subject"] == "Section 1")
    # The markup's own Vellum data, as pdf_import reads it.
    assert pdf_import._private(saved, source.xref)["version"] == 3
    saved.close()

    back = import_markups(fitz.open("pdf", path.read_bytes()), 150)[0].objects
    assert back[0].spread is True


def test_risk_contours_get_a_legend_of_their_own(tmp_path):
    """Reference contours keep the page's legend; the risk decades go in a
    second legend directly below it."""
    blank = fitz.open()
    blank.new_page(width=600, height=400)
    path = tmp_path / "legends.pdf"
    ref = DiagramObject(kind="point_contour", name="Jet", points=[[100.0, 100.0]],
                        levels=[{"reference": "37.5 kW/m2", "distance": 20.0, "color": "#ff0000"}])
    style = ExportStyle(kind_colors={}, contour_color="#000000", guide_color="#57534E",
                        text_color="#1F2937", label_family="Helvetica", label_px=13.0,
                        risk_ramp=RAMP)
    export_pdf(blank.tobytes(), str(path),
               [PageMarkup(0, [ref, _source(points=((300.0, 200.0),), name="Pump")],
                           ScaleInfo(1.0, 1.0, "m"), Point(0, 0),
                           legends=legend.default_legends("Consequence"))],
               150, style, FontResolver())

    saved = fitz.open(str(path))
    # Read each annotation inside the loop: PyMuPDF's annotation objects
    # are not valid once the iteration has moved past them.
    legends = {a.info["subject"]: (a.info["content"], fitz.Rect(a.rect))
               for a in saved[0].annots() if a.info["subject"] in ("Legend", "Risk Legend")}
    assert legends["Legend"][0] == "Consequence\n37.5 kW/m2"
    assert legends["Risk Legend"][0] == "Risk contours\n1E-04/yr\n1E-05/yr\n1E-06/yr"
    # Below, clear of it. The annotation rects carry a margin for the
    # border stroke, so the gap between them is a little under the 12 px.
    assert legends["Risk Legend"][1].y0 > legends["Legend"][1].y1
    saved.close()


def test_risk_line_width_is_saved_with_the_page(tmp_path):
    """The page's risk line width strokes every decade line, and reopens."""
    blank = fitz.open()
    blank.new_page(width=600, height=400)
    path = tmp_path / "width.pdf"
    style = ExportStyle(kind_colors={}, contour_color="#000000", guide_color="#57534E",
                        text_color="#1F2937", label_family="Helvetica", label_px=13.0,
                        risk_ramp=RAMP)
    export_pdf(blank.tobytes(), str(path),
               [PageMarkup(0, [_source(points=((300.0, 200.0),))], ScaleInfo(1.0, 1.0, "m"),
                           Point(0, 0), risk_line_width=0.5)],
               150, style, FontResolver())

    saved = fitz.open(str(path))
    # 0.5 image px at 150 dpi is 0.5 x 72 / 150 = 0.24 pt.
    widths = [a.border["width"] for a in saved[0].annots() if a.info["subject"] == "Contour"]
    assert widths == pytest.approx([0.24] * 3, abs=1e-3)
    saved.close()
    assert import_markups(fitz.open("pdf", path.read_bytes()), 150)[0].risk_line_width == 0.5


def test_risk_colours_are_saved_with_the_page(tmp_path):
    """The document's decade colours draw the lines and the legend, and
    reopen; colours that are not #rrggbb are not taken back."""
    blank = fitz.open()
    blank.new_page(width=600, height=400)
    path = tmp_path / "colours.pdf"
    custom = ("#111111", "#222222", "#333333", "#444444", "#555555", "#666666",
              "#777777", "#888888")
    style = ExportStyle(kind_colors={}, contour_color="#000000", guide_color="#57534E",
                        text_color="#1F2937", label_family="Helvetica", label_px=13.0,
                        risk_ramp=RAMP)
    export_pdf(blank.tobytes(), str(path),
               [PageMarkup(0, [_source(points=((300.0, 200.0),))], ScaleInfo(1.0, 1.0, "m"),
                           Point(0, 0), risk_ramp=custom)],
               150, style, FontResolver())

    saved = fitz.open(str(path))
    # 1E-04, 1E-05 and 1E-06 are ramp entries 2, 3 and 4 (RAMP_TOP_EXPONENT -2).
    strokes = [a.colors["stroke"] for a in saved[0].annots() if a.info["subject"] == "Contour"]
    assert strokes == [pytest.approx((v, v, v), abs=1e-3) for v in (0x33 / 255, 0x44 / 255, 0x55 / 255)]
    saved.close()
    assert import_markups(fitz.open("pdf", path.read_bytes()), 150)[0].risk_ramp == list(custom)


def test_invalid_saved_colours_are_ignored():
    doc = fitz.open()
    page = doc.new_page(width=600, height=400)
    data = {"version": 3, "dpi": 150, "scale_info": ScaleInfo().to_dict(),
            "origin": Point(0, 0).to_dict(), "risk_ramp": ["#123456", "red"]}
    doc.xref_set_key(page.xref, pdf_import.PRIVATE_KEY, fitz.get_pdf_str(json.dumps(data)))
    assert import_markups(doc, 150)[0].risk_ramp is None
