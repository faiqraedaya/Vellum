import math
import uuid
from datetime import datetime
from dataclasses import dataclass, field

from .measure import format_sig


@dataclass
class Point:
    """Internal coordinate type used for temp points and origin only."""
    x: float
    y: float
    label: str = ""

    def distance_to(self, other: "Point") -> float:
        return math.hypot(self.x - other.x, self.y - other.y)

    def to_dict(self) -> dict:
        return {"x": self.x, "y": self.y, "label": self.label}

    @classmethod
    def from_dict(cls, d: dict) -> "Point":
        return cls(d["x"], d["y"], d.get("label", ""))


def callout_leader(points: list) -> tuple:
    """A callout's leader as (tip, knee, end): `end` is the point on the
    box's outline nearest the knee, so the leader stays attached when the
    box moves or changes size. `points` is [corner, corner, tip, knee]."""
    (ax, ay), (bx, by), tip, knee = points[:4]
    x0, x1 = sorted((ax, bx))
    y0, y1 = sorted((ay, by))
    kx, ky = knee
    cx, cy = min(max(kx, x0), x1), min(max(ky, y0), y1)
    if x0 < kx < x1 and y0 < ky < y1:
        # Knee inside the box: out to the nearest side.
        d = {(x0, ky): kx - x0, (x1, ky): x1 - kx, (kx, y0): ky - y0, (kx, y1): y1 - ky}
        cx, cy = min(d, key=d.get)
    return list(tip), list(knee), [cx, cy]


def is_svg(data: bytes) -> bool:
    """True if an image markup's picture is SVG source, drawn and exported as
    vectors, rather than a raster format."""
    # The root element follows an optional BOM, XML declaration, comments and
    # doctype, all of which fit well within the first few KB.
    head = data[:4096].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    return head.startswith((b"<svg", b"<?xml", b"<!--", b"<!doctype svg")) and b"<svg" in head


def now_stamp() -> str:
    """The current local date and time as ISO 8601 to the second, e.g.
    2026-12-07T14:03:00. Objects saved before format 2 hold the time only."""
    return datetime.now().isoformat(timespec="seconds")


# Units that mean a page or object has no real-world scale.
UNCALIBRATED_UNITS = ("", "px")


