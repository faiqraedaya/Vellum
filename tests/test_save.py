"""Saving into the PDF itself, and images opened as PDFs.

Expected sizes are hand calculations: a page renders at `dpi` to
width_pt * dpi / 72 pixels (PDF user space unit is 1/72 in, ISO 32000-1,
8.3.2.3).
"""
import json

import fitz
import pytest
from PySide6.QtGui import QColor, QImage

from vellum.core.fonts import FontResolver
from vellum.core.models import DiagramObject, Point, ScaleInfo
from vellum.core.pages import MAX_SIDE_PX, image_pdf
from vellum.core.pdf_export import ExportStyle, PageMarkup, export_pdf
from vellum.core.pdf_import import PRIVATE_KEY, import_markups

DPI = 150


def _style() -> ExportStyle:
    return ExportStyle(kind_colors={}, contour_color="#000000", guide_color="#57534E",
                       text_color="#1F2937", label_family="Helvetica", label_px=13.0)


def _line() -> DiagramObject:
    return DiagramObject(kind="distance", name="L1", color="#ff0000", line_width=2.0,
                         points=[[100, 100], [400, 100]])


def _open_like_viewer(path) -> fitz.Document:
    """Open a saved PDF as the viewer does: from bytes, with the markups
    Vellum takes over removed from the document."""
    doc = fitz.open("pdf", path.read_bytes())
    import_markups(doc, DPI)
    return doc


def _save(source: bytes, path, objects, scale=ScaleInfo()):
    return export_pdf(source, str(path), [PageMarkup(0, objects, scale, Point(0, 0))],
                      DPI, _style(), FontResolver())


def test_image_pdf_renders_to_image_pixels(tmp_path):
    # 300 x 200 px at 150 dpi: a 144 x 96 pt page (300 * 72 / 150 = 144).
    png = tmp_path / "site.png"
    img = QImage(300, 200, QImage.Format.Format_RGB32)
    img.fill(QColor("#336699"))
    assert img.save(str(png))
    doc = image_pdf(str(png), DPI)
    assert len(doc) == 1
    assert (doc[0].rect.width, doc[0].rect.height) == pytest.approx((144.0, 96.0), abs=1e-6)
    pix = doc[0].get_pixmap(dpi=DPI)
    assert (pix.width, pix.height) == (300, 200)


def test_image_pdf_refuses_oversized_image(tmp_path):
    png = tmp_path / "long.png"
    img = QImage(MAX_SIDE_PX + 1, 1, QImage.Format.Format_RGB32)
    img.fill(QColor("#000000"))
    assert img.save(str(png))
    with pytest.raises(ValueError):
        image_pdf(str(png), DPI)


def test_save_over_the_open_file(tmp_path):
    """Save writes into the very file the document was opened from, and the
    markups come back from it on the next open."""
    path = tmp_path / "drawing.pdf"
    blank = fitz.open()
    blank.new_page(width=600, height=400)
    blank.save(str(path))

    doc = _open_like_viewer(path)
    _save(doc.tobytes(), path, [_line()])
    doc = _open_like_viewer(path)
    _save(doc.tobytes(), path, [_line(), _line()])       # and again, over itself

    reopened = import_markups(fitz.open("pdf", path.read_bytes()), DPI)
    assert len(reopened[0].objects) == 2
    assert reopened[0].objects[0].points == [pytest.approx(p, abs=0.05) for p in _line().points]
    # Nothing left behind but the file itself.
    assert [f.name for f in tmp_path.iterdir()] == ["drawing.pdf"]


def test_failed_save_leaves_no_temporary_file(tmp_path):
    # A folder in the way of the target makes the final move fail.
    target = tmp_path / "taken.pdf"
    target.mkdir()
    blank = fitz.open()
    blank.new_page(width=600, height=400)
    with pytest.raises(OSError):
        _save(blank.tobytes(), target, [_line()])
    assert [f.name for f in tmp_path.iterdir()] == ["taken.pdf"]


def test_resave_drops_a_cleared_scale(tmp_path):
    """A page saved calibrated, then saved again with nothing on it, keeps no
    trace of the old scale: no Vellum page data, no Vellum viewport."""
    path = tmp_path / "drawing.pdf"
    blank = fitz.open()
    blank.new_page(width=600, height=400)
    _save(blank.tobytes(), path, [_line()], ScaleInfo(DPI / 72.0, 1.0, "m"))
    saved = fitz.open(str(path))
    assert saved.xref_get_key(saved[0].xref, "VP")[0] == "array"
    saved.close()

    doc = _open_like_viewer(path)
    export_pdf(doc.tobytes(), str(path), [], DPI, _style(), FontResolver())
    saved = fitz.open(str(path))
    assert saved.xref_get_key(saved[0].xref, PRIVATE_KEY)[0] == "null"
    assert saved.xref_get_key(saved[0].xref, "VP")[0] == "null"
    assert len(list(saved[0].annots())) == 0


def test_hidden_markups_round_trip(tmp_path):
    """A hidden object is saved with the annotation Hidden flag (ISO 32000-1,
    12.5.3, Table 165), so no viewer draws it, and opens hidden again. A
    hidden contour adds no merged contour ring or legend entry."""
    path = tmp_path / "drawing.pdf"
    blank = fitz.open()
    blank.new_page(width=600, height=400)
    hidden_line = _line()
    hidden_line.hidden = True
    contour = DiagramObject(kind="point_contour", name="C1", points=[[300, 200]],
                            levels=[{"reference": "Lethal", "distance": 50.0,
                                     "color": "#ff0000"}], hidden=True)
    _save(blank.tobytes(), path, [hidden_line, _line(), contour])

    saved = fitz.open(str(path))
    flags = [bool(a.flags & fitz.PDF_ANNOT_IS_HIDDEN) for a in saved[0].annots()]
    assert sorted(flags) == [False, True, True]        # no contour ring, no legend
    saved.close()

    back = import_markups(fitz.open("pdf", path.read_bytes()), DPI)[0].objects
    assert [o.hidden for o in back] == [True, False, True]


