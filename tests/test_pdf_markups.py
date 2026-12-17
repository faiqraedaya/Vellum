"""Native PDF markups: Vellum objects -> PDF annotations -> Vellum objects.

All documents here are built in the test, so no drawing or client file is
needed. Coordinates are checked by hand against ISO 32000-1 (PDF 1.7):
user space has y up from the page's bottom-left (8.3.2.3), and an image
pixel at `dpi` is 72/dpi points (the page is drawn at dpi/72 px per point).
"""
import base64
import json

import fitz
import pytest
from PySide6.QtCore import QBuffer, QByteArray, QIODevice
from PySide6.QtGui import QColor, QImage

from vellum.core import pdf_import
from vellum.core.fonts import FontResolver
from vellum.core.models import DiagramObject, Point, ScaleInfo
from vellum.core.pdf_export import ExportStyle, PageMarkup, export_pdf
from vellum.core.pdf_import import PRIVATE_KEY, import_markups

DPI = 150
TOL_PX = 0.05        # coordinates pass through PDF reals written to 4 decimals


def _style() -> ExportStyle:
    return ExportStyle(kind_colors={}, contour_color="#000000", guide_color="#57534E",
                       text_color="#1F2937", label_family="Helvetica", label_px=13.0)


def _png_b64(width: int, height: int) -> str:
    img = QImage(width, height, QImage.Format.Format_RGB32)
    img.fill(QColor("#336699"))
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return base64.b64encode(bytes(data)).decode("ascii")


def _objects() -> list:
    """One object of every markup kind, in image px of a 600 x 400 pt page
    drawn at 150 dpi (1250 x 833 px)."""
    return [
        DiagramObject(kind="distance", name="L1", color="#ff0000", line_width=3.0,
                      points=[[100, 100], [400, 150]], measured=False, opacity=0.5),
        DiagramObject(kind="arrow", name="A1", color="#0000ff", line_width=4.0,
                      points=[[100, 300], [300, 250]], line_ends=["None", "ClosedArrow"]),
        DiagramObject(kind="polyline", name="PL1", color="#00aa00", line_width=2.0,
                      points=[[500, 100], [600, 200], [700, 120]], measured=False),
        DiagramObject(kind="polygon", name="PG1", color="#aa00aa", line_width=2.0,
                      points=[[800, 100], [950, 120], [900, 260]], measured=False,
                      fill_color="#ffcc00", fill_opacity=0.4),
        DiagramObject(kind="ellipse", name="E1", color="#333333", line_width=2.0,
                      points=[[100, 400], [300, 520]], measured=False),
        DiagramObject(kind="rectangle", name="R1", color="#cc0000", line_width=5.0,
                      points=[[400, 400], [600, 500]], fill_color="#eeeeee"),
        DiagramObject(kind="arc", name="Arc1", color="#008888", line_width=3.0,
                      points=[[700, 400], [900, 600]], start_angle=20.0, end_angle=160.0),
        DiagramObject(kind="textbox", name="T1", color="#ff0000", line_width=2.0,
                      points=[[100, 600], [400, 700]], text="Hello", font_family="Helvetica",
                      font_size=12, font_color="#000000"),
        DiagramObject(kind="callout", name="C1", color="#dc2626", line_width=1.0,
                      points=[[900, 650], [1150, 750], [700, 800], [880, 700]],
                      text="Callout", font_family="Helvetica", font_size=10,
                      font_color="#dc2626", line_ends=["OpenArrow"]),
        DiagramObject(kind="image", name="I1", line_width=0.0, border=False,
                      points=[[1000, 100], [1200, 200]], image=_png_b64(40, 20)),
        DiagramObject(kind="image", name="I2", color="#0055aa", line_width=4.0,
                      line_style="dashed", border=True,
                      points=[[1000, 300], [1200, 400]], image=_png_b64(40, 20)),
    ]


def _page_doc(setup: str) -> bytes:
    """A one-page PDF 600 x 400 pt as displayed, laid out three ways."""
    doc = fitz.open()
    if setup == "plain":
        doc.new_page(width=600, height=400)
    elif setup == "rotated":
        # Stored portrait, shown landscape: /Rotate 90 (ISO 32000-1, 7.7.3.3).
        doc.new_page(width=400, height=600).set_rotation(90)
    elif setup == "cropped":
        # The displayed page is a window into a larger media box (14.11.2).
        page = doc.new_page(width=800, height=600)
        page.set_cropbox(fitz.Rect(100, 50, 700, 450))
    return doc.tobytes()


