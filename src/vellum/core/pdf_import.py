"""Read PDF markups back into Vellum objects: the reverse of pdf_export.

Two sources:

- Vellum's own exports carry each object's full definition as JSON under the
  private key /Vellum, with a signature of the markup's standard keys taken
  when it was written. If the signature still matches, the object comes back
  exactly. If not, the markup was edited in another program: its geometry,
  text and stroke are read from the standard keys and everything else
  (name, contour levels, label settings) from the stored definition.
- Markups from other editors (Bluebeam Revu, Acrobat, PDF-XChange) are mapped
  onto Vellum kinds by subtype and intent (/IT).

Anything Vellum cannot represent faithfully stays in the PDF untouched - ink,
highlights, stamps, notes, clouds, line endings other than arrows, intents it
does not know, hidden markups. The viewer renders those as part of the page,
and the exporter leaves them where they are.

Coordinates: objects are in image pixels of the page rendered at `dpi`, as
displayed (rotated, cropped), exactly as pdf_export writes them.
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import fitz

from .legend import LegendSettings, default_legends, legends_from_dict
from .models import DiagramObject, MARKUP_NAMES, POINT_CONTOUR_KINDS, Point, ScaleInfo

PRIVATE_KEY = "Vellum"

_HEX_COLOR = re.compile(r"#[0-9A-Fa-f]{6}")

# Version of the private data under PRIVATE_KEY. 2 added page rotation and
# check point, ISO 8601 timestamps and one style per contour reference;
# version 1 data reads as version 2 with no rotation and no check point.
# 3 added risk contours spread along their line ("spread") and image
# borders; version 2 data reads as version 3 with nothing spread and no
# image border (a version 2 image held border = True but drew none).
FORMAT_VERSION = 3


class NewerFormatError(ValueError):
    """The PDF holds Vellum data from a newer version than this one reads."""

# Line endings Vellum draws. Any other ending (butt, circle, slash, ...)
# leaves the markup in the PDF as it is rather than lose its look.
ARROW_ENDS = ("None", "OpenArrow", "ClosedArrow")

# Intents (/IT) Vellum understands, per subtype. A markup with any other
# intent is a variant Vellum does not draw (a cloud, a dimension style it
# cannot show) and is left alone.
_KNOWN_INTENTS = {
    "Line": (None, "LineArrow", "LineDimension"),
    "PolyLine": (None, "PolyLineDimension"),
    "Polygon": (None, "PolygonDimension"),
    "Circle": (None, "CircleArc"),
    "Square": (None, "SquareImage"),
    "FreeText": (None, "FreeText", "FreeTextCallout", "FreeTextTypewriter"),
}

# Subjects editors give a markup by default. A subject outside this set was
# typed by someone, so it becomes the object's name.
_DEFAULT_SUBJECTS = set(MARKUP_NAMES.values()) | {
    "Point", "Length Measurement", "Angle Measurement", "Area Measurement",
    "Polylength Measurement", "Perimeter Measurement", "Text Box", "Typewriter",
    "Contour Source", "Risk Contour Source", "Callout", "Square", "Circle", "Text",
    "FreeText",
}

# Keys whose values make up a markup's signature (see `signature`).
_SIGNATURE_KEYS = ("L", "Vertices", "CL", "Rect", "RD", "C", "IC", "CA", "LE",
                   "Angle1", "Angle2")


@dataclass
class PageImport:
    """What a page's markups turned into."""
    objects: List[DiagramObject] = field(default_factory=list)
    scale: Optional[ScaleInfo] = None
    origin: Optional[Point] = None
    origin_world: Tuple[float, float] = (0.0, 0.0)
    legends: Dict[str, LegendSettings] = field(default_factory=default_legends)
    legend_visible: bool = True
    rotation_deg: float = 0.0
    check_point: dict = field(default_factory=dict)
    # The risk contour line width the page was saved with, image px; None
    # if it holds none (saved before it existed, or not by Vellum).
    risk_line_width: Optional[float] = None
    # Its risk contour decade colours, or None if it holds none or they are
    # not all #rrggbb colours.
    risk_ramp: Optional[List[str]] = None


