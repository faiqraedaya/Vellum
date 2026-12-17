"""Rows for the measurement data export (CSV, JSON, clipboard).

Each row carries everything needed to trace a number back to its source:
the document and page, the page's calibration and check point, every
measurement in its own column at full precision, and contour levels as
separate fields (a risk contour's risks in level_risks, per year). A risk
contour spread along its line also gives spread "yes", spread_line_length
(in scale_unit) and each row's frequency per unit length in level_lambdas
(/yr per unit). Numbers are written as Python floats (full precision); the
rounded, human-readable form is in the "measurements" column.
"""
from typing import Callable, List, Optional, Sequence, Tuple

from .models import CONTOUR_KINDS, DiagramObject, ScaleInfo
from .risk import line_length

# Measurement columns, from the keys of DiagramObject.measures. Lengths are
# in the row's unit, areas in that unit squared, angles in degrees.
MEASURE_FIELDS = ("length", "perimeter", "area", "circumference",
                  "diameter_major", "diameter_minor", "angle")

FIELDNAMES = [
    "document", "page", "type", "name", "timestamp",
    "unit", "value", *MEASURE_FIELDS, "measurements",
    "level_references", "level_distances", "level_risks", "level_colors",
    "spread", "spread_line_length", "level_lambdas",
    "calibrated", "scale_pixel_distance", "scale_real_distance", "scale_unit",
    "origin_image_x", "origin_image_y", "origin_world_x", "origin_world_y",
    "rotation_deg", "check_error", "check_error_pct",
    "world_points", "image_points",
]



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
        world = [to_world(x, y) for x, y in obj.points]
        spread = obj.kind == "polyline_risk_contour" and obj.spread
        length = line_length(world) if spread else 0.0
        has_value = obj.kind not in ("point", *CONTOUR_KINDS)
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
            "level_risks": "; ".join(repr(float(lv["risk"])) for lv in obj.levels
                                     if "risk" in lv),
            "level_colors": "; ".join(str(lv.get("color", "")) for lv in obj.levels),
            "spread": "yes" if spread else "",
            "spread_line_length": length if spread else "",
            "level_lambdas": "; ".join(repr(float(lv["risk"]) / length) for lv in obj.levels)
                             if spread and length > 0 else "",
            **calibration,
            "world_points": _points(world),
            "image_points": _points(obj.points),
        }
        out.append(row)
    return out
