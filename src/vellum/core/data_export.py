"""Rows for the measurement data export (CSV, JSON, clipboard).

Each row carries everything needed to trace a number back to its source:
the document and page, the page's calibration and check point, every
measurement in its own column at full precision, and contour levels as
separate fields. Numbers are written as Python floats (full precision); the
rounded, human-readable form is in the "measurements" column.
"""
from typing import Callable, List, Optional, Sequence, Tuple

from .models import DiagramObject, ScaleInfo

# Measurement columns, from the keys of DiagramObject.measures. Lengths are
# in the row's unit, areas in that unit squared, angles in degrees.
MEASURE_FIELDS = ("length", "perimeter", "area", "circumference",
                  "diameter_major", "diameter_minor", "angle")

FIELDNAMES = [
    "document", "page", "type", "name", "timestamp",
    "unit", "value", *MEASURE_FIELDS, "measurements",
    "level_references", "level_distances", "level_colors",
    "calibrated", "scale_pixel_distance", "scale_real_distance", "scale_unit",
    "origin_image_x", "origin_image_y", "origin_world_x", "origin_world_y",
    "rotation_deg", "check_error", "check_error_pct",
    "world_points", "image_points",
]

_CONTOUR_KINDS = ("polyline_contour", "point_contour")


def _points(pts: Sequence[Tuple[float, float]]) -> str:
    return "; ".join(f"({float(x)!r},{float(y)!r})" for x, y in pts)


def rows(objects: List[DiagramObject], *, document: str, page: str, scale: ScaleInfo,
         origin_image: Tuple[float, float], origin_world: Tuple[float, float],
         rotation_deg: float, check: Optional[Tuple[float, float]],
         to_world: Callable[[float, float], Tuple[float, float]]) -> List[dict]:
    """One export row per object on a page. `check` is the check point's
    (error, percent) or None; `to_world` maps image pixels to world
    coordinates with the page's calibration."""
    calibration = {
        "calibrated": "yes" if scale.is_calibrated else "no",
        "scale_pixel_distance": scale.pixel_distance,
        "scale_real_distance": scale.real_distance,
        "scale_unit": scale.unit,
        "origin_image_x": origin_image[0], "origin_image_y": origin_image[1],
        "origin_world_x": origin_world[0], "origin_world_y": origin_world[1],
        "rotation_deg": rotation_deg,
        "check_error": check[0] if check else "",
        "check_error_pct": check[1] if check else "",
    }
    out = []
    for obj in objects:
        has_value = obj.kind not in ("point", *_CONTOUR_KINDS)
        row = {
            "document": document, "page": page,
            "type": obj.kind, "name": obj.name, "timestamp": obj.timestamp,
            "unit": obj.unit if has_value else "",
            "value": obj.value if has_value else "",
            **{f: obj.measures.get(f, "") if has_value else "" for f in MEASURE_FIELDS},
            "measurements": obj._measure_inline() if has_value else "",
            "level_references": "; ".join(str(lv.get("reference", "")) for lv in obj.levels),
            "level_distances": "; ".join(repr(float(lv.get("distance", 0.0) or 0.0))
                                         for lv in obj.levels),
            "level_colors": "; ".join(str(lv.get("color", "")) for lv in obj.levels),
            **calibration,
            "world_points": _points([to_world(x, y) for x, y in obj.points]),
            "image_points": _points(obj.points),
        }
        out.append(row)
    return out