# ---------------------------------------------------------------------------
# Reading raw keys
# ---------------------------------------------------------------------------

_NUMBER = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")


def _value(doc: fitz.Document, xref: int, key: str) -> Tuple[str, str]:
    return doc.xref_get_key(xref, key)


def _nums(doc: fitz.Document, xref: int, key: str) -> Optional[List[float]]:
    kind, val = _value(doc, xref, key)
    if kind in ("array", "int", "float", "real"):
        return [float(v) for v in _NUMBER.findall(val)]
    return None


def _num(doc: fitz.Document, xref: int, key: str, default: float) -> float:
    vals = _nums(doc, xref, key)
    return vals[0] if vals else default


def _name(doc: fitz.Document, xref: int, key: str) -> Optional[str]:
    kind, val = _value(doc, xref, key)
    return val.lstrip("/") if kind == "name" else None


def _string(doc: fitz.Document, xref: int, key: str) -> str:
    kind, val = _value(doc, xref, key)
    return val if kind == "string" else ""


def _hex(components: List[float]) -> str:
    """A PDF colour array (grey, RGB or CMYK, 0..1) as #rrggbb."""
    if len(components) == 1:
        r = g = b = components[0]
    elif len(components) == 3:
        r, g, b = components
    elif len(components) == 4:
        c, m, y, k = components
        r, g, b = (1 - c) * (1 - k), (1 - m) * (1 - k), (1 - y) * (1 - k)
    else:
        return ""
    return "#" + "".join(f"{round(max(0.0, min(1.0, v)) * 255):02x}" for v in (r, g, b))


def _color(doc: fitz.Document, xref: int, key: str) -> str:
    vals = _nums(doc, xref, key)
    return _hex(vals) if vals else ""


def _line_ends(doc: fitz.Document, xref: int) -> List[str]:
    kind, val = _value(doc, xref, "LE")
    if kind == "name":
        return [val.lstrip("/")]
    if kind == "array":
        return re.findall(r"/([^\s/\[\]<>()]+)", val)
    return []


def _border_width(doc: fitz.Document, xref: int) -> float:
    """Border width in points: /BS /W, else /Border's third entry, else the
    PDF default of 1 (ISO 32000-1, 12.5.4, Table 166)."""
    kind, val = _value(doc, xref, "BS/W")
    if kind in ("int", "float", "real"):
        return float(val)
    border = _nums(doc, xref, "Border")
    if border and len(border) >= 3:
        return border[2]
    return 1.0


def _line_style(doc: fitz.Document, xref: int, width_pt: float) -> str:
    if _name(doc, xref, "BS/S") != "D":
        return "solid"
    dash = _nums(doc, xref, "BS/D") or [3.0]
    if len(dash) >= 4:
        return "dashdot"
    # A dash no longer than the line is thick reads as a dot.
    return "dotted" if dash[0] <= 1.5 * max(width_pt, 0.1) else "dashed"


def _private(doc: fitz.Document, xref: int) -> Optional[dict]:
    kind, val = _value(doc, xref, PRIVATE_KEY)
    if kind != "string":
        return None
    try:
        data = json.loads(val)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def signature(doc: fitz.Document, xref: int) -> str:
    """A fingerprint of a markup's standard keys: geometry, colours, opacity,
    line endings, border width and text. Numbers are rounded to 0.01 pt so a
    program that rewrites the file with fewer decimals does not change it."""
    parts: Dict[str, object] = {}
    for key in _SIGNATURE_KEYS:
        kind, val = _value(doc, xref, key)
        if kind == "null":
            continue
        if kind in ("array", "int", "float", "real"):
            parts[key] = [round(float(v), 2) for v in _NUMBER.findall(val)]
        else:
            parts[key] = " ".join(val.split())
    parts["W"] = round(_border_width(doc, xref), 2)
    parts["Contents"] = _string(doc, xref, "Contents")
    blob = json.dumps(parts, sort_keys=True).encode("utf-8")
    return hashlib.sha1(blob).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------

