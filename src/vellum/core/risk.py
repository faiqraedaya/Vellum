"""Risk contours: sum the risk from point and polyline sources, then trace
lines of equal total risk (iso-risk lines) at each whole decade (1E-03/yr,
1E-04/yr, ...).

A source carries rows [{"distance": d, "risk": R}] in world units and per
year. What they mean depends on the source.

Criteria (point sources, and polyline sources that are not spread): points
on one risk curve. The risk at distance d from the source (the point, or the
nearest point on the polyline) is:

* d below the smallest distance: the risk at the smallest distance (held flat,
  since nothing nearer is given);
* d between two distances: log-linear interpolation, i.e. log10(R) varies
  linearly with d between the two criteria;
* d beyond the largest distance: zero. The risk is not extrapolated past the
  last criterion given.

Spread polyline sources (DiagramObject.spread): each row is an independent
release case with reach d_i and frequency R_i for the whole line, equally
likely at any point along the line of length L. Its frequency per unit
length is lambda_i = R_i / L, and

    risk(P) = sum over i of lambda_i * l_i(P)

where l_i(P) is the length of the line within d_i of P, the length inside a
circle of radius d_i centred on P. No interpolation between rows, no flat
inner zone; zero outside every circle. Far from the ends of a long straight
line this gives R_i * 2 d_i / L on the line, and R_i where the whole line is
in reach; over the whole plane it integrates to R_i * pi * d_i^2.

The risks from all sources are summed on a regular grid over the sources'
extent, and contourpy traces the decade levels on log10 of the sum.

The grid nodes lie on a fixed lattice (multiples of the cell size, from a
fixed ladder of sizes), so each source's risk on its own part of the grid
can be kept and reused while the other sources are shown, hidden, edited or
added (_contribution). A kept result is the one the same source would give
again, so the lines do not depend on what was drawn before.

Accuracy: within one grid cell (_cell_step) of the true line. Where
the risk varies smoothly the error is much smaller. It grows towards a cell
where the slope of log10(R) changes: a little either side at a criterion's
distance, and up to one cell inside at the edge of the flat inner zone, at
the zero beyond the last distance, and at the edge of a spread row's circle.

All geometry is in image pixels, as in contours.py. The spread rule uses
lengths only as the ratio l_i / L, so it holds in pixels as in world units.
"""
import math
from collections import OrderedDict
from typing import List, Optional, Sequence

from .contours import DEFAULT_CONTOUR_WIDTH

# numpy and contourpy are imported inside the functions that use them, as
# shapely is in contours.py: they cost startup time and are only needed once
# a risk contour is drawn.

RISK_KINDS = ("point_risk_contour", "polyline_risk_contour")

# Title of the risk legend, drawn apart from the reference-contour legend.
RISK_LEGEND_TITLE = "Risk contours"

# Individual risk is a probability of fatality per year, so it cannot
# exceed 1 /yr. A spread row's frequency is for the whole line and is shared
# out along it, so it has no such limit.
MAX_RISK_PER_YR = 1.0

# Grid cells along the longer side of the sources' extent, at least. The
# grid then has about this many squared nodes: 1 000 000 at 1000, about 8 MB
# per array. On a 1 km site the cell is 1 m, about one pixel of a drawing at
# 1:2500 printed at 150 dpi.
MAX_CELLS_LONG_SIDE = 1000

# Cell sizes come from the ladder 2**(n / _CELL_STEPS_PER_OCTAVE) px, n an
# integer, so the grid stays the same while the extent changes a little, and
# each source's part of it can be reused (_contribution). The cell is the
# largest on the ladder that puts at least MAX_CELLS_LONG_SIDE cells along
# the longer side: never coarser than extent / MAX_CELLS_LONG_SIDE, at most
# 2**(1/8) = 1.09 times finer, so at most 1091 cells along it.
_CELL_STEPS_PER_OCTAVE = 8

# Cells of padding around the extent, so every line closes inside the grid.
_PAD_CELLS = 2

# Memory kept for the sources' parts of the grid (_contribution), least
# recently used dropped first: about 20 of the largest grids (1091 squared
# nodes, 9.5 MB each), plenty for the sources of a page and its last few
# states.
_CACHE_BYTES = 200 * 2 ** 20

# Each line is traced a hair below its decade, so a region whose risk equals
# the decade exactly (the flat inner zone of a source whose first criterion
# is 1E-04/yr) counts as reaching it. 1e-9 decades is a relative change in
# risk of 2.3e-9.
_LEVEL_TOLERANCE_DECADES = 1e-9

