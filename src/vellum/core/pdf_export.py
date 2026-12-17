"""Write Vellum objects into a PDF as native, editable annotations.

This is how Vellum saves: the markups live in the PDF itself, with no
separate file beside it.

Every object becomes a standard PDF markup (Line, PolyLine, Polygon, Circle,
Square, FreeText, Ink, Stamp) that Bluebeam Revu, Acrobat and other editors
can select, move, restyle and delete. Plain markups use the intents and keys
Bluebeam Revu writes for its own (arrows /LineArrow, arcs /CircleArc with
/Angle1 /Angle2, images /SquareImage with /Image, callouts /FreeTextCallout
with /CL). Measurement objects also carry the PDF measurement dictionary
(/Measure, /IT ...Dimension), and each page carries its calibration as a
viewport (/VP), so editors that understand PDF measurements see calibrated
values.

Appearance: each annotation gets an appearance stream drawn here, in image
pixels exactly as the viewer paints it at 100 % zoom (labels included), with
the real fonts embedded. A PDF viewer shows that appearance until the markup
is edited, at which point the editor regenerates it from the standard keys.

Round trip: each annotation's /NM is its object's uid and its full
definition is stored as JSON under the private key /Vellum, with a
signature of its standard keys so pdf_import can tell whether another
editor has changed it since; the page's scale and origin are stored the
same way on the page. Derived markups (merged contour rings, summed risk
contour lines, the legend) are
tagged so the importer rebuilds them from their source objects instead of
reading them back. Markups the source PDF already had that Vellum imported
are removed first, so they are not written twice.

Coordinates: objects are stored in image pixels of the page rendered at
`dpi`, as displayed (rotated, cropped). 1 px = 72 / dpi pt.
"""
import base64
import getpass
import json
import math
import os
import re
import tempfile
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

import fitz

from . import calibration, contours, legend, risk
from .fonts import FontResolver
from .models import MARKUP_NAMES, POINT_CONTOUR_KINDS, DiagramObject, Point, ScaleInfo, callout_leader, is_svg
from .pdf_import import FORMAT_VERSION, PRIVATE_KEY, PageCoords, signature, strip_markups

VIEWPORT_NAME = "Vellum"

# Qt dash patterns, in units of the pen width.
_DASHES = {
    "dashed":  (4, 2),
    "dotted":  (1, 2),
    "dashdot": (4, 2, 1, 2),
}

# Subjects of measurement markups. Plain markups take MARKUP_NAMES.
_SUBJECTS = {
    "point":    "Point",
    "distance": "Length Measurement",
    "angle":    "Angle Measurement",
    "polygon":  "Area Measurement",
    "polyline": "Polylength Measurement",
    "ellipse":  "Ellipse",
    "textbox":  "Text Box",
    "polyline_contour": "Contour Source",
    "point_contour":    "Contour Source",
    "polyline_risk_contour": "Risk Contour Source",
    "point_risk_contour":    "Risk Contour Source",
}

_DEFAULT_LINE_WIDTH = 2.0   # px, as the viewer
_POINT_R = 5.0              # px, point marker radius
_CONTOUR_POINT_R = 4.0      # px, point-contour skeleton marker radius
_TEXT_PAD = (4.0, 2.0)      # px, text box inner padding (x, y)

# Arrowhead proportions as Bluebeam Revu draws them, measured from its
# appearance streams: barbs 9 line widths long at 30 degrees either side
# of the line (a 0.5 pt arrow has 4.5 pt barbs, a 1 pt callout leader 9 pt).
ARROW_LENGTH_PER_WIDTH = 9.0
ARROW_HALF_ANGLE_DEG = 30.0

# Base-14 font names: PDF viewers have these built in, so a text box set in
# one needs no font file and gets no "not found" warning.
_BASE14 = {"helvetica", "helv", "times", "times-roman", "courier"}

# Segments per full turn when an arc's appearance is drawn as a polyline.
_ARC_STEPS = 180


@dataclass
class PageMarkup:
    """Everything Vellum holds for one page."""
    index: int
    objects: List[DiagramObject]
    scale: ScaleInfo
    origin: Point
    origin_world: Tuple[float, float] = (0.0, 0.0)
    # The page's two legends (core.legend); legend_visible shows or hides
    # both at once.
    legends: Dict[str, legend.LegendSettings] = field(default_factory=legend.default_legends)
    legend_visible: bool = True
    # Anticlockwise angle from the page's x axis to the world x axis
    # (calibration.img_to_world).
    rotation_deg: float = 0.0
    # A calibration check: {"image": [x, y], "world": [X, Y]}, or empty.
    check_point: dict = field(default_factory=dict)
    # How the page's summed risk contour lines are drawn: stroke width (image
    # px) and decade colours (risk.decade_color); the document's, written on
    # each page. No colours: ExportStyle.risk_ramp.
    risk_line_width: float = contours.DEFAULT_CONTOUR_WIDTH
    risk_ramp: Tuple[str, ...] = ()


@dataclass
class ExportStyle:
    """Colours and fonts that the viewer takes from the theme."""
    kind_colors: Dict[str, str]
    contour_color: str
    guide_color: str
    text_color: str
    label_family: str
    label_px: float
    legend_ink: str = "#1F2937"
    legend_bg: str = "#FFFFFF"
    legend_border: str = "#D6D3D1"
    # Risk contour colours by decade (risk.decade_color); empty uses
    # contour_color for every decade.
    risk_ramp: Tuple[str, ...] = ()


@dataclass
class ExportReport:
    annotations: int = 0
    pages: int = 0
    warnings: List[str] = field(default_factory=list)