def classify(doc: fitz.Document, annot: fitz.Annot) -> Optional[str]:
    """The Vellum kind `annot` imports as, "derived" for a markup Vellum
    rebuilds from other objects (merged contours, the legend), or None to
    leave it in the PDF."""
    xref = annot.xref
    private = _private(doc, xref)
    if private is not None:
        if private.get("derived"):
            return "derived"
        obj = private.get("object")
        if isinstance(obj, dict) and obj.get("kind"):
            return obj["kind"]
    if annot.flags & fitz.PDF_ANNOT_IS_HIDDEN:
        return None
    subtype = annot.type[1]
    intent = _name(doc, xref, "IT")
    if intent not in _KNOWN_INTENTS.get(subtype, ()):
        return None
    if _name(doc, xref, "BE/S") == "C":      # cloudy border
        return None
    ends = _line_ends(doc, xref)
    if any(e not in ARROW_ENDS for e in ends):
        return None
    if subtype == "Line":
        # Leader lines turn a line into a dimension Vellum does not draw.
        if _num(doc, xref, "LL", 0.0) or _num(doc, xref, "LLE", 0.0):
            return None
        return "arrow" if any(e != "None" for e in ends) else "distance"
    if subtype == "PolyLine":
        return None if any(e != "None" for e in ends) else "polyline"
    if subtype == "Polygon":
        return "polygon"
    if subtype == "Circle":
        return "arc" if intent == "CircleArc" else "ellipse"
    if subtype == "Square":
        if intent == "SquareImage":
            return "image" if _value(doc, xref, "Image")[0] == "xref" else None
        return "rectangle"
    if subtype == "FreeText":
        if intent == "FreeTextCallout" or _nums(doc, xref, "CL"):
            return "callout"
        return "textbox"
    return None


def strip_markups(doc: fitz.Document) -> int:
    """Delete every markup `import_markups` would take over, so the objects
    written in their place do not double up. Returns how many went."""
    removed = 0
    for page in doc:
        xrefs = [a.xref for a in page.annots() if classify(doc, a)]
        for xref in xrefs:
            page.delete_annot(page.load_annot(xref))
            removed += 1
    return removed


# ---------------------------------------------------------------------------
# Coordinates
# ---------------------------------------------------------------------------

class PageCoords:
    """PDF user space -> image pixels of the displayed page at `dpi`."""

    def __init__(self, page: fitz.Page, dpi: float):
        self.px_per_pt = dpi / 72.0
        s = self.px_per_pt
        self.m = page.transformation_matrix * page.rotation_matrix * fitz.Matrix(s, s)
        self.lin = fitz.Matrix(self.m.a, self.m.b, self.m.c, self.m.d, 0, 0)

    def point(self, x: float, y: float) -> List[float]:
        p = fitz.Point(x, y) * self.m
        return [p.x, p.y]

    def points(self, flat: List[float]) -> List[List[float]]:
        return [self.point(flat[i], flat[i + 1]) for i in range(0, len(flat) - 1, 2)]

    def box(self, x0: float, y0: float, x1: float, y1: float) -> List[List[float]]:
        """Opposite corners, top-left then bottom-right."""
        r = fitz.Rect(fitz.Point(x0, y0) * self.m, fitz.Point(x1, y1) * self.m).normalize()
        return [[r.x0, r.y0], [r.x1, r.y1]]

    def angle(self, degrees: float) -> float:
        """A direction in user space (counter-clockwise from +x, y up) as
        the same direction on screen (counter-clockwise as seen, y down)."""
        a = math.radians(degrees)
        v = fitz.Point(math.cos(a), math.sin(a)) * self.lin
        return math.degrees(math.atan2(-v.y, v.x)) % 360.0

    def user_angle(self, degrees: float) -> float:
        """The inverse of `angle`."""
        t = math.radians(degrees)
        v = fitz.Point(math.cos(t), -math.sin(t)) * ~self.lin
        return math.degrees(math.atan2(v.y, v.x)) % 360.0

    @property
    def mirrored(self) -> bool:
        """True if counter-clockwise in user space reads clockwise on screen,
        so an arc's two ends swap places between the two."""
        return self.lin.a * self.lin.d - self.lin.b * self.lin.c > 0