# The colour ramp's first entry colours this decade and every higher one;
# each later entry colours the next decade down, and the last one every
# decade below that.
RAMP_TOP_EXPONENT = -2


def levels_error(levels: Sequence[dict], spread: bool = False) -> Optional[str]:
    """Why a risk contour's rows cannot be used, or None if they can. Each
    needs a distance > 0 and a risk > 0. Criteria also need a risk of at
    most MAX_RISK_PER_YR and distinct distances; spread rows are separate
    release cases, so two may share a reach."""
    if not levels:
        return "Add at least one row."
    seen = set()
    for n, lv in enumerate(levels, start=1):
        dist = float(lv.get("distance", 0.0) or 0.0)
        risk = float(lv.get("risk", 0.0) or 0.0)
        if spread:
            if not (math.isfinite(dist) and dist > 0):
                return f"Row {n}: the reach must be greater than zero."
            if not (math.isfinite(risk) and risk > 0):
                return f"Row {n}: the frequency must be a number greater than zero."
            continue
        if not (math.isfinite(dist) and dist > 0):
            return f"Criterion {n}: the distance must be greater than zero."
        if not (math.isfinite(risk) and 0 < risk <= MAX_RISK_PER_YR):
            return (f"Criterion {n}: the risk must be a number greater than zero and at most "
                    f"{MAX_RISK_PER_YR:g} /yr.")
        if dist in seen:
            return f"Criterion {n}: another criterion has the same distance ({dist:g})."
        seen.add(dist)
    return None


def levels_warning(levels: Sequence[dict], spread: bool = False) -> Optional[str]:
    """A note if the risk does not fall as the distance grows, or None. Such
    criteria are unusual, not invalid: they are still used as given. Spread
    rows are independent, so they get no such note."""
    if spread:
        return None
    pairs = sorted((float(lv.get("distance", 0.0) or 0.0), float(lv.get("risk", 0.0) or 0.0))
                   for lv in levels)
    rising = [f"{r2:.2E} /yr at {d2:g} is not below {r1:.2E} /yr at {d1:g}"
              for (d1, r1), (d2, r2) in zip(pairs, pairs[1:]) if r2 >= r1]
    if not rising:
        return None
    return ("Risk usually falls as the distance grows: " + "; ".join(rising)
            + ". The contour will still be created.")


def decade_label(exponent: int) -> str:
    """The legend text for decade 10**exponent, e.g. '1E-04/yr'."""
    return f"{10.0 ** exponent:.0E}/yr"


def decade_color(exponent: int, ramp: Sequence[str]) -> str:
    """The ramp colour for decade 10**exponent (see RAMP_TOP_EXPONENT)."""
    i = min(max(RAMP_TOP_EXPONENT - exponent, 0), len(ramp) - 1)
    return ramp[i]


def line_length(points: Sequence[Sequence[float]]) -> float:
    """Length of the polyline through `points`."""
    return sum(math.hypot(bx - ax, by - ay)
               for (ax, ay), (bx, by) in zip(points, points[1:]))


def risk_at(dist_px, criteria_px: Sequence[tuple]):
    """Risk (/yr) at distances `dist_px` (a numpy array) from one source with
    criteria [(distance_px, risk), ...] sorted by distance; see the module
    docstring for the rule."""
    import numpy as np

    d = np.array([c[0] for c in criteria_px], dtype=float)
    # Natural logs: log-linear interpolation is the same in any base, and
    # np.exp is about twice as fast as a power of 10.
    ln_r = np.log([c[1] for c in criteria_px])
    # np.interp holds the first value below d[0] (the flat inner zone) and
    # gives -inf beyond d[-1], whose exp is zero.
    return np.exp(np.interp(dist_px, d, ln_r, right=-np.inf))


def _segment_window(xs, ys, ax, ay, bx, by, reach):
    """The index ranges (i0, i1, j0, j1) of the nodes of the grid xs, ys
    (ascending) in the box around segment A-B grown by `reach`: every node
    within `reach` of the segment is inside it."""
    import numpy as np

    i0 = int(np.searchsorted(xs, min(ax, bx) - reach))
    i1 = int(np.searchsorted(xs, max(ax, bx) + reach, side="right"))
    j0 = int(np.searchsorted(ys, min(ay, by) - reach))
    j1 = int(np.searchsorted(ys, max(ay, by) + reach, side="right"))
    return i0, i1, j0, j1


