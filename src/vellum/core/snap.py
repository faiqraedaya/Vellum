"""Snap targets for placing points: a page grid, the vector content of a PDF
page, and the markups already drawn.

Everything is in image pixels of the page (y down, origin at the page's
top-left), the space objects are stored in. No Qt here, so the geometry can be
tested on its own.

A snap target is (x, y, kind). Kinds, in order of preference:
    "vertex"   an end point or corner
    "midpoint" the middle of a straight segment
    "edge"     the nearest point on a line or curve
    "grid"     the nearest grid intersection
A vertex or midpoint inside the snap radius always wins over an edge, so a
corner is easy to hit even where several lines meet.
"""

from __future__ import annotations

import math
from typing import List, Optional, Sequence, Tuple

import fitz

# shapely is imported where it is used: it pulls in NumPy, which would slow
# the program's start for a feature that may never be switched on.

from .models import POINT_CONTOUR_KINDS, POLYLINE_CONTOUR_KINDS, DiagramObject, callout_leader
from .pdf_export import arc_points

XY = Tuple[float, float]
Target = Tuple[float, float, str]

# Exact by definition of the international inch (1959).
MM_PER_INCH = 25.4
# PDF user space unit is 1/72 inch (ISO 32000-1, 8.3.2.3).
PT_PER_INCH = 72.0

# A Bezier curve is followed by this many straight pieces. At the sizes
# drawings use, the chord error stays well inside the snap radius.
_CURVE_STEPS = 8
# An ellipse outline is followed by this many straight pieces per turn.
_ELLIPSE_STEPS = 64

# Grid spacing until the user sets their own (View > Grid spacing). A
# starting value, not a standard.
DEFAULT_GRID_SPACING_MM = 5.0

_PRIORITY = {"vertex": 0, "midpoint": 0, "edge": 1}


def grid_spacing_px(spacing_mm: float, dpi: float) -> float:
    """Grid spacing on the page in image pixels, for a page drawn at `dpi`."""
    return spacing_mm / MM_PER_INCH * dpi


def nearest_grid(x: float, y: float, spacing_px: float, origin: XY = (0.0, 0.0)) -> XY:
    """The grid intersection nearest (x, y), on a grid with an intersection
    at `origin` (by default the page's top-left corner)."""
    if spacing_px <= 0:
        raise ValueError(f"Grid spacing must be positive, got {spacing_px} px")
    ox, oy = origin
    return (ox + round((x - ox) / spacing_px) * spacing_px,
            oy + round((y - oy) / spacing_px) * spacing_px)