def _export(tmp_path, setup: str, objects: list) -> fitz.Document:
    out = tmp_path / f"{setup}.pdf"
    scale = ScaleInfo(DPI / 72.0, 1.0, "m")
    report = export_pdf(_page_doc(setup), str(out), [PageMarkup(0, objects, scale, Point(0, 0))],
                        DPI, _style(), FontResolver())
    assert report.annotations == len(objects)
    return fitz.open(str(out))


def _strip_private(doc: fitz.Document):
    """Drop Vellum's own copy of each object, leaving only the standard keys
    another editor would write."""
    page = doc[0]
    doc.xref_set_key(page.xref, PRIVATE_KEY, "null")
    for annot in page.annots():
        doc.xref_set_key(annot.xref, PRIVATE_KEY, "null")


def _assert_same(a: DiagramObject, b: DiagramObject):
    assert b.kind == a.kind
    assert len(b.points) == len(a.points), a.kind
    for p, q in zip(a.points, b.points):
        assert q == pytest.approx(p, abs=TOL_PX), a.kind
    assert b.line_width == pytest.approx(a.line_width, abs=1e-3), a.kind
    assert b.opacity == pytest.approx(a.opacity, abs=1e-3), a.kind
    if a.kind != "image" or a.border:
        assert b.color.lower() == a.color.lower(), a.kind
    if a.kind in ("arrow", "callout"):
        assert b.line_ends == a.line_ends
    if a.kind == "arc":
        assert b.start_angle == pytest.approx(a.start_angle, abs=1e-3)
        assert b.end_angle == pytest.approx(a.end_angle, abs=1e-3)
    if a.kind in ("textbox", "callout"):
        assert b.text == a.text
        assert b.font_size == a.font_size
        assert b.font_color.lower() == a.font_color.lower()
    if a.kind in ("polygon", "rectangle"):
        assert b.fill_color.lower() == a.fill_color.lower()
        assert b.fill_opacity == pytest.approx(a.fill_opacity, abs=1e-3)
    if a.kind == "image":
        assert QImage.fromData(base64.b64decode(b.image)).size().toTuple() == (40, 20)
        assert b.border == a.border
        assert b.line_style == a.line_style


@pytest.mark.parametrize("setup", ["plain", "rotated", "cropped"])
def test_round_trip_with_vellum_data(tmp_path, setup):
    """Vellum's own file opens back exactly as it was written."""
    objects = _objects()
    doc = _export(tmp_path, setup, objects)
    back = import_markups(doc, DPI)[0].objects
    assert [o.kind for o in back] == [o.kind for o in objects]
    for a, b in zip(objects, back):
        _assert_same(a, b)
    assert not list(doc[0].annots()), "imported markups are taken out of the page"


def test_version_2_images_have_no_border(tmp_path):
    """Before format 3 an image held border = True but drew none, so it
    reopens without one."""
    doc = _export(tmp_path, "plain", [_objects()[-1]])
    annot = next(doc[0].annots())
    data = pdf_import._private(doc, annot.xref)
    data["version"] = 2
    doc.xref_set_key(annot.xref, PRIVATE_KEY, fitz.get_pdf_str(json.dumps(data)))
    assert import_markups(doc, DPI)[0].objects[0].border is False


@pytest.mark.parametrize("setup", ["plain", "rotated", "cropped"])
def test_round_trip_from_standard_keys(tmp_path, setup):
    """Without Vellum's private data - as after another editor rewrites the
    file - every object is rebuilt from the standard annotation keys alone."""
    objects = _objects()
    doc = _export(tmp_path, setup, objects)
    _strip_private(doc)
    back = import_markups(doc, DPI)[0].objects
    assert [o.kind for o in back] == [o.kind for o in objects]
    for a, b in zip(objects, back):
        _assert_same(a, b)


def _raw_annot(page: fitz.Page, subtype: str, keys: dict) -> int:
    """An annotation written key by key, as another editor would."""
    doc = page.parent
    xref = doc.get_new_xref()
    doc.update_object(xref, f"<< /Type /Annot /Subtype /{subtype} >>")
    for k, v in keys.items():
        doc.xref_set_key(xref, k, v)
    annots = doc.xref_get_key(page.xref, "Annots")
    body = annots[1][1:-1] if annots[0] == "array" else ""
    doc.xref_set_key(page.xref, "Annots", f"[{body} {xref} 0 R]")
    return xref