def _distance_to_polyline(xs, ys, points, reach):
    """Distance from every grid node (xs[None, :], ys[:, None]) to the
    polyline through `points`, in pixels, where it is at most `reach`;
    elsewhere it may be larger than the true distance (inf where no segment
    is within `reach`), which is all the same beyond the last criterion.
    xs and ys are ascending."""
    import numpy as np

    best = np.full((len(ys), len(xs)), np.inf)       # squared distance
    for (ax, ay), (bx, by) in zip(points, points[1:]):
        i0, i1, j0, j1 = _segment_window(xs, ys, ax, ay, bx, by, reach)
        if i0 >= i1 or j0 >= j1:
            continue
        # Offsets of the nodes from A, by column and by row: the terms that
        # depend on one coordinate only are worked on the axes, not the grid.
        px, py = xs[i0:i1] - ax, ys[j0:j1] - ay
        dx, dy = bx - ax, by - ay
        seg2 = dx * dx + dy * dy
        if seg2 == 0:
            d2 = (py * py)[:, None] + (px * px)[None, :]
        else:
            # t: the nearest point A + t (B - A), clipped to the segment.
            t = (py * (dy / seg2))[:, None] + (px * (dx / seg2))[None, :]
            np.clip(t, 0.0, 1.0, out=t)
            d2 = t * dx
            np.subtract(px[None, :], d2, out=d2)     # x offset from that point
            np.multiply(t, dy, out=t)
            np.subtract(py[:, None], t, out=t)       # y offset
            np.multiply(d2, d2, out=d2)
            np.multiply(t, t, out=t)
            d2 += t
        part = best[j0:j1, i0:i1]
        np.minimum(part, d2, out=part)
    return np.sqrt(best, out=best)


def length_within(xs, ys, points, reach):
    """Length of the polyline through `points` within `reach` of every grid
    node (xs[None, :], ys[:, None]): the length inside a circle of radius
    `reach` centred on the node. Exact: for each segment A + t (B - A), the
    roots of |A + t (B - A) - P|^2 = reach^2 clipped to [0, 1] bound the part
    inside the circle. xs and ys are ascending."""
    import numpy as np

    total = np.zeros((len(ys), len(xs)))
    for (ax, ay), (bx, by) in zip(points, points[1:]):
        dx, dy = bx - ax, by - ay
        a = dx * dx + dy * dy
        if a == 0:
            continue        # a repeated vertex has no length
        # Nodes further than `reach` from the segment have none of it in
        # their circle, so only the box around it is worked.
        i0, i1, j0, j1 = _segment_window(xs, ys, ax, ay, bx, by, reach)
        if i0 >= i1 or j0 >= j1:
            continue
        fx, fy = ax - xs[i0:i1], ay - ys[j0:j1]
        # b = 2 (F . D), c = |F|^2 - reach^2, with F = A - P; the roots are
        # t = (-b -/+ sqrt(b^2 - 4 a c)) / 2a.
        neg_b = (fy * (-2.0 * dy))[:, None] + (fx * (-2.0 * dx))[None, :]
        root = (fy * fy)[:, None] + (fx * fx - reach * reach)[None, :]
        root *= -4.0 * a
        root += neg_b * neg_b
        # Where the discriminant is not positive the root is zero, so t1 =
        # t2 and the segment adds no length.
        np.maximum(root, 0.0, out=root)
        np.sqrt(root, out=root)
        t1 = neg_b - root
        t2 = np.add(neg_b, root, out=neg_b)
        for t in (t1, t2):
            t *= 1.0 / (2.0 * a)
            np.clip(t, 0.0, 1.0, out=t)
        t2 -= t1
        t2 *= math.sqrt(a)
        total[j0:j1, i0:i1] += t2
    return total


def spread_risk_at(xs, ys, points, rows: Sequence[tuple]):
    """Risk (/yr) at every grid node (xs[None, :], ys[:, None]) from a spread
    polyline source with rows [(reach, frequency for the whole line), ...];
    see the module docstring for the rule. Lengths in any one unit; xs and
    ys ascending."""
    import numpy as np

    length = line_length(points)
    risk = np.zeros((len(ys), len(xs)))
    for reach, freq in rows:
        within = length_within(xs, ys, points, reach)
        within *= freq / length
        risk += within
    return risk


def _sources(contour_objs: list, sf: float):
    """The usable risk sources among `contour_objs`, with distances in
    pixels: a list of dicts (points, rows sorted by distance, spread,
    length_px), the names of those left out, and the position in
    `contour_objs` of the last usable one (-1 if none)."""
    sources = []
    skipped: List[str] = []
    top = -1
    for n, obj in enumerate(contour_objs):
        if obj.kind not in RISK_KINDS:
            continue
        point = obj.kind == "point_risk_contour"
        spread = obj.spread and not point
        used = obj.points[:1] if point else obj.points
        pts = [(float(x), float(y)) for x, y in used]
        length_px = line_length(pts)
        if (levels_error(obj.levels, spread) or len(pts) < (1 if point else 2)
                or (spread and length_px <= 0)):
            skipped.append(obj.name or obj.default_name())
            continue
        rows = sorted((float(lv["distance"]) / sf, float(lv["risk"])) for lv in obj.levels)
        sources.append({"points": pts, "rows": rows, "spread": spread,
                        "length_px": length_px})
        top = n
    return sources, skipped, top