def _project(px: float, py: float, a: XY, b: XY) -> XY:
    """The point on segment a-b nearest (px, py)."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    denom = dx * dx + dy * dy
    if denom == 0:
        return a
    t = max(0.0, min(1.0, ((px - a[0]) * dx + (py - a[1]) * dy) / denom))
    return a[0] + t * dx, a[1] + t * dy


class SnapIndex:
    """Vertices, midpoints and segments, with a spatial index for finding the
    one nearest the cursor quickly on a large drawing."""

    def __init__(self) -> None:
        self.points: List[Target] = []
        self.segments: List[Tuple[XY, XY]] = []
        self._point_tree = None
        self._seg_tree = None

    def __len__(self) -> int:
        return len(self.points) + len(self.segments)

    def add_path(self, pts: Sequence[XY], closed: bool = False,
                 midpoints: bool = True) -> None:
        """Add a chain of straight segments: its vertices, the midpoint of
        each segment (if `midpoints`), and the segments themselves."""
        pts = [(float(x), float(y)) for x, y in pts]
        if closed and len(pts) > 2 and pts[0] != pts[-1]:
            pts.append(pts[0])
        for x, y in pts:
            self.points.append((x, y, "vertex"))
        for a, b in zip(pts, pts[1:]):
            if a == b:
                continue
            self.segments.append((a, b))
            if midpoints:
                self.points.append(((a[0] + b[0]) / 2, (a[1] + b[1]) / 2, "midpoint"))

    def add_curve(self, pts: Sequence[XY]) -> None:
        """Add a curve given as a dense polyline: snaps to its two ends and
        anywhere along it, but not to the midpoints of its pieces."""
        pts = [(float(x), float(y)) for x, y in pts]
        if not pts:
            return
        # Only the ends are real vertices; the points between are tessellation.
        self.points.extend([(*pts[0], "vertex"), (*pts[-1], "vertex")])
        self.segments.extend((a, b) for a, b in zip(pts, pts[1:]) if a != b)

    def build(self) -> "SnapIndex":
        """Build the spatial index. Call once, after the last add."""
        import shapely
        if self.points:
            self._point_tree = shapely.STRtree(
                shapely.points([(x, y) for x, y, _ in self.points]))
        if self.segments:
            self._seg_tree = shapely.STRtree(
                shapely.linestrings([[a, b] for a, b in self.segments]))
        return self

    def nearest(self, x: float, y: float, radius: float) -> Optional[Tuple[Target, float]]:
        """The best target within `radius` of (x, y) and its distance, or None.
        A vertex or midpoint beats any edge."""
        import shapely
        here = shapely.Point(x, y)
        if self._point_tree is not None:
            idx = self._point_tree.query_nearest(here, max_distance=radius)
            if len(idx):
                px, py, kind = self.points[int(idx[0])]
                return (px, py, kind), math.hypot(px - x, py - y)
        if self._seg_tree is not None:
            idx = self._seg_tree.query_nearest(here, max_distance=radius)
            if len(idx):
                ex, ey = _project(x, y, *self.segments[int(idx[0])])
                return (ex, ey, "edge"), math.hypot(ex - x, ey - y)
        return None


def find_snap(x: float, y: float, radius: float,
              indexes: Sequence[SnapIndex]) -> Optional[Target]:
    """The best target within `radius` across several indexes: a vertex or
    midpoint before an edge, then the nearest."""
    best = None
    for index in indexes:
        hit = index.nearest(x, y, radius)
        if hit is None:
            continue
        (tx, ty, kind), dist = hit
        key = (_PRIORITY[kind], dist)
        if best is None or key < best[0]:
            best = (key, (tx, ty, kind))
    return best[1] if best else None


# ---------------------------------------------------------------------------
# PDF vector content
# ---------------------------------------------------------------------------

def _bezier(p0: XY, p1: XY, p2: XY, p3: XY, steps: int = _CURVE_STEPS) -> List[XY]:
    """Points along a cubic Bezier curve (the PDF `c` operator, ISO 32000-1,
    8.5.2), at equal parameter steps."""
    out = []
    for i in range(steps + 1):
        t = i / steps
        u = 1 - t
        a, b, c, d = u * u * u, 3 * u * u * t, 3 * u * t * t, t * t * t
        out.append((a * p0[0] + b * p1[0] + c * p2[0] + d * p3[0],
                    a * p0[1] + b * p1[1] + c * p2[1] + d * p3[1]))
    return out


def content_index(page: fitz.Page, dpi: float) -> SnapIndex:
    """Snap targets from the vector drawing on `page`: the ends and midpoints
    of its lines, the corners of its rectangles, and points along its curves.
    Text and raster images give no targets.

    MuPDF reports drawings unrotated and relative to the crop box; turning
    them by the page rotation lands them on the page as displayed.
    """
    m = page.rotation_matrix * fitz.Matrix(dpi / PT_PER_INCH, dpi / PT_PER_INCH)

    def tx(p) -> XY:
        q = fitz.Point(p) * m
        return q.x, q.y

    index = SnapIndex()
    for path in page.get_drawings():
        for item in path["items"]:
            op = item[0]
            if op == "l":
                index.add_path([tx(item[1]), tx(item[2])])
            elif op == "c":
                index.add_curve(_bezier(*(tx(p) for p in item[1:5])))
            elif op == "re":
                r = fitz.Rect(item[1])
                index.add_path([tx(r.tl), tx(r.tr), tx(r.br), tx(r.bl)], closed=True)
            elif op == "qu":
                q = fitz.Quad(item[1])
                index.add_path([tx(q.ul), tx(q.ur), tx(q.lr), tx(q.ll)], closed=True)
    return index.build()


# ---------------------------------------------------------------------------
# Markups already on the page
# ---------------------------------------------------------------------------

def _box_corners(points: list) -> List[XY]:
    (ax, ay), (bx, by) = points[:2]
    return [(ax, ay), (bx, ay), (bx, by), (ax, by)]


def markup_index(objects: Sequence[DiagramObject], exclude: int = -1) -> SnapIndex:
    """Snap targets from the objects on the page, skipping index `exclude`
    (the object being edited, which must not snap to itself). Hidden objects
    give no targets: a snap to something not drawn could not be seen."""
    index = SnapIndex()
    for i, obj in enumerate(objects):
        if i == exclude or obj.hidden or not obj.points:
            continue
        pts = [(float(x), float(y)) for x, y in obj.points]
        kind = obj.kind
        if kind in ("point", *POINT_CONTOUR_KINDS):
            index.points.append((*pts[0], "vertex"))
        elif kind in ("distance", "arrow", "angle", "polyline", *POLYLINE_CONTOUR_KINDS):
            index.add_path(pts)
        elif kind == "polygon":
            index.add_path(pts, closed=True)
        elif kind in ("rectangle", "textbox", "image") and len(pts) >= 2:
            index.add_path(_box_corners(pts), closed=True)
        elif kind == "callout" and len(pts) >= 4:
            index.add_path(_box_corners(pts), closed=True)
            tip, knee, end = callout_leader(obj.points)
            index.add_path([tuple(tip), tuple(knee), tuple(end)], midpoints=False)
        elif kind == "ellipse" and len(pts) >= 2:
            (ax, ay), (bx, by) = pts[:2]
            cx, cy = (ax + bx) / 2, (ay + by) / 2
            index.add_curve(arc_points((ax, ay, bx, by), 0.0, 360.0, _ELLIPSE_STEPS))
            # The centre and the four quadrant points.
            index.points.extend([(cx, cy, "vertex"), (ax, cy, "vertex"), (bx, cy, "vertex"),
                                 (cx, ay, "vertex"), (cx, by, "vertex")])
        elif kind == "arc" and len(pts) >= 2:
            (ax, ay), (bx, by) = pts[:2]
            index.add_curve(arc_points((ax, ay, bx, by), obj.start_angle, obj.end_angle))
    return index.build()