@dataclass
class ScaleInfo:
    pixel_distance: float = 1.0
    real_distance: float = 1.0
    unit: str = "px"

    @property
    def scale_factor(self) -> float:
        return self.real_distance / self.pixel_distance if self.pixel_distance > 0 else 1.0

    @property
    def is_calibrated(self) -> bool:
        """True if the page has a real-world scale: set in Vellum or read
        from an imported PDF viewport. A page left in pixels is not."""
        return (self.unit not in UNCALIBRATED_UNITS
                and self.pixel_distance > 0 and self.real_distance > 0)

    def to_dict(self) -> dict:
        return {
            "pixel_distance": self.pixel_distance,
            "real_distance": self.real_distance,
            "unit": self.unit,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "ScaleInfo":
        return cls(d["pixel_distance"], d["real_distance"], d["unit"])


# Kinds that are plain PDF markups with no measurement of their own.
MARKUP_KINDS = ("arrow", "rectangle", "arc", "callout", "image")
# Kinds that can be either a measurement (labelled, /Measure in the PDF) or a
# plain markup of the same shape, chosen by DiagramObject.measured.
MEASURABLE_KINDS = ("distance", "polyline", "polygon", "ellipse")

# The name each kind goes by when it is a plain markup. They match the
# subjects Bluebeam Revu gives the same markups, so a markup keeps its name
# when it travels between the two.
MARKUP_NAMES = {
    "distance": "Line", "polyline": "PolyLine", "polygon": "Polygon",
    "ellipse": "Ellipse", "arrow": "Arrow", "rectangle": "Rectangle",
    "arc": "Arc", "callout": "Call-out", "image": "Image", "textbox": "Text Box",
}

# Contour kinds: a point or a polyline with levels around it, merged by
# reference or (risk contours) summed by risk.
POINT_CONTOUR_KINDS = ("point_contour", "point_risk_contour")
POLYLINE_CONTOUR_KINDS = ("polyline_contour", "polyline_risk_contour")
CONTOUR_KINDS = POINT_CONTOUR_KINDS + POLYLINE_CONTOUR_KINDS

# What the format painter copies: how an object looks, not where it is or
# what it says.
FORMAT_FIELDS = (
    "color", "line_width", "line_style", "font_family", "font_size", "font_color",
    "fill_color", "bold", "italic", "underline", "h_align", "v_align",
    "opacity", "fill_opacity", "border",
)


@dataclass
class DiagramObject:
    """A persistent diagram annotation: a measurement (point, distance, angle,
    polygon, polyline, ellipse), a plain markup (the measurable kinds with
    `measured` off, arrow, rectangle, arc, callout, image), a text box, a
    contour merged by reference (polyline_contour / point_contour), or a
    risk contour summed by risk (polyline_risk_contour / point_risk_contour,
    see core.risk).

    Points per kind, in image pixels: one for points; two end points for
    distance and arrow; two opposite corners of the box for ellipse,
    rectangle, arc, textbox and image; the vertices for the others. A
    callout holds its box corners, then the leader's tip and knee.
    """
    kind: str        # "point" | "distance" | "angle" | "polygon" | "polyline" |
                     # "ellipse" | "textbox" | "polyline_contour" | "point_contour" |
                     # "polyline_risk_contour" | "point_risk_contour" |
                     # "arrow" | "rectangle" | "arc" | "callout" | "image"
    name: str = ""
    points: list = field(default_factory=list)   # [[x, y], ...] image coords
    unit: str = "px"
    value: float = 0.0   # pre-computed measurement value; unused for points
    timestamp: str = field(default_factory=now_stamp)
    # Contour levels: [{"reference": str, "distance": float, "color": "#rrggbb"}];
    # a risk contour's: [{"distance": float, "risk": float (/yr)}]
    levels: list = field(default_factory=list)
    # Per-object line color override for non-contour objects ("" = kind default)
    color: str = ""
    # Line styling (applies to every line-based object; ignored for points)
    line_width: float = 0.0          # 0 → kind default (2.0)
    line_style: str = "solid"        # solid | dashed | dotted | dashdot
    # Text box content + styling ("" = unset / use default / no fill)
    text: str = ""
    font_family: str = ""
    font_size: int = 0               # 0 → default (12)
    font_color: str = ""
    fill_color: str = ""             # "" → no fill (transparent)
    # Text formatting (text boxes)
    bold: bool = False
    italic: bool = False
    underline: bool = False
    h_align: str = "left"            # left | center | right
    v_align: str = "top"             # top | middle | bottom
    # Secondary measurements keyed by name (e.g. {"area": .., "perimeter": ..});
    # `value`/`unit` hold the primary one for backward compatibility.
    measures: dict = field(default_factory=dict)
    # Stable identity, written as the PDF annotation's /NM so an exported
    # markup can be matched back to its object after editing elsewhere.
    uid: str = field(default_factory=lambda: uuid.uuid4().hex)
    # Measurable kinds only: False makes it a plain markup (no measurement,
    # no PDF measurement dictionary).
    measured: bool = True
    # Measurable kinds and contours: draw the name on the canvas and in the
    # exported PDF. The measurement, if any, is drawn either way.
    show_label: bool = True
    # Opacity of the whole markup (PDF /CA) and of its fill (Bluebeam's
    # /FillOpacity), 0..1.
    opacity: float = 1.0
    fill_opacity: float = 1.0
    # PDF line-ending names (/LE): [start, end] for an arrow, [tip] for a
    # callout's leader. "None", "OpenArrow" or "ClosedArrow".
    line_ends: list = field(default_factory=list)
    # Arc: start and end of the arc in degrees, counter-clockwise as seen on
    # screen from the box's +x axis; the arc runs counter-clockwise from
    # start to end.
    start_angle: float = 0.0
    end_angle: float = 90.0
    # Text box, callout and image: draw the box's border.
    border: bool = True
    # Image: the encoded image file (PNG or JPEG), base64.
    image: str = ""
    # Free-text comment carried by a markup from another editor (its PDF
    # /Contents), kept so it survives a round trip through Vellum.
    comment: str = ""
    # Hidden from the canvas (still listed). Saved as the annotation's
    # Hidden flag, so other PDF viewers do not show or print it either.
    hidden: bool = False
    # Locked against moving and resizing. Saved as the annotation's Locked
    # flag, which other PDF editors honour too.
    locked: bool = False
    # Polyline risk contours: spread each row's frequency evenly along the
    # line instead of applying it at every point (core.risk).
    spread: bool = False
    # Listed in the page's standard legend under its name (core.legend).
    in_legend: bool = False

    def renew_uid(self) -> None:
        """Give a copied object an identity of its own."""
        self.uid = uuid.uuid4().hex

    def format_for(self, kind: str) -> dict:
        """This object's format, to paint onto an object of `kind`. Line
        ends go only to the same kind: an arrow's pair of ends means nothing
        to a callout's single one."""
        fmt = {name: getattr(self, name) for name in FORMAT_FIELDS}
        if kind == self.kind:
            fmt["line_ends"] = list(self.line_ends)
        return fmt

    @property
    def is_contour(self) -> bool:
        """True for every contour, merged by reference or summed by risk."""
        return self.kind in CONTOUR_KINDS

    @property
    def is_risk_contour(self) -> bool:
        return self.kind in ("polyline_risk_contour", "point_risk_contour")

    @property
    def is_measurement(self) -> bool:
        """True if the object carries a measurement label and PDF /Measure."""
        if self.kind in MEASURABLE_KINDS:
            return self.measured
        return self.kind in ("point", "angle")

    def default_name(self) -> str:
        """What the object is called when it has no name of its own."""
        if self.kind in MARKUP_NAMES and not self.is_measurement:
            return MARKUP_NAMES[self.kind]
        return self.kind.capitalize()

    def _levels_summary(self) -> str:
        n = len(self.levels)
        return f"{n} level{'s' if n != 1 else ''}"

    def _text_preview(self) -> str:
        first = (self.text or "").strip().splitlines()
        snippet = first[0] if first else ""
        return (snippet[:20] + "…") if len(snippet) > 20 else snippet

    def measurements(self) -> list:
        """Ordered [(label, value_string)] measurements for this object, derived
        from `measures` (falling back to the primary `value` for older data).
        Values in pixels say so, so they are not mistaken for real sizes;
        angles do not depend on the scale."""
        out = self._raw_measurements()
        if self.unit in UNCALIBRATED_UNITS:
            out = [(lbl, val if lbl == "Angle" else f"{val} (uncalibrated)")
                   for lbl, val in out]
        return out

    def _raw_measurements(self) -> list:
        u = self.unit
        m = self.measures or {}
        if self.kind in ("distance", "polyline"):
            return [("Length", f"{format_sig(m.get('length', self.value))} {u}")]
        if self.kind == "angle":
            return [("Angle", f"{m.get('angle', self.value):.2f}°")]
        if self.kind == "polygon":
            out = [("Area", f"{format_sig(m.get('area', self.value))} {u}²")]
            if "perimeter" in m:
                out.append(("Perimeter", f"{format_sig(m['perimeter'])} {u}"))
            return out
        if self.kind == "ellipse":
            out = [("Circumference", f"{format_sig(m.get('circumference', self.value))} {u}")]
            dmaj, dmin = m.get("diameter_major"), m.get("diameter_minor")
            if dmaj is not None and dmin is not None:
                if abs(dmaj - dmin) < 1e-9:
                    out.append(("Diameter", f"{format_sig(dmaj)} {u}"))
                else:
                    out.append(("Diameter", f"{format_sig(dmaj)} × {format_sig(dmin)} {u}"))
            if "area" in m:
                out.append(("Area", f"{format_sig(m['area'])} {u}²"))
            return out
        return []

    def _measure_inline(self) -> str:
        """One-line join of all measurements (for lists / status / export)."""
        ms = self.measurements()
        if not ms:
            return ""
        if len(ms) == 1:
            return ms[0][1]
        return ", ".join(f"{lbl} {val}" for lbl, val in ms)

    def value_label(self) -> str:
        """The object's value for the objects table: its measurements, the
        start of its text, or its number of contour levels. Empty for a
        point, whose coordinates depend on the page's origin and scale."""
        if self.is_contour:
            return self._levels_summary()
        if self.kind in ("textbox", "callout"):
            return self._text_preview()
        return self._measure_inline()

    def label_lines(self, fallback: str) -> list:
        """The text drawn beside a line, polyline, polygon, ellipse or angle,
        on the canvas and in the exported PDF. With the name: 'Name: value',
        or the name followed by one measurement per line. Without it, the
        measurements alone. `fallback` stands in for a measurement's missing
        name; a plain markup with no name of its own gets no label."""
        ms = self.measurements() if self.is_measurement else []
        if not self.show_label:
            if len(ms) == 1:
                return [ms[0][1]]
            return [f"{lbl}: {val}" for lbl, val in ms]
        if not ms:
            name = self.name or (fallback if self.is_measurement else "")
            return [name] if name else []
        name = self.name or fallback
        if len(ms) == 1:
            return [f"{name}: {ms[0][1]}"]
        return [name] + [f"{lbl}: {val}" for lbl, val in ms]

    def display_short(self) -> str:
        """Compact value label drawn on the canvas."""
        return self._measure_inline() or self.name

    def display(self) -> str:
        """Full string for export / status bar."""
        ts = f"[{self.timestamp}] " if self.timestamp else ""
        name = self.name or self.default_name()
        if self.is_contour:
            return f"{ts}{name}: {self._levels_summary()}"
        if self.kind == "point":
            c = f"({self.points[0][0]:.4f}, {self.points[0][1]:.4f})" if self.points else ""
            return f"{ts}{name} {c}".strip()
        if self.kind in ("textbox", "callout"):
            return f"{ts}{name}: {self.text}".rstrip(": ")
        inline = self._measure_inline()
        return f"{ts}{name}: {inline}" if inline else f"{ts}{name}"

    def to_dict(self) -> dict:
        return {
            "kind": self.kind,
            "name": self.name,
            "points": self.points,
            "unit": self.unit,
            "value": self.value,
            "timestamp": self.timestamp,
            "levels": self.levels,
            "color": self.color,
            "line_width": self.line_width,
            "line_style": self.line_style,
            "text": self.text,
            "font_family": self.font_family,
            "font_size": self.font_size,
            "font_color": self.font_color,
            "fill_color": self.fill_color,
            "bold": self.bold,
            "italic": self.italic,
            "underline": self.underline,
            "h_align": self.h_align,
            "v_align": self.v_align,
            "measures": self.measures,
            "uid": self.uid,
            "measured": self.measured,
            "show_label": self.show_label,
            "opacity": self.opacity,
            "fill_opacity": self.fill_opacity,
            "line_ends": self.line_ends,
            "start_angle": self.start_angle,
            "end_angle": self.end_angle,
            "border": self.border,
            "image": self.image,
            "comment": self.comment,
            "hidden": self.hidden,
            "locked": self.locked,
            "spread": self.spread,
            "in_legend": self.in_legend,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "DiagramObject":
        kind = d["kind"]
        if kind == "area":          # legacy name → polygon
            kind = "polygon"
        return cls(
            kind=kind,
            name=d.get("name", d.get("label", "")),
            points=d.get("points", []),
            unit=d.get("unit", "px"),
            value=d.get("value", 0.0),
            timestamp=d.get("timestamp", ""),
            levels=d.get("levels", []),
            color=d.get("color", ""),
            line_width=d.get("line_width", 0.0),
            line_style=d.get("line_style", "solid"),
            text=d.get("text", ""),
            font_family=d.get("font_family", ""),
            font_size=d.get("font_size", 0),
            font_color=d.get("font_color", ""),
            fill_color=d.get("fill_color", ""),
            bold=d.get("bold", False),
            italic=d.get("italic", False),
            underline=d.get("underline", False),
            h_align=d.get("h_align", "left"),
            v_align=d.get("v_align", "top"),
            measures=d.get("measures", {}),
            uid=d.get("uid") or uuid.uuid4().hex,
            measured=d.get("measured", True),
            # Before show_label existed, a plain markup had no label at all.
            show_label=d.get("show_label", d.get("measured", True)),
            opacity=d.get("opacity", 1.0),
            fill_opacity=d.get("fill_opacity", 1.0),
            line_ends=list(d.get("line_ends", [])),
            start_angle=d.get("start_angle", 0.0),
            end_angle=d.get("end_angle", 90.0),
            border=d.get("border", True),
            image=d.get("image", ""),
            comment=d.get("comment", ""),
            hidden=d.get("hidden", False),
            locked=d.get("locked", False),
            spread=d.get("spread", False),
            in_legend=d.get("in_legend", False),
        )