def _inner_rect(doc: fitz.Document, xref: int, inset_pt: float = 0.0
                ) -> Optional[Tuple[float, float, float, float]]:
    """/Rect less /RD (the shape's own box, ISO 32000-1, 12.5.6.8), less
    `inset_pt` all round.

    RD is read as the insets of a rectangle's x0 y0 x1 y1, that is [left
    bottom right top] in user space. ISO 32000-1 Table 180 lists the four as
    left, top, right, bottom, but Bluebeam Revu writes them in rectangle
    order (its callouts only meet their leaders that way) and MuPDF reads
    them so too; Vellum follows the programs."""
    rect = _nums(doc, xref, "Rect")
    if not rect or len(rect) < 4:
        return None
    x0, y0, x1, y1 = min(rect[0], rect[2]), min(rect[1], rect[3]), \
        max(rect[0], rect[2]), max(rect[1], rect[3])
    rd = _nums(doc, xref, "RD") or [0.0, 0.0, 0.0, 0.0]
    if len(rd) == 4:
        x0, y0, x1, y1 = x0 + rd[0], y0 + rd[1], x1 - rd[2], y1 - rd[3]
    x0, y0, x1, y1 = x0 + inset_pt, y0 + inset_pt, x1 - inset_pt, y1 - inset_pt
    if x1 < x0:
        x0 = x1 = (x0 + x1) / 2
    if y1 < y0:
        y0 = y1 = (y0 + y1) / 2
    return x0, y0, x1, y1


# ---------------------------------------------------------------------------
# Free text styles
# ---------------------------------------------------------------------------

def _css(text: str) -> Dict[str, str]:
    out = {}
    for part in text.split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            out[k.strip().lower()] = v.strip()
    return out


def _da_colors(da: str) -> Tuple[str, str]:
    """(fill 'rg', stroke 'RG') colours set in a default appearance string."""
    fill = stroke = ""
    for m in re.finditer(r"((?:[-+]?[\d.]+\s+){1,4})(rg|RG|g|G|k|K)\b", da):
        vals = [float(v) for v in m.group(1).split()]
        need = {"g": 1, "G": 1, "rg": 3, "RG": 3, "k": 4, "K": 4}[m.group(2)]
        colour = _hex(vals[-need:]) if len(vals) >= need else ""
        if m.group(2) in ("g", "rg", "k"):
            fill = colour
        else:
            stroke = colour
    return fill, stroke


def _css_color(value: str) -> str:
    value = value.strip()
    if re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        return value.lower()
    if re.fullmatch(r"#[0-9a-fA-F]{3}", value):
        return "#" + "".join(c * 2 for c in value[1:]).lower()
    m = re.fullmatch(r"rgb\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)", value)
    if m:
        return "#" + "".join(f"{min(255, int(g)):02x}" for g in m.groups())
    return ""