def test_locked_markups_round_trip(tmp_path):
    """A locked object is saved with the annotation Locked flag (ISO 32000-1,
    12.5.3, Table 165), which other editors honour, and opens locked again."""
    path = tmp_path / "drawing.pdf"
    blank = fitz.open()
    blank.new_page(width=600, height=400)
    locked_line = _line()
    locked_line.locked = True
    _save(blank.tobytes(), path, [locked_line, _line()])

    saved = fitz.open(str(path))
    flags = [bool(a.flags & fitz.PDF_ANNOT_IS_LOCKED) for a in saved[0].annots()]
    assert flags == [True, False]
    saved.close()

    back = import_markups(fitz.open("pdf", path.read_bytes()), DPI)[0].objects
    assert [o.locked for o in back] == [True, False]


def test_contour_ring_stacks_at_its_top_contour(tmp_path):
    """Viewers draw annotations in the order of the page's /Annots, so the
    merged ring of two contours sharing a reference goes in just before the
    later of them, above the line between them, as the canvas draws it."""
    path = tmp_path / "drawing.pdf"
    blank = fitz.open()
    blank.new_page(width=600, height=400)
    level = {"reference": "Lethal", "distance": 50.0, "color": "#ff0000"}
    c1 = DiagramObject(kind="point_contour", name="C1", points=[[200, 200]], levels=[dict(level)])
    c2 = DiagramObject(kind="point_contour", name="C2", points=[[260, 200]], levels=[dict(level)])
    _save(blank.tobytes(), path, [c1, _line(), c2])

    saved = fitz.open(str(path))
    assert [a.info["subject"] for a in saved[0].annots()] == ["C1", "L1", "Contour", "C2", "Legend"]
    saved.close()
    back = import_markups(fitz.open("pdf", path.read_bytes()), DPI)[0].objects
    assert [o.name for o in back] == ["C1", "L1", "C2"]


def test_rotation_and_check_point_round_trip(tmp_path):
    # A rotated calibration and its check point come back as saved, and the
    # point's world coordinates in the private data use the rotation.
    source = fitz.open(); source.new_page(width=300, height=200)
    scale = ScaleInfo(40.0, 20.0, "m")
    point = DiagramObject(kind="point", name="P", points=[[140, 100]])
    markup = PageMarkup(0, [point], scale, Point(100, 100), (500.0, 800.0),
                        rotation_deg=90.0,
                        check_point={"image": [100.0, 70.0], "world": [485.0, 800.2]})
    path = tmp_path / "rotated.pdf"
    export_pdf(source.tobytes(), str(path), [markup], DPI, _style(), FontResolver())

    imp = import_markups(fitz.open(str(path)), DPI)[0]
    assert imp.rotation_deg == pytest.approx(90.0, abs=1e-12)
    assert imp.origin_world == pytest.approx((500.0, 800.0), abs=1e-12)
    assert imp.check_point == {"image": pytest.approx([100.0, 70.0], abs=1e-9),
                               "world": pytest.approx([485.0, 800.2], abs=1e-12)}


def test_page_data_without_rotation_loads_unrotated(tmp_path):
    # Page data saved before rotation existed (format v1) has no
    # rotation_deg or check_point keys.
    doc = fitz.open(); page = doc.new_page(width=300, height=200)
    data = {"version": 1, "dpi": DPI, "scale_info": ScaleInfo(100.0, 5.0, "m").to_dict(),
            "origin": Point(10, 20).to_dict(), "origin_world": [1.0, 2.0]}
    doc.xref_set_key(page.xref, PRIVATE_KEY, fitz.get_pdf_str(json.dumps(data)))
    imp = import_markups(doc, DPI)[0]
    assert imp.scale.unit == "m"
    assert imp.rotation_deg == 0.0
    assert imp.check_point == {}


def test_newer_format_is_refused():
    from vellum.core.pdf_import import FORMAT_VERSION, NewerFormatError
    doc = fitz.open(); page = doc.new_page(width=300, height=200)
    data = {"version": FORMAT_VERSION + 1, "dpi": DPI,
            "scale_info": ScaleInfo().to_dict(), "origin": Point(0, 0).to_dict()}
    doc.xref_set_key(page.xref, PRIVATE_KEY, fitz.get_pdf_str(json.dumps(data)))
    with pytest.raises(NewerFormatError, match="newer version of Vellum"):
        import_markups(doc, DPI)


def test_new_objects_have_iso_timestamps():
    from datetime import datetime
    stamp = DiagramObject(kind="point").timestamp
    assert datetime.fromisoformat(stamp).date() == datetime.now().date()


def test_label_shows_name_and_measurement_independently():
    obj = DiagramObject(kind="polyline", name="Route", unit="m", measures={"length": 12.5})
    assert obj.label_lines("Polyline") == ["Route: 12.5 m"]
    obj.show_label = False
    assert obj.label_lines("Polyline") == ["12.5 m"]
    obj.measured = False
    assert obj.label_lines("Polyline") == []
    obj.show_label = True
    assert obj.label_lines("Polyline") == ["Route"]


def test_plain_markup_saved_before_show_label_stays_unlabelled():
    data = DiagramObject(kind="polyline", name="Route", measured=False).to_dict()
    del data["show_label"]
    assert DiagramObject.from_dict(data).show_label is False