def _rgb(hex_color: str) -> Tuple[float, float, float]:
    c = hex_color.lstrip("#")
    if len(c) == 8:     # #AARRGGBB as Qt writes it
        c = c[2:]
    try:
        return tuple(int(c[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    except ValueError:
        return (0.0, 0.0, 0.0)


def arrowhead(tip: Tuple[float, float], tail: Tuple[float, float], width: float
              ) -> Tuple[Tuple[float, float], Tuple[float, float]]:
    """The two barb ends of an arrowhead at `tip` on the line from `tail`,
    for a line `width` thick (ARROW_LENGTH_PER_WIDTH, ARROW_HALF_ANGLE_DEG)."""
    dx, dy = tail[0] - tip[0], tail[1] - tip[1]
    d = math.hypot(dx, dy) or 1.0
    ux, uy = dx / d, dy / d
    length = ARROW_LENGTH_PER_WIDTH * max(width, 0.5)
    a = math.radians(ARROW_HALF_ANGLE_DEG)
    ca, sa = math.cos(a), math.sin(a)
    left = (tip[0] + length * (ux * ca - uy * sa), tip[1] + length * (ux * sa + uy * ca))
    right = (tip[0] + length * (ux * ca + uy * sa), tip[1] + length * (-ux * sa + uy * ca))
    return left, right


def arc_points(box: Tuple[float, float, float, float], start_deg: float, end_deg: float,
               steps_per_turn: int = _ARC_STEPS) -> List[Tuple[float, float]]:
    """Points along the arc of the ellipse in `box` (x0, y0, x1, y1, screen
    axes, y down) from `start_deg` counter-clockwise (as seen) to `end_deg`."""
    x0, y0, x1, y1 = box
    cx, cy, rx, ry = (x0 + x1) / 2, (y0 + y1) / 2, abs(x1 - x0) / 2, abs(y1 - y0) / 2
    span = (end_deg - start_deg) % 360.0 or 360.0
    n = max(2, math.ceil(span / 360.0 * steps_per_turn))
    out = []
    for i in range(n + 1):
        t = math.radians(start_deg + span * i / n)
        out.append((cx + rx * math.cos(t), cy - ry * math.sin(t)))
    return out


def _pdf_num(v: float) -> str:
    return f"{v:.4f}".rstrip("0").rstrip(".") or "0"


def _pdf_array(values) -> str:
    return "[" + " ".join(_pdf_num(v) for v in values) + "]"


def _css_escape(family: str) -> str:
    return family.replace("\\", "\\\\").replace("'", "\\'")


def _html_escape(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


# ---------------------------------------------------------------------------
# Measurement dictionary
# ---------------------------------------------------------------------------

def _number_format(unit: str, factor: float, precision: int = 100) -> str:
    return (f"<</Type/NumberFormat/U {fitz.get_pdf_str(unit)}/C {factor:.10g}"
            f"/D {precision}/F/D/FD true/RD(.)/RT()/SS( )/PS( )>>")


def measure_dict(scale: ScaleInfo, dpi: float, origin_pdf: Optional[Tuple[float, float]] = None) -> str:
    """A rectilinear /Measure dictionary: `X` converts PDF points to the
    calibrated unit; distance, area and angle formats apply to that result."""
    units_per_pt = scale.scale_factor * dpi / 72.0
    ratio = f"1 in = {units_per_pt * 72.0:.6g} {scale.unit}"
    parts = [
        "<</Type/Measure/Subtype/RL",
        f"/R {fitz.get_pdf_str(ratio)}",
        f"/X[{_number_format(scale.unit, units_per_pt)}]",
        f"/D[{_number_format(scale.unit, 1)}]",
        f"/A[{_number_format('sq ' + scale.unit, 1)}]",
        f"/T[{_number_format(chr(176), 1, 10)}]",
    ]
    if origin_pdf is not None:
        parts.append(f"/O{_pdf_array(origin_pdf)}")
    parts.append(">>")
    return "".join(parts)


# ---------------------------------------------------------------------------
# Scratch drawing: one scratch page per appearance, in image pixels
# ---------------------------------------------------------------------------

class _Canvas:
    """Draws on a scratch page whose units are image pixels. `origin` is the
    image-pixel point that maps to the scratch page's top-left corner."""

    def __init__(self, page: fitz.Page, origin: fitz.Point, fonts: "_Fonts"):
        self.page = page
        self.ox, self.oy = origin.x, origin.y
        self.fonts = fonts

    def _p(self, x: float, y: float) -> fitz.Point:
        return fitz.Point(x - self.ox, y - self.oy)

    def _finish(self, shape, color, width, style, fill=None, fill_opacity=1.0, close=False,
                opacity=1.0):
        dash = _DASHES.get(style)
        dashes = None
        if dash and color is not None:
            dashes = _pdf_array([d * width for d in dash]) + " 0"
        shape.finish(
            color=_rgb(color) if color else None,
            fill=_rgb(fill) if fill else None,
            width=width,
            dashes=dashes,
            closePath=close,
            fill_opacity=fill_opacity,
            stroke_opacity=opacity,
            # The PDF defaults, butt caps and mitre joins (ISO 32000-1,
            # 8.4.1, Table 52), as Bluebeam Revu draws its markups and as
            # the viewer's pens are set to match.
            lineCap=0,
            lineJoin=0,
        )
        shape.commit()

    def polyline(self, pts, color, width, style="solid", closed=False, fill=None, fill_opacity=1.0,
                 opacity=1.0):
        shape = self.page.new_shape()
        shape.draw_polyline([self._p(x, y) for x, y in pts])
        self._finish(shape, color, width, style, fill, fill_opacity, close=closed, opacity=opacity)

    def ellipse(self, rect: fitz.Rect, color, width, style="solid", fill=None, fill_opacity=1.0,
                opacity=1.0):
        shape = self.page.new_shape()
        shape.draw_oval(fitz.Rect(self._p(rect.x0, rect.y0), self._p(rect.x1, rect.y1)))
        self._finish(shape, color, width, style, fill, fill_opacity, opacity=opacity)

    def rect(self, rect: fitz.Rect, color, width, style="solid", fill=None, fill_opacity=1.0,
             opacity=1.0):
        shape = self.page.new_shape()
        shape.draw_rect(fitz.Rect(self._p(rect.x0, rect.y0), self._p(rect.x1, rect.y1)))
        self._finish(shape, color, width, style, fill, fill_opacity, opacity=opacity)

    def line_end(self, kind: str, tip, tail, color, width, opacity=1.0, fill=None):
        """An open or closed arrowhead at `tip`, Bluebeam's proportions."""
        if kind not in ("OpenArrow", "ClosedArrow"):
            return
        left, right = arrowhead(tip, tail, width)
        pts = [left, tip, right]
        if kind == "OpenArrow":
            self.polyline(pts, color, width, opacity=opacity)
        else:
            self.polyline(pts, color, width, closed=True, fill=fill or color,
                          fill_opacity=opacity, opacity=opacity)

    def image(self, rect: fitz.Rect, data: bytes, opacity: float = 1.0):
        target = fitz.Rect(self._p(rect.x0, rect.y0), self._p(rect.x1, rect.y1))
        if is_svg(data):
            # MuPDF converts the SVG to PDF drawing operators, placed as a
            # form XObject, so the picture stays vector at any zoom.
            svg = fitz.open(stream=data, filetype="svg")
            vector = fitz.open("pdf", svg.convert_to_pdf())
            self.page.show_pdf_page(target, vector, 0, keep_proportion=False)
        else:
            self.page.insert_image(target, stream=data, keep_proportion=False)
        if opacity < 1.0:
            # insert_image and show_pdf_page take no opacity, so a graphics state setting it
            # (/ca, non-stroking alpha, is the one an image is painted with:
            # ISO 32000-1, 11.6.4.4) goes ahead of the drawing. The opacity
            # then sits in the appearance stream, as the other shapes' does,
            # not only in the annotation's /CA, which some viewers ignore.
            doc, alpha = self.page.parent, _pdf_num(opacity)
            # insert_image leaves /Resources as an indirect object, and
            # xref_set_key cannot follow a key path through a reference.
            kind, val = doc.xref_get_key(self.page.xref, "Resources")
            res, path = ((int(val.split()[0]), "ExtGState/VellumAlpha") if kind == "xref"
                         else (self.page.xref, "Resources/ExtGState/VellumAlpha"))
            doc.xref_set_key(res, path, f"<</CA {alpha}/ca {alpha}>>")
            first = self.page.get_contents()[0]
            doc.update_stream(first, b"/VellumAlpha gs\n" + doc.xref_stream(first))

    def disk(self, cx: float, cy: float, r: float, fill: str):
        shape = self.page.new_shape()
        shape.draw_circle(self._p(cx, cy), r)
        shape.finish(color=None, fill=_rgb(fill), width=0)
        shape.commit()

    def text(self, x: float, y: float, text: str, color: str, size: float,
             family: str, bold: bool = False):
        """Single line of text, (x, y) on the baseline."""
        font = self.fonts.font(family, bold, False)
        tw = fitz.TextWriter(self.page.rect)
        tw.append(self._p(x, y), text, font=font, fontsize=size)
        tw.write_text(self.page, color=_rgb(color))


class _Fonts:
    """fitz.Font objects and @font-face rules, resolved through FontResolver."""

    def __init__(self, resolver: FontResolver, report: ExportReport):
        self.resolver = resolver
        self.report = report
        self._fonts: Dict[tuple, fitz.Font] = {}
        self._warned: set = set()

    def path(self, family: str, bold: bool, italic: bool) -> Optional[str]:
        if family.lower() in _BASE14:
            return None
        path = self.resolver.find(family, bold, italic) if family else None
        if path is None and family and family not in self._warned:
            self._warned.add(family)
            self.report.warnings.append(
                f"Font '{family}' was not found; text using it falls back to Helvetica.")
        return path

    def font(self, family: str, bold: bool, italic: bool) -> fitz.Font:
        key = (family, bold, italic)
        if key not in self._fonts:
            path = self.path(family, bold, italic)
            if path:
                self._fonts[key] = fitz.Font(fontfile=path)
            else:
                base = {(False, False): "helv", (True, False): "hebo",
                        (False, True): "heit", (True, True): "hebi"}[(bold, italic)]
                self._fonts[key] = fitz.Font(base)
        return self._fonts[key]

    def text_width(self, text: str, size: float, family: str, bold: bool = False) -> float:
        return self.font(family, bold, False).text_length(text, fontsize=size)

    def line_metrics(self, size: float, family: str, bold: bool = False) -> Tuple[float, float]:
        """(ascent, descent) in px, descent positive below the baseline."""
        f = self.font(family, bold, False)
        return f.ascender * size, -f.descender * size


# ---------------------------------------------------------------------------
# Exporter
# ---------------------------------------------------------------------------

def _foreign_viewports(doc: fitz.Document, page: fitz.Page) -> List[str]:
    """The page's viewports (/VP) other than Vellum's own: another tool's
    calibrations, which are kept."""
    kind, val = doc.xref_get_key(page.xref, "VP")
    if kind != "array":
        return []
    return [item for item in _PageWriter._split_array(val)
            if f"/Name {fitz.get_pdf_str(VIEWPORT_NAME)}" not in item
            and f"/Name({VIEWPORT_NAME})" not in item]


def _remove_vellum_viewport(doc: fitz.Document, page: fitz.Page) -> None:
    kept = _foreign_viewports(doc, page)
    doc.xref_set_key(page.xref, "VP", "[" + "".join(kept) + "]" if kept else "null")


def _clear_page_data(doc: fitz.Document, page: fitz.Page) -> None:
    """Remove what an earlier save wrote on a page that now holds nothing:
    its scale, origin and legend settings, and its calibration."""
    doc.xref_set_key(page.xref, PRIVATE_KEY, "null")
    _remove_vellum_viewport(doc, page)


class _PageWriter:
    """Writes one page's markups."""

    def __init__(self, exp: "_Exporter", page: fitz.Page, markup: PageMarkup):
        self.exp = exp
        self.doc = exp.doc
        self.page = page
        self.m = markup
        self.k = 72.0 / exp.dpi                 # image px -> pt
        self.rot = page.rotation
        self.derot = page.derotation_matrix
        self._probe_pdf_offset()
        self.coords = PageCoords(page, exp.dpi)
        self.calibrated = markup.scale.is_calibrated
        self.measure = None
        if self.calibrated:
            o = self.to_pdf(markup.origin.x, markup.origin.y)
            self.measure = measure_dict(markup.scale, exp.dpi, o)

    # -- coordinates -------------------------------------------------------

    def _probe_pdf_offset(self):
        """PyMuPDF annotation coordinates are unrotated, top-left based and
        relative to the crop box; PDF user space is bottom-left based. A line
        annotation stores its exact end points (/L) in user space, so a probe
        line gives the offset between the two without relying on how the page
        boxes happen to be written."""
        probe = self.page.add_line_annot((0, 0), (0, 10))
        vals = [float(v) for v in self.doc.xref_get_key(probe.xref, "L")[1].strip("[]").split()]
        self.page.delete_annot(probe)
        self.ax, self.by = vals[0], vals[1]

    def unrot(self, x: float, y: float) -> fitz.Point:
        """Image px -> PyMuPDF (unrotated) page coordinates."""
        return fitz.Point(x * self.k, y * self.k) * self.derot

    def unrot_rect(self, r: fitz.Rect) -> fitz.Rect:
        a, b = self.unrot(r.x0, r.y0), self.unrot(r.x1, r.y1)
        return fitz.Rect(a, b).normalize()

    def to_pdf(self, x: float, y: float) -> Tuple[float, float]:
        u = self.unrot(x, y)
        return (u.x + self.ax, self.by - u.y)

    def pdf_rect(self, r: fitz.Rect) -> Tuple[float, float, float, float]:
        u = self.unrot_rect(r)
        return (u.x0 + self.ax, self.by - u.y1, u.x1 + self.ax, self.by - u.y0)

    def world(self, x: float, y: float) -> Tuple[float, float]:
        m = self.m
        return calibration.img_to_world((x, y), (m.origin.x, m.origin.y), m.origin_world,
                                        m.scale.scale_factor, m.rotation_deg)

    # -- page-level --------------------------------------------------------

    def write_page_data(self):
        doc, page = self.doc, self.page
        data = {
            "version": FORMAT_VERSION,
            "dpi": self.exp.dpi,
            "scale_info": self.m.scale.to_dict(),
            "origin": self.m.origin.to_dict(),
            "origin_world": list(self.m.origin_world),
            "rotation_deg": self.m.rotation_deg,
            "check_point": self.m.check_point,
            "legends": legend.legends_to_dict(self.m.legends),
            "legend_visible": self.m.legend_visible,
            "risk_line_width": self.m.risk_line_width,
            "risk_ramp": list(self.m.risk_ramp),
        }
        doc.xref_set_key(page.xref, PRIVATE_KEY, fitz.get_pdf_str(json.dumps(data)))
        if not self.calibrated:
            # A scale reset since the last save must not survive in the
            # viewport that save wrote.
            _remove_vellum_viewport(doc, page)
            return
        full = page.rect * self.derot
        bbox = (full.x0 + self.ax, self.by - full.y1, full.x1 + self.ax, self.by - full.y0)
        vp = (f"<</Type/Viewport/BBox{_pdf_array(bbox)}"
              f"/Name {fitz.get_pdf_str(VIEWPORT_NAME)}/Measure {self.measure}>>")
        # Ours goes last, so it wins where it overlaps another tool's.
        kept = _foreign_viewports(doc, page)
        doc.xref_set_key(page.xref, "VP", "[" + "".join(kept) + vp + "]")

    @staticmethod
    def _split_array(text: str) -> List[str]:
        """Top-level `<<...>>` / `n 0 R` items of a PDF array's source text."""
        body = text.strip()[1:-1]
        items, depth, start, i = [], 0, None, 0
        while i < len(body):
            if body.startswith("<<", i):
                if depth == 0:
                    start = i
                depth += 1
                i += 2
                continue
            if body.startswith(">>", i):
                depth -= 1
                i += 2
                if depth == 0 and start is not None:
                    items.append(body[start:i])
                    start = None
                continue
            i += 1
        refs = body
        for it in items:
            refs = refs.replace(it, " ")
        toks = refs.split()
        for j in range(len(toks) - 2):
            if toks[j + 2] == "R":
                items.append(" ".join(toks[j:j + 3]))
        return items

    # -- annotation plumbing -----------------------------------------------

    def _common(self, annot, obj: Optional[DiagramObject], subject: str,
                contents: str, private: dict, measured: bool = False,
                intent: Optional[str] = None):
        doc = self.doc
        annot.set_info(title=self.exp.author, subject=subject, content=contents)
        if obj is not None:
            doc.xref_set_key(annot.xref, "NM", fitz.get_pdf_str(obj.uid))
            if obj.opacity < 1.0:
                doc.xref_set_key(annot.xref, "CA", _pdf_num(obj.opacity))
            if obj.hidden:
                # Annotation flag bit 2, Hidden (ISO 32000-1, 12.5.3, Table 165).
                annot.set_flags(annot.flags | fitz.PDF_ANNOT_IS_HIDDEN)
            if obj.locked:
                # Annotation flag bit 8, Locked (ISO 32000-1, 12.5.3, Table 165).
                annot.set_flags(annot.flags | fitz.PDF_ANNOT_IS_LOCKED)
        doc.xref_set_key(annot.xref, PRIVATE_KEY, fitz.get_pdf_str(json.dumps(private)))
        # Sealed with a signature once the appearance has set /Rect.
        self.exp.private.append((annot.xref, private))
        if measured and self.calibrated:
            if intent:
                doc.xref_set_key(annot.xref, "IT", f"/{intent}")
            doc.xref_set_key(annot.xref, "Measure", self.measure)

    @staticmethod
    def _subject(obj: DiagramObject) -> str:
        if obj.name:
            return obj.name
        if not obj.is_measurement and obj.kind in MARKUP_NAMES:
            return MARKUP_NAMES[obj.kind]
        return _SUBJECTS[obj.kind]

    @staticmethod
    def _contents(obj: DiagramObject) -> str:
        if obj.is_measurement:
            return obj._measure_inline() or obj.name
        return obj.comment or obj.name

    def _fill(self, obj: DiagramObject, color: str) -> Tuple[Optional[str], float]:
        """(fill colour, fill opacity) of a closed shape: its own fill if it
        has one, else the viewer's tint for an area measurement (stroke
        colour at alpha 40/255), else none."""
        if obj.fill_color:
            return obj.fill_color, obj.fill_opacity
        if obj.kind == "polygon" and obj.is_measurement:
            return color, 40 / 255
        return None, 0.0

    def _set_fill(self, annot, obj: DiagramObject):
        """/C, and /IC for an own fill with Bluebeam's /FillOpacity when it
        is not opaque. The measurement tint stays in the appearance only:
        /IC has no opacity of its own, and an editor redrawing it would
        paint it solid."""
        if obj.fill_color:
            annot.set_colors(stroke=_rgb(self._color(obj)), fill=_rgb(obj.fill_color))
            if obj.fill_opacity < 1.0:
                self.doc.xref_set_key(annot.xref, "FillOpacity", _pdf_num(obj.fill_opacity))
        else:
            annot.set_colors(stroke=_rgb(self._color(obj)))

    def _border(self, annot, obj: DiagramObject, width_px: float):
        w = width_px * self.k
        dash = _DASHES.get(obj.line_style)
        annot.set_border(width=w, dashes=[d * w for d in dash] if dash else None)
        self._dash_style(annot, obj)

    def _dash_style(self, annot, obj: DiagramObject):
        """Mark a dashed border as such (/S /D): the dash array alone is
        ignored by editors when they redraw the markup."""
        if obj.line_style in _DASHES:
            self.doc.xref_set_key(annot.xref, "BS/S", "/D")

    def _appearance(self, annot, vrect: fitz.Rect, draw: Callable[[_Canvas], None],
                    inner: Optional[fitz.Rect] = None, post: Optional[Callable[[int], None]] = None):
        """Replace `annot`'s appearance with `draw`'s output over `vrect`
        (image px), and size the annotation to it. `inner`, for Circle /
        Square / FreeText, is the shape's own box, recorded as /RD so an
        editor regenerating the appearance draws the shape where it was.
        `post` runs with the appearance stream's xref once it exists."""
        exp = self.exp
        vrect = fitz.Rect(vrect)
        vrect.x0, vrect.y0 = math.floor(vrect.x0), math.floor(vrect.y0)
        vrect.x1, vrect.y1 = math.ceil(vrect.x1), math.ceil(vrect.y1)

        scratch = exp.scratch.new_page(width=max(vrect.width, 1), height=max(vrect.height, 1))
        draw(_Canvas(scratch, vrect.tl, exp.fonts))

        outer = self.pdf_rect(vrect)
        rd = None
        if inner is not None:
            i = self.pdf_rect(inner)
            # In rectangle order, [left bottom right top]: see
            # pdf_import._inner_rect for why not the order the standard lists.
            rd = tuple(max(0.0, v) for v in
                       (i[0] - outer[0], i[1] - outer[1], outer[2] - i[2], outer[3] - i[3]))
        # The appearance stream is built later, in one batch: adding pages to
        # the document invalidates the Page handles still being written to.
        exp.jobs.append((annot.xref, scratch.number, self.unrot_rect(vrect), self.rot, outer, rd,
                         post))
        self.exp.report.annotations += 1

    # -- labels --------------------------------------------------------------

    def _text_block_rect(self, x: float, y: float, lines: List[str]) -> fitz.Rect:
        st = self.exp.style
        asc, desc = self.exp.fonts.line_metrics(st.label_px, st.label_family)
        line_h = asc + desc
        w = max(self.exp.fonts.text_width(t, st.label_px, st.label_family) for t in lines)
        return fitz.Rect(x, y - asc, x + w, y + desc + line_h * (len(lines) - 1))

    def _draw_text_block(self, c: _Canvas, x: float, y: float, lines: List[str], color: str):
        st = self.exp.style
        asc, desc = self.exp.fonts.line_metrics(st.label_px, st.label_family)
        for i, t in enumerate(lines):
            c.text(x, y + i * (asc + desc), t, color, st.label_px, st.label_family)

    # -- objects ---------------------------------------------------------------

    def _color(self, obj: DiagramObject) -> str:
        return obj.color or self.exp.style.kind_colors.get(obj.kind, self.exp.style.text_color)

    @staticmethod
    def _width(obj: DiagramObject) -> float:
        return obj.line_width if obj.line_width and obj.line_width > 0 else _DEFAULT_LINE_WIDTH

    @staticmethod
    def _bounds(pts) -> fitz.Rect:
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        return fitz.Rect(min(xs), min(ys), max(xs), max(ys))

    def write_object(self, idx: int, obj: DiagramObject):
        writer = {
            "point": self._point,
            "distance": self._distance,
            "angle": self._angle,
            "polygon": self._polygon,
            "polyline": self._polyline,
            "ellipse": self._ellipse,
            "textbox": self._textbox,
            "callout": self._callout,
            "arrow": self._arrow,
            "rectangle": self._rectangle,
            "arc": self._arc,
            "image": self._image,
            "polyline_contour": self._contour_source,
            "point_contour": self._contour_source,
            "polyline_risk_contour": self._contour_source,
            "point_risk_contour": self._contour_source,
        }.get(obj.kind)
        if writer is not None:
            writer(idx, obj)

    def _private(self, obj: DiagramObject) -> dict:
        d = obj.to_dict()
        # A raster image is in the PDF already, as the markup's /Image. An
        # SVG has no /Image to come back from, so its source stays here.
        if obj.kind != "image" or not is_svg(base64.b64decode(obj.image or "")):
            d["image"] = ""
        return {"version": FORMAT_VERSION, "object": d}

    def _stroked(self, idx, obj, annot, pts, closed, fallback, anchor, intent):
        """Shared tail for the vertex-based markups (line, polyline, polygon,
        angle): colours, border, keys and an appearance of stroke + label."""
        color, w = self._color(obj), self._width(obj)
        measured = obj.is_measurement
        fill, fill_alpha = self._fill(obj, color) if closed else (None, 0.0)
        self._set_fill(annot, obj)
        self._border(annot, obj, w)
        annot.update()
        lines = obj.label_lines(fallback)
        self._common(annot, obj, self._subject(obj), self._contents(obj), self._private(obj),
                     measured=measured, intent=intent)
        if measured and intent == "LineDimension" and self.calibrated:
            self.doc.xref_set_key(annot.xref, "Cap", "true")
            self.doc.xref_set_key(annot.xref, "CP", "/Top")
        vrect = self._bounds(pts) + (-w, -w, w, w)
        ax, ay = anchor
        if lines:
            vrect |= self._text_block_rect(ax, ay, lines)

        def draw(c: _Canvas):
            c.polyline(pts, color, w, obj.line_style, closed=closed,
                       fill=fill, fill_opacity=fill_alpha, opacity=obj.opacity)
            if lines:
                self._draw_text_block(c, ax, ay, lines, color)
        self._appearance(annot, vrect, draw)

    def _distance(self, idx, obj):
        if len(obj.points) < 2:
            return
        p0, p1 = obj.points[:2]
        annot = self.page.add_line_annot(self.unrot(*p0), self.unrot(*p1))
        mid = ((p0[0] + p1[0]) / 2 + 5, (p0[1] + p1[1]) / 2 - 5)
        self._stroked(idx, obj, annot, [p0, p1], False, "Line", mid, "LineDimension")

    def _polyline(self, idx, obj):
        if len(obj.points) < 2:
            return
        annot = self.page.add_polyline_annot([self.unrot(*p) for p in obj.points])
        mid = obj.points[len(obj.points) // 2]
        self._stroked(idx, obj, annot, obj.points, False, "Polyline",
                      (mid[0] + 5, mid[1] - 5), "PolyLineDimension")

    def _angle(self, idx, obj):
        if len(obj.points) < 3:
            return
        pts = obj.points[:3]
        annot = self.page.add_polyline_annot([self.unrot(*p) for p in pts])
        v = pts[1]
        self._stroked(idx, obj, annot, pts, False, "Angle", (v[0] + 5, v[1] - 5), None)

    def _polygon(self, idx, obj):
        if len(obj.points) < 3:
            return
        annot = self.page.add_polygon_annot([self.unrot(*p) for p in obj.points])
        cx = sum(p[0] for p in obj.points) / len(obj.points)
        cy = sum(p[1] for p in obj.points) / len(obj.points)
        self._stroked(idx, obj, annot, obj.points, True, "Polygon", (cx + 5, cy),
                      "PolygonDimension")

    def _ellipse(self, idx, obj):
        if len(obj.points) < 2:
            return
        box = fitz.Rect(fitz.Point(*obj.points[0]), fitz.Point(*obj.points[1])).normalize()
        color, w = self._color(obj), self._width(obj)
        measured = obj.is_measurement
        fill, fill_alpha = self._fill(obj, color)
        inner = box + (-w / 2, -w / 2, w / 2, w / 2)
        annot = self.page.add_circle_annot(self.unrot_rect(inner))
        self._set_fill(annot, obj)
        self._border(annot, obj, w)
        annot.update()
        self._common(annot, obj, self._subject(obj), self._contents(obj), self._private(obj),
                     measured=measured)
        lines = obj.label_lines("Ellipse")
        ax, ay = (box.x0 + box.x1) / 2 + 5, box.y0 - 5
        guide = self.exp.style.guide_color
        vrect = box + (-w, -w, w, w)
        if lines:
            vrect |= self._text_block_rect(ax, ay, lines)

        def draw(c: _Canvas):
            if measured:
                c.rect(box, guide, 1, "dashed")      # the viewer's thin bounding box
            c.ellipse(box, color, w, obj.line_style, fill=fill, fill_opacity=fill_alpha,
                      opacity=obj.opacity)
            if lines:
                self._draw_text_block(c, ax, ay, lines, color)
        self._appearance(annot, vrect, draw, inner=inner)

    def _arrow(self, idx, obj):
        if len(obj.points) < 2:
            return
        p0, p1 = (tuple(p) for p in obj.points[:2])
        color, w = self._color(obj), self._width(obj)
        ends = (list(obj.line_ends) + ["None", "None"])[:2]
        annot = self.page.add_line_annot(self.unrot(*p0), self.unrot(*p1))
        # A closed arrowhead is filled with /IC; Bluebeam fills it with the
        # line colour.
        annot.set_colors(stroke=_rgb(color), fill=_rgb(obj.fill_color or color))
        self._border(annot, obj, w)
        annot.update()
        self.doc.xref_set_key(annot.xref, "LE", "[" + " ".join(f"/{e}" for e in ends) + "]")
        self.doc.xref_set_key(annot.xref, "IT", "/LineArrow")
        self._common(annot, obj, self._subject(obj), self._contents(obj), self._private(obj))
        head = ARROW_LENGTH_PER_WIDTH * w
        vrect = self._bounds([p0, p1]) + (-head, -head, head, head)

        def draw(c: _Canvas):
            c.polyline([p0, p1], color, w, obj.line_style, opacity=obj.opacity)
            c.line_end(ends[0], p0, p1, color, w, obj.opacity, obj.fill_color or None)
            c.line_end(ends[1], p1, p0, color, w, obj.opacity, obj.fill_color or None)
        self._appearance(annot, vrect, draw)

    def _rectangle(self, idx, obj):
        if len(obj.points) < 2:
            return
        box = fitz.Rect(fitz.Point(*obj.points[0]), fitz.Point(*obj.points[1])).normalize()
        color, w = self._color(obj), self._width(obj)
        fill, fill_alpha = self._fill(obj, color)
        inner = box + (-w / 2, -w / 2, w / 2, w / 2)
        annot = self.page.add_rect_annot(self.unrot_rect(inner))
        self._set_fill(annot, obj)
        self._border(annot, obj, w)
        annot.update()
        self._common(annot, obj, self._subject(obj), self._contents(obj), self._private(obj))

        def draw(c: _Canvas):
            c.rect(box, color, w, obj.line_style, fill=fill, fill_opacity=fill_alpha,
                   opacity=obj.opacity)
        self._appearance(annot, inner, draw, inner=inner)

    def _arc(self, idx, obj):
        if len(obj.points) < 2:
            return
        box = fitz.Rect(fitz.Point(*obj.points[0]), fitz.Point(*obj.points[1])).normalize()
        color, w = self._color(obj), self._width(obj)
        inner = box + (-w / 2, -w / 2, w / 2, w / 2)
        annot = self.page.add_circle_annot(self.unrot_rect(inner))
        annot.set_colors(stroke=_rgb(color))
        self._border(annot, obj, w)
        annot.update()
        a1 = self.coords.user_angle(obj.start_angle)
        a2 = self.coords.user_angle(obj.end_angle)
        if self.coords.mirrored:
            a1, a2 = a2, a1
        self.doc.xref_set_key(annot.xref, "IT", "/CircleArc")
        self.doc.xref_set_key(annot.xref, "Angle1", _pdf_num(a1))
        self.doc.xref_set_key(annot.xref, "Angle2", _pdf_num(a2))
        self._common(annot, obj, self._subject(obj), self._contents(obj), self._private(obj))
        pts = arc_points((box.x0, box.y0, box.x1, box.y1), obj.start_angle, obj.end_angle)

        def draw(c: _Canvas):
            c.polyline(pts, color, w, obj.line_style, opacity=obj.opacity)
        self._appearance(annot, inner, draw, inner=inner)

    def _image(self, idx, obj):
        if len(obj.points) < 2 or not obj.image:
            return
        box = fitz.Rect(fitz.Point(*obj.points[0]), fitz.Point(*obj.points[1])).normalize()
        data = base64.b64decode(obj.image)
        color = self._color(obj)
        w = self._width(obj) if obj.border else 0.0
        # The border is centred on the picture's edge, as a rectangle's is.
        inner = box + (-w / 2, -w / 2, w / 2, w / 2)
        annot = self.page.add_rect_annot(self.unrot_rect(inner))
        annot.set_colors(stroke=_rgb(color))
        if obj.border:
            self._border(annot, obj, w)
        else:
            annot.set_border(width=0)
        annot.update()
        self.doc.xref_set_key(annot.xref, "IT", "/SquareImage")
        self._common(annot, obj, self._subject(obj), self._contents(obj), self._private(obj))
        annot_xref = annot.xref

        def link_image(ap_xref: int):
            # Bluebeam reads the picture from /Image, not from the appearance.
            # An SVG has no single image to point to (only, perhaps, a raster
            # embedded within it), so it goes by its appearance alone.
            if is_svg(data):
                return
            img = _find_image(self.doc, ap_xref)
            if img:
                self.doc.xref_set_key(annot_xref, "Image", f"{img} 0 R")

        def draw(c: _Canvas):
            c.image(box, data, obj.opacity)
            if obj.border:
                c.rect(box, color, w, obj.line_style, opacity=obj.opacity)
        self._appearance(annot, inner, draw, inner=inner, post=link_image)

    def _point(self, idx, obj):
        if not obj.points:
            return
        x, y = obj.points[0]
        color = self._color(obj)
        r = _POINT_R
        disk = fitz.Rect(x - r, y - r, x + r, y + r)
        annot = self.page.add_circle_annot(self.unrot_rect(disk))
        annot.set_colors(stroke=_rgb(color), fill=_rgb(color))
        annot.set_border(width=0)
        annot.update()
        wx, wy = self.world(x, y)
        coords = f"({wx:.2f}, {wy:.2f})"
        label = obj.name or f"P{idx + 1}"
        self._common(annot, obj, self._subject(obj), f"{label} {coords}",
                     self._private(obj))
        r1 = self._text_block_rect(x + 9, y - 7, [label])
        r2 = self._text_block_rect(x + 9, y + 6, [coords])
        vrect = disk | r1 | r2

        def draw(c: _Canvas):
            c.disk(x, y, r, color)
            self._draw_text_block(c, x + 9, y - 7, [label], color)
            self._draw_text_block(c, x + 9, y + 6, [coords], color)
        self._appearance(annot, vrect, draw, inner=disk)

    def _contour_source(self, idx, obj):
        """The defining polyline / point of a contour, drawn as the viewer's
        thin dashed guide. Its levels travel in the private data."""
        if not obj.points:
            return
        guide = self.exp.style.guide_color
        x0, y0 = obj.points[0]
        point = obj.kind in POINT_CONTOUR_KINDS
        if point:
            r = _CONTOUR_POINT_R
            shape_box = fitz.Rect(x0 - r, y0 - r, x0 + r, y0 + r)
            annot = self.page.add_circle_annot(self.unrot_rect(shape_box))
            annot.set_colors(stroke=_rgb(guide), fill=_rgb(guide))
            annot.set_border(width=0)
            inner = shape_box
        else:
            if len(obj.points) < 2:
                return
            annot = self.page.add_polyline_annot([self.unrot(*p) for p in obj.points])
            annot.set_colors(stroke=_rgb(guide))
            annot.set_border(width=self.k, dashes=[4 * self.k, 2 * self.k])
            shape_box = self._bounds(obj.points) + (-1, -1, 1, 1)
            inner = None
        annot.update()
        if obj.is_risk_contour and obj.spread:
            levels = ", ".join(f"{float(l.get('risk', 0)):.2E}/yr over the line, reach "
                               f"{float(l.get('distance', 0)):g} {obj.unit}" for l in obj.levels)
        elif obj.is_risk_contour:
            levels = ", ".join(f"{float(l.get('risk', 0)):.2E}/yr at {float(l.get('distance', 0)):g} {obj.unit}"
                               for l in obj.levels)
        else:
            levels = ", ".join(str(l.get("reference", "")) for l in obj.levels)
        self._common(annot, obj, obj.name or _SUBJECTS[obj.kind], levels, self._private(obj))
        vrect = fitz.Rect(shape_box)
        labelled = bool(obj.name) and obj.show_label
        if labelled:
            vrect |= self._text_block_rect(x0 + 7, y0 - 6, [obj.name])

        def draw(c: _Canvas):
            if point:
                c.disk(x0, y0, _CONTOUR_POINT_R, guide)
            else:
                c.polyline(obj.points, guide, 1, "dashed")
            if labelled:
                self._draw_text_block(c, x0 + 7, y0 - 6, [obj.name], guide)
        self._appearance(annot, vrect, draw, inner=inner)

    # -- text boxes -----------------------------------------------------------

    def _textbox(self, idx, obj):
        if len(obj.points) < 2:
            return
        box = fitz.Rect(fitz.Point(*obj.points[0]), fitz.Point(*obj.points[1])).normalize()
        annot, draw_box = self._free_text(obj, box)
        # No callout: PyMuPDF writes a default /CL that editors would draw.
        self.doc.xref_set_key(annot.xref, "CL", "null")
        self.doc.xref_set_key(annot.xref, "IT", "/FreeText")
        w = self._width(obj) if obj.border else 0.0
        vrect = box + (-w / 2, -w / 2, w / 2, w / 2)
        self._appearance(annot, vrect, draw_box, inner=vrect)

    def _callout(self, idx, obj):
        if len(obj.points) < 4:
            return
        box = fitz.Rect(fitz.Point(*obj.points[0]), fitz.Point(*obj.points[1])).normalize()
        tip, knee, end = callout_leader(obj.points)
        annot, draw_box = self._free_text(obj, box)
        color = self._color(obj)
        w = self._width(obj) if obj.border else 0.0
        # The leader keeps a visible stroke when the box has no border, as
        # Bluebeam draws it: border width 0, leader 1 pt.
        lw = self._width(obj) if obj.border else 1.0 / self.k
        tip_end = (list(obj.line_ends) or ["OpenArrow"])[0]
        leader = [tip, knee, end] if knee != end else [tip, end]
        self.doc.xref_set_key(annot.xref, "CL", _pdf_array(
            [v for p in leader for v in self.to_pdf(*p)]))
        self.doc.xref_set_key(annot.xref, "LE", f"/{tip_end}")
        self.doc.xref_set_key(annot.xref, "IT", "/FreeTextCallout")
        head = ARROW_LENGTH_PER_WIDTH * lw
        inner = box + (-w / 2, -w / 2, w / 2, w / 2)
        vrect = inner | (self._bounds(leader) + (-head, -head, head, head))

        def draw(c: _Canvas):
            draw_box(c)
            c.polyline(leader, color, lw, opacity=obj.opacity)
            c.line_end(tip_end, tuple(tip), tuple(leader[1]), color, lw, obj.opacity)
        self._appearance(annot, vrect, draw, inner=inner)

    def _free_text(self, obj: DiagramObject, box: fitz.Rect):
        """A FreeText markup for a text box or callout with its keys set, and
        a function drawing its box and text on an appearance canvas."""
        exp = self.exp
        border = self._color(obj)
        w = self._width(obj) if obj.border else 0.0
        text_color = obj.font_color or exp.style.text_color
        size_pt = obj.font_size if obj.font_size and obj.font_size > 0 else 12
        size_px = size_pt / self.k
        family = obj.font_family or exp.style.label_family
        align = {"left": 0, "center": 1, "right": 2}.get(obj.h_align, 0)
        dash = _DASHES.get(obj.line_style) if w else None

        annot = self.page.add_freetext_annot(
            self.unrot_rect(box), obj.text or " ",
            fontsize=size_pt, fontname="Helv",
            text_color=_rgb(text_color),
            fill_color=_rgb(obj.fill_color) if obj.fill_color else None,
            border_color=_rgb(border),
            border_width=w * self.k,
            dashes=[d * w * self.k for d in dash] if dash else None,
            align=align,
            rotate=self.rot,
            richtext=True,
            style=self._ds(family, size_pt, text_color, obj),
        )
        self._common(annot, obj, self._subject(obj), obj.text, self._private(obj))
        # After the contents: setting /Contents drops /RC.
        self.doc.xref_set_key(annot.xref, "RC", fitz.get_pdf_str(self._rc(obj, family, size_pt, text_color)))
        # Bluebeam Revu takes a free text's border colour from the colour in
        # /DA and its text colour from /DS and /RC, as its own files show.
        # TODO: verify Acrobat and PDF-XChange read the border colour the same way.
        r, g, b = _rgb(border)
        self.doc.xref_set_key(annot.xref, "DA", fitz.get_pdf_str(
            f"{_pdf_num(r)} {_pdf_num(g)} {_pdf_num(b)} rg /Helv {_pdf_num(size_pt)} Tf"))
        if obj.fill_color and obj.fill_opacity < 1.0:
            self.doc.xref_set_key(annot.xref, "FillOpacity", _pdf_num(obj.fill_opacity))
        self._dash_style(annot, obj)
        html, css, archive = self._html(obj, family, size_px, text_color)
        pad_x, pad_y = _TEXT_PAD
        text_rect = box + (pad_x, pad_y, -pad_x, -pad_y)

        def draw(c: _Canvas):
            if w or obj.fill_color:
                c.rect(box, border if w else None, w, obj.line_style,
                       fill=obj.fill_color or None, fill_opacity=obj.fill_opacity,
                       opacity=obj.opacity)
            if not obj.text:
                return
            local = fitz.Rect(c._p(text_rect.x0, text_rect.y0), c._p(text_rect.x1, text_rect.y1))
            used = self._html_height(html, css, archive, local.width)
            spare = local.height - used
            if obj.v_align == "middle":
                local.y0 += spare / 2
            elif obj.v_align == "bottom":
                local.y0 += spare
            # Overflowing text runs past the box and is clipped by the
            # appearance's bounding box, as the viewer clips it.
            local.y1 = max(local.y1, local.y0 + used + 1)
            c.page.insert_htmlbox(local, html, css=css, archive=archive, scale_low=1)
        return annot, draw

    def _font_face_css(self, family: str, bold: bool, italic: bool
                       ) -> Tuple[str, Optional[fitz.Archive]]:
        """An @font-face rule for the file that draws `family` in this style,
        plus an archive holding its folder; ("", None) if it doesn't resolve."""
        path = self.exp.fonts.path(family, bold, italic)
        if not path:
            return "", None
        folder, name = path.replace("\\", "/").rsplit("/", 1)
        rule = ("@font-face{font-family:PMFace;"
                f"font-weight:{'bold' if bold else 'normal'};"
                f"font-style:{'italic' if italic else 'normal'};"
                f"src:url('{name}');}}")
        return rule, fitz.Archive(folder)

    def _html(self, obj: DiagramObject, family: str, size_px: float, color: str):
        faces, archive = self._font_face_css(family, obj.bold, obj.italic)
        fam = "PMFace" if faces else "sans-serif"
        css = (faces +
               f"body{{font-family:{fam};font-size:{size_px:.3f}pt;color:{color};"
               f"font-weight:{'bold' if obj.bold else 'normal'};"
               f"font-style:{'italic' if obj.italic else 'normal'};"
               f"text-decoration:{'underline' if obj.underline else 'none'};"
               f"text-align:{obj.h_align or 'left'};line-height:normal;margin:0;}}"
               "p{margin:0;}")
        paras = "".join(f"<p>{_html_escape(line) or '&#160;'}</p>"
                        for line in obj.text.split("\n"))
        return f"<body>{paras}</body>", css, archive

    @staticmethod
    def _html_height(html: str, css: str, archive, width: float) -> float:
        story = fitz.Story(html, user_css=css, archive=archive)
        _, filled = story.place(fitz.Rect(0, 0, width, 1e6))
        return fitz.Rect(filled).y1

    # Rich text for editors that regenerate FreeText appearances (Bluebeam,
    # Acrobat): they lay the text out again from /RC with installed fonts.
    @staticmethod
    def _span_style(obj, family, size_pt, color) -> str:
        return (f"font-family:'{_css_escape(family)}';font-size:{size_pt:g}pt;color:{color};"
                f"font-weight:{'bold' if obj.bold else 'normal'};"
                f"font-style:{'italic' if obj.italic else 'normal'};"
                f"text-decoration:{'underline' if obj.underline else 'none'}")

    def _ds(self, family, size_pt, color, obj) -> str:
        # text-valign is Bluebeam's own property; other readers ignore it.
        return (self._span_style(obj, family, size_pt, color)
                + f";text-align:{obj.h_align or 'left'}"
                + f";text-valign:{obj.v_align or 'top'}")

    def _rc(self, obj, family, size_pt, color) -> str:
        span = self._span_style(obj, family, size_pt, color)
        paras = "".join(
            f'<p dir="ltr" style="text-align:{obj.h_align or "left"}">'
            f'<span style="{span}">{_html_escape(line)}</span></p>'
            for line in obj.text.split("\n"))
        return ('<?xml version="1.0"?>'
                '<body xmlns="http://www.w3.org/1999/xhtml" '
                'xmlns:xfa="http://www.xfa.org/schema/xfa-data/1.0/" '
                'xfa:APIVersion="Acrobat:11.0.0" xfa:spec="2.0.2" '
                f'style="{span}">{paras}</body>')

    # -- derived markups --------------------------------------------------------

    def contour_groups(self) -> list:
        """The merged contour levels, then the summed risk contour lines and
        their notes, as contours.build_contour_groups and
        risk.build_risk_groups give them but with "top" the index in the
        page's objects. Hidden contours take no part, as on the canvas."""
        idx = [i for i, o in enumerate(self.m.objects) if o.is_contour and not o.hidden]
        if not idx:
            return []
        objs = [self.m.objects[i] for i in idx]
        st = self.exp.style
        groups = contours.build_contour_groups(
            objs, self.m.scale.scale_factor, default_color=st.contour_color)
        groups += risk.build_risk_groups(
            objs, self.m.scale.scale_factor,
            self.m.risk_ramp or st.risk_ramp or (st.contour_color,), self.m.risk_line_width)
        for g in groups:
            g["top"] = idx[g["top"]]
        return groups

    def write_contour(self, g: dict):
        """One Ink markup for a merged contour level: every ring of its union
        as a stroke of a single editable markup."""
        rings = []
        for exterior, interiors in g["polygons"]:
            rings.append(exterior)
            rings.extend(interiors)
        rings = [r for r in rings if len(r) >= 2]
        if not rings:
            return
        color, w = g["color"], float(g.get("width", 2) or 2)
        annot = self.page.add_ink_annot([[tuple(self.unrot(x, y)) for x, y in r] for r in rings])
        annot.set_colors(stroke=_rgb(color))
        annot.set_border(width=w * self.k)
        annot.update()
        self._common(annot, None, "Contour", g["reference"],
                     {"version": FORMAT_VERSION, "derived": "contour",
                      "reference": g["reference"]})
        vrect = self._bounds([p for r in rings for p in r]) + (-w, -w, w, w)

        def draw(c: _Canvas):
            for r in rings:
                c.polyline(r, color, w)
        self._appearance(annot, vrect, draw)

    def write_legend(self, groups):
        """The page's two legends (core.legend), as the canvas draws them:
        the standard legend, and the risk contour legend apart from it, each
        where the user put it in the window, or stacked down the top right
        corner."""
        if not self.m.legend_visible:
            return
        st, fonts = self.exp.style, self.exp.fonts
        all_entries = legend.entries(groups, self.m.objects, st.kind_colors)
        boxes = []
        for key in legend.LEGEND_KEYS:
            settings = self.m.legends[key]
            shown = legend.arrange(all_entries[key], settings)
            if not settings.visible or not shown:
                continue
            px = settings.font_px or st.label_px
            asc, desc = fonts.line_metrics(px, st.label_family)
            title = settings.title
            w, h = legend.box_size(
                fonts.text_width(title, px, st.label_family, bold=True),
                [fonts.text_width(e["label"], px, st.label_family) for e in shown], asc + desc,
                px / st.label_px)
            boxes.append((key, w, h, settings.pos, title, shown, px))
        # Placed against the visual page, image px.
        corners = legend.place(self.page.rect.width / self.k, self.page.rect.height / self.k,
                               [(key, w, h, pos) for key, w, h, pos, *_ in boxes])
        for key, w, h, _, title, shown, px in boxes:
            x, y = corners[key]
            name, subject = (("VellumLegend", "Legend") if key == legend.STANDARD
                             else ("VellumRiskLegend", "Risk Legend"))
            self._legend_box(fitz.Rect(x, y, x + w, y + h), title, shown, px, name, subject)

    def _legend_box(self, rect: fitz.Rect, title: str, shown: list, px: float,
                    name: str, subject: str) -> None:
        """One legend: a box at `rect` with `title` and the entries `shown`,
        its text `px` high and the rest of it scaled to match."""
        st, fonts = self.exp.style, self.exp.fonts
        fam = st.label_family
        asc, desc = fonts.line_metrics(px, fam)
        tasc, _ = fonts.line_metrics(px, fam, bold=True)
        fh = asc + desc
        k = px / st.label_px
        pad, swatch_w = legend.PAD * k, legend.SWATCH_W * k
        line_h = fh + legend.ROW_EXTRA * k

        annot = self.page.add_stamp_annot(self.unrot_rect(rect), stamp=0)
        self.doc.xref_set_key(annot.xref, "Name", f"/{name}")
        self._common(annot, None, subject, "\n".join([title] + [e["label"] for e in shown]),
                     {"version": FORMAT_VERSION, "derived": "legend"})

        def draw(c: _Canvas):
            c.rect(rect, st.legend_border, 1, fill=st.legend_bg)
            cx, y = rect.x0 + pad, rect.y0
            c.text(cx, y + pad + tasc, title, st.legend_ink, px, fam, bold=True)
            for i, e in enumerate(shown, start=1):
                top = y + pad + line_h * i
                sw = max(k, min(e["width"] * k, fh))
                sy = top + fh / 2
                if e["swatch"] == "line":
                    c.polyline([(cx, sy), (cx + swatch_w, sy)], e["color"], sw, e["style"])
                elif e["swatch"] == "area":
                    box = fitz.Rect(cx, top + fh * 0.15, cx + swatch_w, top + fh * 0.85)
                    c.rect(box, e["color"], sw, e["style"], fill=e["fill"] or None,
                           fill_opacity=e["fill_opacity"])
                elif e["swatch"] == "marker":
                    c.disk(cx + swatch_w / 2, sy, fh * 0.3, e["color"])
                c.text(cx + swatch_w + legend.GAP * k, top + asc, e["label"],
                       st.legend_ink, px, fam)
        self._appearance(annot, rect + (-1, -1, 1, 1), draw, inner=rect)


class _Exporter:
    def __init__(self, doc: fitz.Document, dpi: float, style: ExportStyle,
                 resolver: FontResolver):
        self.doc = doc
        self.dpi = float(dpi)
        self.style = style
        self.report = ExportReport()
        self.fonts = _Fonts(resolver, self.report)
        self.scratch = fitz.open()
        # (annotation xref, scratch page number, unrotated rect, rotation,
        #  /Rect, /RD or None, post-build callback or None)
        self.jobs: List[tuple] = []
        # (annotation xref, private data) for every markup written
        self.private: List[Tuple[int, dict]] = []
        try:
            self.author = getpass.getuser()
        except Exception:
            self.author = "Vellum"

    def write(self, pages: List[PageMarkup]):
        given = {m.index for m in pages}
        for page in self.doc:
            if page.number not in given:
                _clear_page_data(self.doc, page)
        for m in pages:
            if not 0 <= m.index < len(self.doc):
                continue
            w = _PageWriter(self, self.doc[m.index], m)
            w.write_page_data()
            # Annotations stack in the order written, so each merged contour
            # goes in just before its topmost contour, as on the canvas.
            groups = w.contour_groups()
            for i, obj in enumerate(m.objects):
                for g in groups:
                    if g["top"] == i:
                        w.write_contour(g)
                w.write_object(i, obj)
            w.write_legend(groups)
            self.report.pages += 1
        self._build_appearances()
        self._seal()

    def _seal(self):
        """Record each markup's signature in its private data, now that its
        keys are final, so an import can tell if it was edited elsewhere."""
        for xref, private in self.private:
            private["sig"] = signature(self.doc, xref)
            self.doc.xref_set_key(xref, PRIVATE_KEY, fitz.get_pdf_str(json.dumps(private)))

    def _build_appearances(self):
        """Turn each scratch drawing into its annotation's appearance stream.
        A holder page sized like the annotation in unrotated space receives
        the drawing: show_pdf_page scales px -> pt, turns the drawing against
        the page rotation so it reads upright, and copies the fonts and other
        resources into the document. The holder's content and resources then
        become the annotation's form XObject."""
        doc = self.doc
        # Embed only the glyphs used. Done on the scratch document so the
        # source file's own fonts (which form fields may type with) are left
        # whole.
        if self.jobs:
            self.scratch.subset_fonts()
        first = len(doc)
        for xref, scratch_no, urect, rot, outer, rd, post in self.jobs:
            holder = doc.new_page(width=urect.width, height=urect.height)
            holder.show_pdf_page(holder.rect, self.scratch, scratch_no, rotate=rot)
            contents = holder.read_contents()
            kind, res = doc.xref_get_key(holder.xref, "Resources")
            res = res if kind in ("dict", "xref") else "<<>>"
            ap = doc.get_new_xref()
            doc.update_object(ap, (f"<</Type/XObject/Subtype/Form/BBox[0 0 {_pdf_num(urect.width)} "
                                   f"{_pdf_num(urect.height)}]/Matrix[1 0 0 1 0 0]/Resources {res}>>"))
            doc.update_stream(ap, contents)
            doc.xref_set_key(xref, "AP", f"<</N {ap} 0 R>>")
            doc.xref_set_key(xref, "Rect", _pdf_array(outer))
            if rd is not None:
                doc.xref_set_key(xref, "RD", _pdf_array(rd))
            if post is not None:
                post(ap)
        if len(doc) > first:
            doc.delete_pages(first, len(doc) - 1)


def _find_image(doc: fitz.Document, xref: int, depth: int = 0) -> Optional[int]:
    """The first image XObject reachable from form `xref`'s resources."""
    if depth > 4:
        return None
    kind, val = doc.xref_get_key(xref, "Resources/XObject")
    if kind != "dict":
        return None
    for ref in [int(t) for t in re.findall(r"(\d+)\s+0\s+R", val)]:
        if doc.xref_get_key(ref, "Subtype")[1] == "/Image":
            return ref
        found = _find_image(doc, ref, depth + 1)
        if found:
            return found
    return None


def export_pdf(source: bytes, out_path: str, pages: List[PageMarkup], dpi: float,
               style: ExportStyle, resolver: FontResolver) -> ExportReport:
    """Write the PDF `source` with `pages`' objects as native annotations to
    `out_path`, which may be the file `source` was read from.

    The file is written beside `out_path` under a temporary name and moved
    into place only once complete, so a save that fails part-way leaves the
    previous file as it was.
    """
    doc, report = _annotated(source, pages, dpi, style, resolver)
    try:
        fd, tmp = tempfile.mkstemp(suffix=".pdf", prefix=".vellum-",
                                   dir=os.path.dirname(os.path.abspath(out_path)))
        os.close(fd)
        try:
            # garbage=4 merges the identical font programs that every
            # appearance brings with it, so each font is stored once.
            doc.save(tmp, garbage=4, deflate=True)
            os.replace(tmp, out_path)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        return report
    finally:
        doc.close()


def export_pdf_bytes(source: bytes, pages: List[PageMarkup], dpi: float,
                     style: ExportStyle, resolver: FontResolver
                     ) -> Tuple[bytes, ExportReport]:
    """As `export_pdf`, but return the PDF instead of writing a file."""
    doc, report = _annotated(source, pages, dpi, style, resolver)
    try:
        return doc.tobytes(garbage=4, deflate=True), report
    finally:
        doc.close()


def _annotated(source: bytes, pages: List[PageMarkup], dpi: float,
               style: ExportStyle, resolver: FontResolver
               ) -> Tuple[fitz.Document, ExportReport]:
    """The PDF `source` with `pages`' objects written in as annotations.
    The caller closes the document."""
    doc = fitz.open("pdf", source)
    try:
        # The markups Vellum imported on opening are written again below
        # from the objects (moved, edited or deleted as they now are).
        strip_markups(doc)
        exp = _Exporter(doc, dpi, style, resolver)
        exp.write(pages)
    except Exception:
        doc.close()
        raise
    return doc, exp.report
