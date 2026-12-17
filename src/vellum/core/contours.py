"""Risk-contour geometry: offset (buffer) a polyline/point by a distance and
merge same-reference contours from different objects into a single outer
boundary.

All geometry is computed in *image* coordinates with distances in *pixels*.
Built on shapely (buffer = Minkowski sum with a disk = rounded offset; and
unary_union = merge overlapping shapes into one outer boundary).
"""
from typing import List, Tuple

# shapely is imported inside the functions that use it: it pulls in NumPy,
# which costs up to a second at startup and is only needed once a contour
# is drawn.

# Number of segments per quarter circle when buffering (smoothness of arcs).
# Each segment is a chord, so the drawn boundary lies inside the true one by
# at most r (1 - cos(pi / (4 * 16))) = 0.120 % of the contour distance r
# (6 cm at 50 m): slightly non-conservative, and well within the accuracy
# of a scaled drawing. Straight runs of a polyline contour are exact.
_QUAD_SEGS = 16

# Stroke width used when a contour level doesn't define its own.
DEFAULT_CONTOUR_WIDTH = 2.0

# (exterior, interiors): exterior is a list of (x, y); interiors is a list of
# rings, each a list of (x, y).
Polygon = Tuple[List[Tuple[float, float]], List[List[Tuple[float, float]]]]


def level_geometry(kind: str, points_img: list, dist_px: float):
    """Return a shapely geometry for one contour level, or None if it can't be
    built (too few points, non-positive distance)."""
    from shapely.geometry import LineString, Point as SPoint

    if dist_px <= 0:
        return None
    try:
        if kind == "point_contour":
            if not points_img:
                return None
            x, y = points_img[0]
            return SPoint(x, y).buffer(dist_px, quad_segs=_QUAD_SEGS)
        if kind == "polyline_contour":
            if len(points_img) < 2:
                return None
            line = LineString([(p[0], p[1]) for p in points_img])
            return line.buffer(
                dist_px, quad_segs=_QUAD_SEGS,
                cap_style="round", join_style="round",
            )
    except Exception:
        return None
    return None


def _geom_to_polygons(geom) -> List[Polygon]:
    """Flatten a (possibly Multi) shapely polygonal geometry to our format."""
    if geom is None or geom.is_empty:
        return []
    out: List[Polygon] = []
    geoms = getattr(geom, "geoms", None)
    parts = list(geoms) if geoms is not None else [geom]
    for part in parts:
        if getattr(part, "geom_type", "") != "Polygon":
            continue
        exterior = [(x, y) for x, y in part.exterior.coords]
        interiors = [[(x, y) for x, y in ring.coords] for ring in part.interiors]
        out.append((exterior, interiors))
    return out


def _ref_key(reference: str) -> str:
    """Normalize a reference label so contours that mean the same thing merge
    despite trivial formatting differences (case and runs of whitespace).
    e.g. '1E-03', '1e-03' and '1E-03  LSIR' / '1E-03 LSIR' match accordingly."""
    return " ".join(str(reference).split()).casefold()


def _level_style(level: dict) -> Tuple[str, float]:
    return level.get("color", "") or "", float(level.get("width", 0.0) or 0.0)


def unify_styles(objects: list) -> List[str]:
    """Give every contour level that shares a reference (as _ref_key
    matches them) one colour and width across `objects`: the first level
    met for each reference sets them. Pass the objects in priority order
    (an edited object first; a newly drawn one last, so it takes the
    document's existing style). Returns the references whose levels had
    different styles before, for a warning; empty if none did."""
    styles: dict = {}
    clashes: dict = {}
    for obj in objects:
        if obj.is_risk_contour:
            continue    # no reference: coloured by decade (core.risk)
        for level in obj.levels:
            key = _ref_key(level.get("reference", ""))
            style = _level_style(level)
            if key not in styles:
                styles[key] = style
            elif styles[key] != style:
                clashes.setdefault(key, str(level.get("reference", "")).strip())
            color, width = styles[key]
            level["color"] = color
            if width > 0:
                level["width"] = width
            else:
                level.pop("width", None)
    return list(clashes.values())


def build_contour_groups(contour_objs: list, scale_factor: float,
                         default_color: str = "") -> list:
    """Group contour levels across all contour objects by reference label,
    union each group, and return an ordered list of the following (risk
    contours, which core.risk sums instead, are skipped):

        {"reference": str, "color": "#rrggbb", "width": float,
         "polygons": [Polygon, ...], "top": int, "key": "ref:<normalized>"}

    "top" is the position in `contour_objs` of the last object that adds to
    the group: the merged boundary is drawn at that object's layer.

    Matching is case-insensitive and whitespace-normalized (see `_ref_key`), so
    contours sharing the same label merge into one outer boundary even if typed
    with different case/spacing. Distances (world units) are converted to pixels
    via `scale_factor` (world units per pixel). The displayed reference, color
    and stroke width for a group come from the first level that defines it
    (insertion order), so the legend maps reference -> one color/width.
    """
    from shapely.ops import unary_union

    sf = scale_factor if scale_factor and scale_factor > 0 else 1.0

    order: List[str] = []   # group keys, in first-seen order
    geoms: dict = {}        # key -> [shapely geoms]
    display: dict = {}      # key -> first-seen reference label (for the legend)
    colors: dict = {}       # key -> color of first level seen
    widths: dict = {}       # key -> stroke width of first level seen
    tops: dict = {}         # key -> position of the last object adding to it

    for n, obj in enumerate(contour_objs):
        if obj.is_risk_contour:
            continue    # summed, not merged: see core.risk
        for level in obj.levels:
            ref = str(level.get("reference", "")).strip()
            key = _ref_key(ref)
            dist_world = float(level.get("distance", 0.0) or 0.0)
            dist_px = dist_world / sf
            geom = level_geometry(obj.kind, obj.points, dist_px)
            if geom is None:
                continue
            if key not in geoms:
                geoms[key] = []
                display[key] = ref
                # A level normally carries its own colour. The fallback is
                # passed in rather than named here: core computes geometry and
                # has no opinion about how it is drawn.
                colors[key] = level.get("color") or default_color
                w = float(level.get("width", 0.0) or 0.0)
                widths[key] = w if w > 0 else DEFAULT_CONTOUR_WIDTH
                order.append(key)
            geoms[key].append(geom)
            tops[key] = n

    groups = []
    for key in order:
        merged = unary_union(geoms[key])
        polygons = _geom_to_polygons(merged)
        if not polygons:
            continue
        groups.append({
            "reference": display[key],
            "color": colors[key],
            "width": widths[key],
            "polygons": polygons,
            "top": tops[key],
            "key": "ref:" + key,
        })
    return groups