def _text_style(doc: fitz.Document, xref: int) -> dict:
    """Font, colours and alignment of a FreeText markup.

    Text styling comes from /DS (CSS). Bluebeam Revu writes the border
    colour as the non-stroking colour in /DA and the text colour in /DS,
    so the text colour is taken from /DS first and the border from /DA.
    """
    css = _css(_string(doc, xref, "DS"))
    da = _string(doc, xref, "DA")
    da_fill, da_stroke = _da_colors(da)
    style = {"family": "", "size": 0.0, "bold": False, "italic": False,
             "underline": False, "h_align": "left", "v_align": "top",
             "text_color": _css_color(css.get("color", "")) or da_fill or "#000000",
             "border_color": da_stroke or da_fill or "#000000"}

    if "font" in css:
        # CSS shorthand as Bluebeam writes it: [style] [weight] family size.
        tokens = css["font"].replace(",", " ").split()
        family = []
        for t in tokens:
            low = t.lower()
            if low in ("bold", "bolder") or low.isdigit() and int(low) >= 600:
                style["bold"] = True
            elif low in ("italic", "oblique"):
                style["italic"] = True
            elif low.endswith("pt") and _NUMBER.fullmatch(low[:-2] or "x"):
                style["size"] = float(low[:-2])
            elif low not in ("normal",):
                family.append(t)
        style["family"] = " ".join(family).strip("'\"")
    if "font-family" in css:
        style["family"] = css["font-family"].split(",")[0].strip().strip("'\"")
    if "font-size" in css:
        m = _NUMBER.match(css["font-size"])
        if m:
            style["size"] = float(m.group())
    if "font-weight" in css:
        w = css["font-weight"].lower()
        style["bold"] = w.startswith("bold") or (w.isdigit() and int(w) >= 600)
    if "font-style" in css:
        style["italic"] = css["font-style"].lower() in ("italic", "oblique")
    if "text-decoration" in css:
        style["underline"] = "underline" in css["text-decoration"].lower()
    if not style["size"]:
        m = re.search(r"([\d.]+)\s+Tf", da)
        style["size"] = float(m.group(1)) if m else 12.0

    align = css.get("text-align", "").lower()
    if align not in ("left", "center", "right"):
        align = {0: "left", 1: "center", 2: "right"}.get(int(_num(doc, xref, "Q", 0)), "left")
    style["h_align"] = align
    valign = css.get("text-valign", "").lower()     # Bluebeam's own property
    style["v_align"] = valign if valign in ("top", "middle", "bottom") else "top"
    return style


# ---------------------------------------------------------------------------
# Building objects
# ---------------------------------------------------------------------------

def _image_b64(doc: fitz.Document, xref: int) -> str:
    pix = fitz.Pixmap(doc, xref)
    kind, smask = _value(doc, xref, "SMask")
    if kind == "xref":
        pix = fitz.Pixmap(pix, fitz.Pixmap(doc, int(smask.split()[0])))
    if pix.colorspace is not None and pix.colorspace.n not in (1, 3):
        pix = fitz.Pixmap(fitz.csRGB, pix)
    return base64.b64encode(pix.tobytes("png")).decode("ascii")


def _foreign(doc: fitz.Document, annot: fitz.Annot, kind: str, c: PageCoords
             ) -> Optional[DiagramObject]:
    """Build an object of `kind` from `annot`'s standard keys alone."""
    xref = annot.xref
    intent = _name(doc, xref, "IT")
    width_pt = _border_width(doc, xref)
    subject = _string(doc, xref, "Subj")
    obj = DiagramObject(
        kind=kind,
        name="" if subject in _DEFAULT_SUBJECTS else subject,
        color=_color(doc, xref, "C") or "#000000",
        fill_color=_color(doc, xref, "IC"),
        line_width=width_pt * c.px_per_pt,
        line_style=_line_style(doc, xref, width_pt),
        opacity=_num(doc, xref, "CA", 1.0),
        fill_opacity=_num(doc, xref, "FillOpacity", 1.0),
        uid=_string(doc, xref, "NM") or DiagramObject(kind=kind).uid,
        timestamp="",
    )
    if kind in ("distance", "polyline", "polygon", "ellipse"):
        obj.measured = bool(intent and intent.endswith("Dimension")) \
            or _value(doc, xref, "Measure")[0] != "null"
        # A plain markup from another editor keeps its unlabelled look.
        obj.show_label = obj.measured
    if not obj.is_measurement and kind not in ("textbox", "callout"):
        obj.comment = _string(doc, xref, "Contents")

    if kind in ("distance", "arrow"):
        flat = _nums(doc, xref, "L")
        if not flat or len(flat) < 4:
            return None
        obj.points = c.points(flat[:4])
        if kind == "arrow":
            ends = _line_ends(doc, xref) + ["None", "None"]
            obj.line_ends = ends[:2]
    elif kind in ("polyline", "polygon"):
        flat = _nums(doc, xref, "Vertices")
        if not flat or len(flat) < (6 if kind == "polygon" else 4):
            return None
        obj.points = c.points(flat)
    elif kind in ("ellipse", "rectangle", "arc", "image"):
        # The stroke is centred on the shape's path, half inside /Rect - /RD.
        inner = _inner_rect(doc, xref, width_pt / 2)
        if inner is None:
            return None
        obj.points = c.box(*inner)
        if kind == "arc":
            a1 = c.angle(_num(doc, xref, "Angle1", 0.0))
            a2 = c.angle(_num(doc, xref, "Angle2", 90.0))
            if c.mirrored:
                a1, a2 = a2, a1
            obj.start_angle, obj.end_angle = a1, a2
        elif kind == "image":
            # Vellum's own SVG images carry no /Image: _restore keeps their
            # source from the private data and takes only the geometry here.
            ikind, ival = _value(doc, xref, "Image")
            if ikind == "xref":
                obj.image = _image_b64(doc, int(ival.split()[0]))
            obj.border = width_pt > 0
            if not obj.border:
                obj.line_width = 0.0
    elif kind in ("textbox", "callout"):
        st = _text_style(doc, xref)
        inner = _inner_rect(doc, xref, width_pt / 2)
        if inner is None:
            return None
        obj.points = c.box(*inner)
        obj.text = _string(doc, xref, "Contents")
        obj.border = width_pt > 0
        obj.color = st["border_color"]
        obj.fill_color = _color(doc, xref, "C")
        obj.font_family = st["family"]
        obj.font_size = max(1, round(st["size"]))
        obj.font_color = st["text_color"]
        obj.bold, obj.italic, obj.underline = st["bold"], st["italic"], st["underline"]
        obj.h_align, obj.v_align = st["h_align"], st["v_align"]
        if kind == "callout":
            flat = _nums(doc, xref, "CL") or []
            leader = c.points(flat)
            if not leader:
                return None
            # CL is tip, [knee,] end on the box. With no knee the leader
            # runs straight from the box to the tip.
            tip = leader[0]
            knee = leader[1] if len(leader) >= 3 else leader[-1]
            obj.points += [tip, knee]
            obj.line_ends = (_line_ends(doc, xref) or ["None"])[:1]
    return obj