def risk_grid(contour_objs: list, scale_factor: float):
    """The summed risk (/yr) of the risk contours among `contour_objs` on
    the grid: (xs, ys, total) with total[j, i] at (xs[i], ys[j]) in image
    pixels, or None if there is no usable source. `scale_factor` is world
    units per pixel."""
    sf = scale_factor if scale_factor and scale_factor > 0 else 1.0
    sources, _, _ = _sources(contour_objs, sf)
    if not sources:
        return None
    return _grid(sources)


def _bounds(src, axis: int) -> tuple:
    """The extent of one source along `axis` (0 x, 1 y): its points, out to
    its furthest reach, in pixels."""
    reach = src["rows"][-1][0]
    values = [p[axis] for p in src["points"]]
    return min(values) - reach, max(values) + reach


def _cell_step(span: float) -> int:
    """The ladder step n of the cell for sources spanning `span` px on the
    longer side; the cell is 2**(n / _CELL_STEPS_PER_OCTAVE) px."""
    return math.floor(_CELL_STEPS_PER_OCTAVE * math.log2(span / MAX_CELLS_LONG_SIDE))


# Each source's risk on its part of the lattice: key -> (i0, j0, values).
_cache: "OrderedDict[tuple, tuple]" = OrderedDict()
_cache_bytes = 0


def _contribution(src, step: int):
    """The risk (/yr) of one source on the lattice of ladder step `step`:
    (i0, j0, values), values[j, i] at node (i0 + i, j0 + j), i.e. at
    ((i0 + i) cell, (j0 + j) cell) px, covering every node within the
    source's reach. Kept for reuse, so the arrays are read-only."""
    import numpy as np

    global _cache_bytes
    key = (step, src["spread"], tuple(src["points"]), tuple(src["rows"]))
    hit = _cache.get(key)
    if hit is not None:
        _cache.move_to_end(key)
        return hit

    cell = 2.0 ** (step / _CELL_STEPS_PER_OCTAVE)
    (x0, x1), (y0, y1) = _bounds(src, 0), _bounds(src, 1)
    i0, i1 = math.ceil(x0 / cell), math.floor(x1 / cell) + 1
    j0, j1 = math.ceil(y0 / cell), math.floor(y1 / cell) + 1
    wx, wy = np.arange(i0, i1) * cell, np.arange(j0, j1) * cell
    pts, rows = src["points"], src["rows"]
    if src["spread"]:
        values = spread_risk_at(wx, wy, pts, rows)
    else:
        if len(pts) == 1:
            dist = (wy - pts[0][1]) ** 2
            dist = dist[:, None] + ((wx - pts[0][0]) ** 2)[None, :]
            np.sqrt(dist, out=dist)
        else:
            dist = _distance_to_polyline(wx, wy, pts, rows[-1][0])
        values = risk_at(dist, rows)
    values.flags.writeable = False

    entry = (i0, j0, values)
    _cache[key] = entry
    _cache_bytes += values.nbytes
    while _cache_bytes > _CACHE_BYTES and len(_cache) > 1:
        _cache_bytes -= _cache.popitem(last=False)[1][2].nbytes
    return entry


def _grid(sources):
    import numpy as np

    x0 = min(_bounds(s, 0)[0] for s in sources)
    x1 = max(_bounds(s, 0)[1] for s in sources)
    y0 = min(_bounds(s, 1)[0] for s in sources)
    y1 = max(_bounds(s, 1)[1] for s in sources)
    step = _cell_step(max(x1 - x0, y1 - y0))
    cell = 2.0 ** (step / _CELL_STEPS_PER_OCTAVE)
    parts = [_contribution(src, step) for src in sources]

    i_lo = min(i0 for i0, _, _ in parts) - _PAD_CELLS
    i_hi = max(i0 + v.shape[1] for i0, _, v in parts) + _PAD_CELLS
    j_lo = min(j0 for _, j0, _ in parts) - _PAD_CELLS
    j_hi = max(j0 + v.shape[0] for _, j0, v in parts) + _PAD_CELLS
    xs = np.arange(i_lo, i_hi) * cell
    ys = np.arange(j_lo, j_hi) * cell
    total = np.zeros((len(ys), len(xs)))
    for i0, j0, values in parts:
        rows, cols = values.shape
        total[j0 - j_lo:j0 - j_lo + rows, i0 - i_lo:i0 - i_lo + cols] += values
    return xs, ys, total


