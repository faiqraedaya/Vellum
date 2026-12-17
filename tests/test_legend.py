"""Legends: which entries each legend lists, in what order and under what
labels, and that their settings and placement survive a save and reopen."""
import json

import fitz
import pytest

from vellum.core import legend, pdf_import
from vellum.core.fonts import FontResolver
from vellum.core.models import DiagramObject, Point, ScaleInfo
from vellum.core.pdf_export import ExportStyle, PageMarkup, export_pdf
from vellum.core.pdf_import import import_markups

STYLE = ExportStyle(kind_colors={"polyline": "#123456"}, contour_color="#000000",
                    guide_color="#57534E", text_color="#1F2937", label_family="Helvetica",
                    label_px=13.0)


def _route(name, color="#ff0000", in_legend=True, hidden=False, kind="polyline"):
    return DiagramObject(kind=kind, name=name, points=[[100.0, 300.0], [400.0, 300.0]],
                         color=color, in_legend=in_legend, hidden=hidden)


def test_objects_are_listed_once_per_name():
    """A route drawn as several polylines is one entry, in the first one's
    colour; objects not marked, hidden, or of kinds with no swatch are not
    listed."""
    objs = [_route("OPF-SC-01X-G", "#ff0000"),
            _route("opf-sc-01x-g ", "#00ff00"),          # same name, case and spacing aside
            _route("Not marked", in_legend=False),
            _route("Hidden", hidden=True),
            _route("Note", kind="textbox"),
            _route("", color="")]                          # default name and kind colour
    got = legend.object_entries(objs, {"polyline": "#123456"})
    assert [(e["key"], e["label"], e["color"]) for e in got] == [
        ("obj:opf-sc-01x-g", "OPF-SC-01X-G", "#ff0000"),
        ("obj:" + objs[5].default_name().casefold(), objs[5].default_name(), "#123456")]


def test_images_show_their_border_and_name():
    """An image is listed by name with its border as an unfilled box; with
    no border it is listed by name alone."""
    framed = DiagramObject(kind="image", name="Plot plan", in_legend=True, border=True,
                           color="#0055aa", line_width=3.0, line_style="dashed",
                           fill_color="#ffcc00")
    bare = DiagramObject(kind="image", name="Logo", in_legend=True, border=False)
    got = legend.object_entries([framed, bare], {"image": "#123456"})
    assert [(e["label"], e["swatch"], e["color"], e["width"], e["style"], e["fill"])
            for e in got] == [
        ("Plot plan", "area", "#0055aa", 3.0, "dashed", ""),
        ("Logo", "note", "#123456", legend.DEFAULT_CONTOUR_WIDTH, "solid", "")]


def test_arrange_applies_order_hiding_and_labels():
    """Keys in the settings' order come first, entries it does not name
    follow in their natural order, hidden ones go, labels replace names;
    keys with no entry are ignored."""
    entries = [{"key": k, "label": k.upper()} for k in ("a", "b", "c", "d")]
    settings = legend.LegendSettings("Legend", order=["c", "gone", "a"], hidden=["b"],
                                     labels={"a": "Route A", "gone": "x"})
    assert [(e["key"], e["label"]) for e in legend.arrange(entries, settings)] == [
        ("c", "C"), ("a", "Route A"), ("d", "D")]


def test_default_placement_stacks_down_the_top_right():
    """Unplaced boxes stack MARGIN apart from the top right corner; a box
    with a saved position takes no room in the stack."""
    got = legend.place(600.0, 400.0, [("standard", 100.0, 50.0, None),
                                      ("risk", 80.0, 40.0, None)])
    assert got == {"standard": (488.0, 12.0), "risk": (508.0, 74.0)}
    got = legend.place(600.0, 400.0, [("standard", 100.0, 50.0, (0.0, 1.0)),
                                      ("risk", 80.0, 40.0, None)])
    assert got == {"standard": (0.0, 350.0), "risk": (508.0, 12.0)}


def test_saved_position_keeps_its_place_in_any_area():
    """A box dragged to a quarter of the way across and halfway down a
    1000 x 600 window: room 900 x 500, so (225, 250) is (0.25, 0.5). On a
    600 x 400 page it lands a quarter across the 500 px of room and halfway
    down the 350 px; a box dragged past the edge stays inside."""
    pos = legend.position((225.0, 250.0), (100.0, 100.0), (1000.0, 600.0))
    assert pos == pytest.approx((0.25, 0.5), abs=1e-12)
    got = legend.place(600.0, 400.0, [("standard", 100.0, 50.0, pos)])["standard"]
    assert got == pytest.approx((125.0, 175.0), abs=1e-9)
    assert legend.position((-50.0, 900.0), (100.0, 100.0), (1000.0, 600.0)) == (0.0, 1.0)