def _restore(doc: fitz.Document, annot: fitz.Annot, data: dict, c: PageCoords,
             scale_px: float) -> Optional[DiagramObject]:
    """A Vellum object from its stored definition, updated from the standard
    keys if the markup was edited elsewhere since Vellum wrote it."""
    obj = DiagramObject.from_dict(data["object"])
    if obj.kind == "image" and data.get("version", 1) < 3:
        obj.border = False
    # The PDF flag decides, so a markup shown or hidden in another editor
    # since Vellum wrote it comes back that way.
    obj.hidden = bool(annot.flags & fitz.PDF_ANNOT_IS_HIDDEN)
    if scale_px != 1.0:
        obj.points = [[x * scale_px, y * scale_px] for x, y in obj.points]
        if obj.line_width > 0:
            obj.line_width *= scale_px
    if obj.kind == "image" and not obj.image:
        kind, val = _value(doc, annot.xref, "Image")
        if kind == "xref":
            obj.image = _image_b64(doc, int(val.split()[0]))
    if data.get("sig") == signature(doc, annot.xref):
        return obj

    edited = _foreign(doc, annot, classify_standard(doc, annot) or obj.kind, c)
    if edited is None:
        return obj
    if obj.kind in ("point", *POINT_CONTOUR_KINDS):
        (x0, y0), (x1, y1) = edited.points[:2]
        obj.points = [[(x0 + x1) / 2, (y0 + y1) / 2]]
    elif obj.kind == "callout" and len(edited.points) == 4:
        obj.points = edited.points
    elif len(edited.points) >= 2 and (obj.kind not in ("angle",) or len(edited.points) == 3):
        obj.points = edited.points
    if obj.kind in ("textbox", "callout"):
        obj.text = edited.text
    elif not obj.is_contour and obj.kind != "point":
        obj.color = edited.color
        obj.line_width = edited.line_width
        obj.line_style = edited.line_style
        obj.opacity = edited.opacity
        if obj.kind == "image":
            obj.border = edited.border
    obj.measures = {}            # recomputed from the new geometry
    return obj