# The 2D node coordinates of the last grid traced: (key, X, Y). contourpy
# needs them, and they stay the same while sources change inside the extent;
# making them anew costs about a third of setting up a trace.
_mesh: Optional[tuple] = None


def _coordinates(xs, ys) -> tuple:
    """np.meshgrid(xs, ys), reused while the grid is the same. Read-only."""
    import numpy as np

    global _mesh
    key = (len(xs), len(ys), float(xs[0]), float(ys[0]), float(xs[-1]), float(ys[-1]))
    if _mesh is None or _mesh[0] != key:
        x2, y2 = np.meshgrid(xs, ys)
        x2.flags.writeable = y2.flags.writeable = False
        _mesh = (key, x2, y2)
    return _mesh[1], _mesh[2]


def _lowest_decade(src) -> int:
    """The lowest decade exponent worth tracing for one source.

    Criteria: the lowest decade at or above the smallest risk given. Below
    it the risk only steps to zero past the last distance, so a lower line
    would trace that step, not a level of risk.

    Spread rows: the highest decade at or below the smallest row's peak,
    lambda_i * min(L, 2 d_i). Spread risk falls smoothly to zero at the edge
    of each circle, so the decade below a peak is a real line; rounding the
    peak up instead would leave a lone section with no line at all.
    """
    if not src["spread"]:
        lowest = min(risk for _, risk in src["rows"])
        return math.ceil(math.log10(lowest) - _LEVEL_TOLERANCE_DECADES)
    length = src["length_px"]
    peak = min(freq / length * min(length, 2.0 * reach) for reach, freq in src["rows"])
    return math.floor(math.log10(peak) + _LEVEL_TOLERANCE_DECADES)


def build_risk_groups(contour_objs: list, scale_factor: float,
                      ramp: Sequence[str], width: float = DEFAULT_CONTOUR_WIDTH) -> list:
    """The summed risk of the risk contours among `contour_objs`, as groups
    in the format contours.build_contour_groups gives:

        {"reference": "1E-04/yr", "color": "#rrggbb", "width": float,
         "polygons": [(line, []), ...], "top": int, "risk": True,
         "key": "decade:<exponent>"}

    each line an (n, 2) numpy array of x, y in image pixels (contourpy's
    own, unconverted: the canvas draws straight from it), one group per decade from
    the highest total risk down to the lowest decade
    any source sets (_lowest_decade), highest first. "top" is the position in
    `contour_objs` of the last risk source, at whose layer the lines are
    drawn. Objects of other kinds are skipped.

    "risk" marks them for the risk legend. A note group with no colour and
    no lines follows if any source was left out because its rows are
    invalid (levels_error), naming them.

    Distances (world units) convert to pixels via `scale_factor` (world
    units per pixel). `ramp` colours the decades (decade_color); `width`
    is their stroke width in pixels, one for the page (PageMarkup).
    """
    import numpy as np
    import contourpy

    sf = scale_factor if scale_factor and scale_factor > 0 else 1.0
    sources, skipped, top = _sources(contour_objs, sf)

    notes = [{"reference": "Not included, invalid criteria: " + ", ".join(skipped),
              "color": "", "width": 0.0, "polygons": [], "top": max(top, 0), "risk": True,
              "key": "note:skipped"}] if skipped else []
    if not sources:
        return notes
    xs, ys, total = _grid(sources)
    peak = float(total.max())
    if peak <= 0:
        return notes

    k_low = min(_lowest_decade(src) for src in sources)
    k_high = math.floor(math.log10(peak) + _LEVEL_TOLERANCE_DECADES)

    # Trace on log10 of the sum, which varies about linearly with distance
    # between criteria, so the straight-line interpolation inside each cell
    # is close. Zero risk takes a value below every traced level.
    log_total = np.full(total.shape, k_low - 2.0)
    np.log10(total, out=log_total, where=total > 0)
    gen = contourpy.contour_generator(*_coordinates(xs, ys), log_total, line_type="Separate")

    groups = []
    for k in range(k_high, k_low - 1, -1):
        lines = gen.lines(k - _LEVEL_TOLERANCE_DECADES)
        polygons = [(line, []) for line in lines if len(line) >= 2]
        if not polygons:
            continue
        groups.append({"reference": decade_label(k), "color": decade_color(k, ramp),
                       "width": width, "polygons": polygons, "top": top,
                       "risk": True, "key": f"decade:{k}"})
    return groups + notes