def test_object_legend_is_exported_where_placed_and_reopens(tmp_path):
    """A named route marked for the legend is listed under the user's title
    and label, with the legend at its saved corner and text size; all of it
    comes back on reopening."""
    blank = fitz.open()
    blank.new_page(width=600, height=400)
    path = tmp_path / "routes.pdf"
    legends = legend.default_legends("Routes")
    legends[legend.STANDARD].pos = (0.0, 1.0)                # bottom left
    legends[legend.STANDARD].font_px = 20.0
    legends[legend.STANDARD].labels = {"obj:opf-sc-02": "Second route"}
    # 72 dpi: one image px is one point, so the corner reads back unscaled.
    export_pdf(blank.tobytes(), str(path),
               [PageMarkup(0, [_route("OPF-SC-01X-G"), _route("OPF-SC-02", "#0000ff")],
                           ScaleInfo(1.0, 1.0, "m"), Point(0, 0), legends=legends)],
               72, STYLE, FontResolver())

    saved = fitz.open(str(path))
    found = [(a.info["content"], fitz.Rect(a.rect)) for a in saved[0].annots()
             if a.info["subject"] == "Legend"]
    saved.close()
    assert len(found) == 1
    content, rect = found[0]
    assert content == "Routes\nOPF-SC-01X-G\nSecond route"
    # The annotation's rect carries 1 px beyond the box for its border.
    assert (rect.x0, rect.y1) == pytest.approx((-1.0, 401.0), abs=0.01)
    # Title and two rows, each 20 px text plus ROW_EXTRA, inside PAD.
    assert rect.height > 3 * (20.0 + legend.ROW_EXTRA)

    back = import_markups(fitz.open("pdf", path.read_bytes()), 72)[0]
    assert back.legends[legend.STANDARD] == legends[legend.STANDARD]
    assert [o.in_legend for o in back.objects] == [True, True]


def test_hidden_legend_is_not_exported(tmp_path):
    blank = fitz.open()
    blank.new_page(width=600, height=400)
    path = tmp_path / "hidden.pdf"
    legends = legend.default_legends()
    legends[legend.STANDARD].visible = False
    export_pdf(blank.tobytes(), str(path),
               [PageMarkup(0, [_route("OPF-SC-01X-G")], ScaleInfo(1.0, 1.0, "m"), Point(0, 0),
                           legends=legends)],
               72, STYLE, FontResolver())
    saved = fitz.open(str(path))
    assert not [a for a in saved[0].annots() if a.info["subject"] == "Legend"]
    saved.close()


def test_older_files_keep_their_legend_title():
    """Files saved before the legends were split kept only the title."""
    doc = fitz.open()
    page = doc.new_page(width=600, height=400)
    data = {"version": 3, "dpi": 150, "scale_info": ScaleInfo().to_dict(),
            "origin": Point(0, 0).to_dict(), "legend_title": "Consequence"}
    doc.xref_set_key(page.xref, pdf_import.PRIVATE_KEY, fitz.get_pdf_str(json.dumps(data)))
    got = import_markups(doc, 150)[0].legends
    assert got[legend.STANDARD].title == "Consequence"
    assert got[legend.RISK].title == "Risk contours"


def test_everything_in_a_legend_scales_with_its_text(tmp_path):
    """Doubling the text size from the label size (13 px) doubles the whole
    box: padding, swatches and row spacing scale with the text. Text widths
    and heights are proportional to the font size; the annotation's rect is
    rounded out to whole pixels, so each size is good to 2 px."""
    sizes = []
    for font_px in (0.0, 26.0):
        blank = fitz.open()
        blank.new_page(width=600, height=400)
        path = tmp_path / f"size{font_px:g}.pdf"
        legends = legend.default_legends()
        legends[legend.STANDARD].font_px = font_px
        export_pdf(blank.tobytes(), str(path),
                   [PageMarkup(0, [_route("OPF-SC-01X-G"), _route("OPF-SC-02")],
                               ScaleInfo(1.0, 1.0, "m"), Point(0, 0), legends=legends)],
                   72, STYLE, FontResolver())
        saved = fitz.open(str(path))
        # Less the 1 px each side the annotation carries for the border.
        sizes += [(a.rect.width - 2, a.rect.height - 2) for a in saved[0].annots()
                  if a.info["subject"] == "Legend"]
        saved.close()
    (w1, h1), (w2, h2) = sizes
    assert (w2, h2) == pytest.approx((2 * w1, 2 * h1), abs=2.0)