def classify_standard(doc: fitz.Document, annot: fitz.Annot) -> Optional[str]:
    """`classify` without looking at Vellum's private data: the kind the
    markup's standard keys describe."""
    subtype = annot.type[1]
    intent = _name(doc, annot.xref, "IT")
    return {
        "Line": "arrow" if any(e != "None" for e in _line_ends(doc, annot.xref)) else "distance",
        "PolyLine": "polyline",
        "Polygon": "polygon",
        "Circle": "arc" if intent == "CircleArc" else "ellipse",
        "Square": "image" if intent == "SquareImage" else "rectangle",
        "FreeText": "callout" if intent == "FreeTextCallout" or _nums(doc, annot.xref, "CL")
        else "textbox",
    }.get(subtype)


# ---------------------------------------------------------------------------
# Calibration
# ---------------------------------------------------------------------------

def _resolve(doc: fitz.Document, item: str) -> str:
    """The source text of an array item: inline as-is, a reference resolved."""
    m = re.fullmatch(r"\s*(\d+)\s+0\s+R\s*", item)
    return doc.xref_object(int(m.group(1)), compressed=True) if m else item


def _first_dict(text: str) -> str:
    """The first top-level `<<...>>` in `text`."""
    start = text.find("<<")
    if start < 0:
        return text
    depth, i = 0, start
    while i < len(text):
        if text.startswith("<<", i):
            depth += 1
            i += 2
        elif text.startswith(">>", i):
            depth -= 1
            i += 2
            if depth == 0:
                return text[start:i]
        else:
            i += 1
    return text[start:]


def _scale_from_x(doc: fitz.Document, x_array: str, dpi: float) -> Optional[ScaleInfo]:
    """Calibration from a measure dictionary's /X number formats: the first
    converts one PDF point to /C of unit /U (ISO 32000-1, 12.9, Table 263)."""
    body = x_array.strip()
    if body.startswith("["):
        body = body[1:]
    ref = re.match(r"\s*(\d+\s+0\s+R)", body)
    fmt = _resolve(doc, ref.group(1)) if ref else _first_dict(body)
    m_c = re.search(r"/C\s*(" + _NUMBER.pattern + ")", fmt)
    m_u = re.search(r"/U\s*\(((?:\\.|[^)])*)\)", fmt)
    if not m_c:
        return None
    factor = float(m_c.group(1))
    unit = m_u.group(1).replace("\\(", "(").replace("\\)", ")") if m_u else ""
    if factor <= 0 or not unit:
        return None
    # pixel_distance image px = real_distance units: one point of the page.
    return ScaleInfo(dpi / 72.0, factor, unit)


def _page_scale(doc: fitz.Document, page: fitz.Page, dpi: float) -> Optional[ScaleInfo]:
    """The page's calibration from its largest viewport (/VP), or failing
    that from the first measurement markup's own /Measure."""
    kind, val = _value(doc, page.xref, "VP")
    if kind == "xref":
        val = doc.xref_object(int(val.split()[0]), compressed=True)
        kind = "array" if val.strip().startswith("[") else kind
    best, best_area = None, -1.0
    if kind == "array":
        body = val.strip()[1:-1]
        items = re.findall(r"\d+\s+0\s+R", body)
        rest = body
        for it in items:
            rest = rest.replace(it, " ")
        while "<<" in rest:
            d = _first_dict(rest)
            items.append(d)
            rest = rest.replace(d, " ", 1)
        for item in items:
            src = _resolve(doc, item)
            bbox = [float(v) for v in _NUMBER.findall(
                (re.search(r"/BBox\s*\[([^\]]*)\]", src) or [None, ""])[1])]
            area = abs((bbox[2] - bbox[0]) * (bbox[3] - bbox[1])) if len(bbox) == 4 else 0.0
            m = re.search(r"/Measure\s*(\d+\s+0\s+R|<<)", src)
            if not m:
                continue
            measure = (_resolve(doc, m.group(1)) if m.group(1) != "<<"
                       else _first_dict(src[m.start(1):]))
            x = re.search(r"/X\s*(\[.*)", measure, re.S)
            scale = _scale_from_x(doc, x.group(1), dpi) if x else None
            if scale is not None and area > best_area:
                best, best_area = scale, area
    if best is not None:
        return best
    for annot in page.annots():
        kind, val = _value(doc, annot.xref, "Measure/X")
        if kind == "array":
            scale = _scale_from_x(doc, val, dpi)
            if scale is not None:
                return scale
    return None


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def _refuse_newer(doc: fitz.Document) -> None:
    """Raise NewerFormatError if any page or markup carries Vellum data newer
    than FORMAT_VERSION: reading it in part and saving would lose the rest."""
    for page in doc:
        xrefs = [page.xref] + [a.xref for a in page.annots()]
        for xref in xrefs:
            data = _private(doc, xref)
            version = data.get("version", 1) if data else 1
            if isinstance(version, int) and version > FORMAT_VERSION:
                raise NewerFormatError(
                    f"This PDF was saved by a newer version of Vellum (data format "
                    f"{version}). This version reads up to format {FORMAT_VERSION}. "
                    "Update Vellum to open it.")