def test_bluebeam_style_markups():
    """Keys as Bluebeam Revu writes them, at 72 dpi so 1 px = 1 pt and a
    point (x, y) in user space is pixel (x, 600 - y) on a 600 pt high page."""
    doc = fitz.open()
    page = doc.new_page(width=600, height=600)
    # Callout: RD in rectangle order [left bottom right top] (see
    # pdf_import._inner_rect), CL = tip, knee, end; no border.
    _raw_annot(page, "FreeText", {
        "Rect": "[100 300 300 400]", "RD": "[50 10 5 20]", "IT": "/FreeTextCallout",
        "CL": "[60 350 120 350 150 350]", "LE": "/OpenArrow", "BS": "<< /W 0 >>",
        "DA": "(1 0 0 rg /Helv 10 Tf)", "Contents": "(Note)",
    })
    # Arc: 2 pt stroke centred on the path, so the ellipse box is /Rect
    # inset by 1 pt; Angle1/Angle2 anticlockwise from +x in user space.
    _raw_annot(page, "Circle", {
        "Rect": "[100 100 200 200]", "IT": "/CircleArc", "BS": "<< /W 2 >>",
        "Angle1": "0", "Angle2": "90", "C": "[0 0 1]",
    })
    # Arrow in the compressed /LE form, with no space between the names.
    _raw_annot(page, "Line", {
        "Rect": "[90 90 210 160]", "L": "[100 100 200 150]", "LE": "[/None/ClosedArrow]",
        "BS": "<< /W 1.5 >>", "C": "[0 0.5 0]",
    })
    # Reopen so MuPDF reads the hand-written /Annots afresh.
    doc = fitz.open("pdf", doc.tobytes())
    objs = import_markups(doc, 72)[0].objects
    callout, arc, arrow = objs

    assert callout.kind == "callout"
    assert callout.points[0] == pytest.approx([150, 220], abs=1e-6)    # x 100+50, y 600-380
    assert callout.points[1] == pytest.approx([295, 290], abs=1e-6)    # x 300-5,  y 600-310
    assert callout.points[2] == pytest.approx([60, 250], abs=1e-6)     # tip
    assert callout.points[3] == pytest.approx([120, 250], abs=1e-6)    # knee
    assert callout.line_ends == ["OpenArrow"]
    assert not callout.border
    assert callout.text == "Note"

    assert arc.kind == "arc"
    assert arc.points[0] == pytest.approx([101, 401], abs=1e-6)
    assert arc.points[1] == pytest.approx([199, 499], abs=1e-6)
    assert (arc.start_angle, arc.end_angle) == pytest.approx((0.0, 90.0), abs=1e-6)
    assert arc.color.lower() == "#0000ff"

    assert arrow.kind == "arrow"
    assert arrow.points[0] == pytest.approx([100, 500], abs=1e-6)
    assert arrow.points[1] == pytest.approx([200, 450], abs=1e-6)
    assert arrow.line_ends == ["None", "ClosedArrow"]
    assert arrow.line_width == pytest.approx(1.5, abs=1e-6)


def test_viewport_scale():
    """Calibration from a page viewport: the first /X number format gives
    /C units of /U per PDF point (ISO 32000-1, 12.9, Table 263). At 144 dpi a
    point is 2 px, so 0.5 m/pt is 0.25 m/px."""
    doc = fitz.open()
    page = doc.new_page(width=600, height=600)
    doc.xref_set_key(page.xref, "VP", (
        "[<< /Type /Viewport /BBox [0 0 600 600] /Measure << /Type /Measure /Subtype /RL"
        " /R (1 pt = 0.5 m) /X [<< /Type /NumberFormat /U (m) /C 0.5 /D 100 >>]"
        " /D [<< /Type /NumberFormat /U (m) /C 1 /D 100 >>]"
        " /A [<< /Type /NumberFormat /U (sq m) /C 1 /D 100 >>] >> >>]"))
    scale = import_markups(doc, 144)[0].scale
    assert scale.unit == "m"
    assert scale.scale_factor == pytest.approx(0.25, rel=1e-9)