def import_markups(doc: fitz.Document, dpi: float) -> Dict[int, PageImport]:
    """Turn every page's markups that Vellum can draw into objects, and
    delete those markups from `doc` so a render of it shows only the page
    and the markups Vellum leaves alone. Pages with nothing to import are
    left out of the result."""
    _refuse_newer(doc)
    result: Dict[int, PageImport] = {}
    for page in doc:
        c = PageCoords(page, dpi)
        out = PageImport()
        scale_px = 1.0
        page_data = _private(doc, page.xref)
        if page_data is not None:
            try:
                scale_px = dpi / float(page_data.get("dpi", dpi))
                si = ScaleInfo.from_dict(page_data["scale_info"])
                if si.unit != "px":
                    si.pixel_distance *= scale_px
                out.scale = si
                o = Point.from_dict(page_data["origin"])
                out.origin = Point(o.x * scale_px, o.y * scale_px, o.label)
                ow = page_data.get("origin_world", [0.0, 0.0])
                out.origin_world = (float(ow[0]), float(ow[1]))
                out.rotation_deg = float(page_data.get("rotation_deg", 0.0))
                cp = page_data.get("check_point") or {}
                if cp:
                    out.check_point = {
                        "image": [float(cp["image"][0]) * scale_px, float(cp["image"][1]) * scale_px],
                        "world": [float(cp["world"][0]), float(cp["world"][1])],
                    }
                # Before the legends were split, a page kept only its title.
                out.legends = {
                    key: settings.scaled(scale_px) for key, settings in legends_from_dict(
                        page_data.get("legends"), page_data.get("legend_title", "Legend")).items()}
                out.legend_visible = bool(page_data.get("legend_visible", True))
                if "risk_line_width" in page_data:
                    out.risk_line_width = float(page_data["risk_line_width"]) * scale_px
                ramp = page_data.get("risk_ramp")
                if (isinstance(ramp, list) and ramp
                        and all(isinstance(c, str) and _HEX_COLOR.fullmatch(c) for c in ramp)):
                    out.risk_ramp = list(ramp)
            except (KeyError, TypeError, ValueError):
                page_data = None
        if page_data is None:
            out.scale = _page_scale(doc, page, dpi)

        taken = []
        for annot in page.annots():
            kind = classify(doc, annot)
            if kind is None:
                continue
            taken.append(annot.xref)
            if kind == "derived":
                continue
            data = _private(doc, annot.xref)
            if data is not None and isinstance(data.get("object"), dict):
                obj = _restore(doc, annot, data, c, scale_px)
            else:
                obj = _foreign(doc, annot, kind, c)
            if obj is not None:
                # The PDF flag decides, as for Hidden.
                obj.locked = bool(annot.flags & fitz.PDF_ANNOT_IS_LOCKED)
                out.objects.append(obj)
        for xref in taken:
            page.delete_annot(page.load_annot(xref))
        if out.objects or out.scale is not None or page_data is not None:
            result[page.number] = out
    return result
