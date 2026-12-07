"""Measurement maths for markups: lengths, polygon area and perimeter, angles
and ellipse circumference and area.

Points are (x, y) image pixels. `scale_factor` is world units per pixel
(ScaleInfo.scale_factor), so lengths come out in world units and areas in
world units squared. The image y axis points down, which flips the sign of
the shoelace sum but not the area, so areas are taken as absolute values.
"""
import math
from typing import Sequence, Tuple

XY = Sequence[float]


# Significant figures shown in labels; exports keep full precision.
LABEL_SIG_FIGS = 4


def format_sig(value: float, sig: int = LABEL_SIG_FIGS) -> str:
    """`value` rounded to `sig` significant figures in plain notation with
    thousands separators, never scientific: 12345.6 -> "12,350",
    0.00012346 -> "0.0001235". Trailing zeros after the point are dropped,
    as the earlier "g" format did."""
    if value == 0 or not math.isfinite(value):
        return f"{value:g}"
    decimals = sig - 1 - math.floor(math.log10(abs(value)))
    rounded = round(value, decimals)
    # Rounding can carry into a new digit (9999.6 -> 10,000), which needs
    # one decimal fewer; recompute from the rounded value.
    decimals = sig - 1 - math.floor(math.log10(abs(rounded)))
    rounded = round(rounded, decimals)
    if decimals <= 0:
        return f"{rounded:,.0f}"
    return f"{rounded:,.{decimals}f}".rstrip("0").rstrip(".")


def polyline_length(points: Sequence[XY], scale_factor: float) -> float:
    """Total length of the open path through `points`, in world units. A
    line is a two-point path."""
    return sum(math.hypot(b[0] - a[0], b[1] - a[1])
               for a, b in zip(points, points[1:])) * scale_factor


def polygon_area_perimeter(points: Sequence[XY], scale_factor: float) -> Tuple[float, float]:
    """(area, perimeter) of the closed polygon through `points`, in world
    units squared and world units.

    Area by the shoelace formula, valid for simple (non-self-intersecting)
    polygons; a self-intersecting outline gives the net signed area of its
    loops, not the area enclosed.
    """
    n = len(points)
    if n < 3:
        return 0.0, 0.0
    twice_area = sum(points[i][0] * points[(i + 1) % n][1]
                     - points[(i + 1) % n][0] * points[i][1] for i in range(n))
    closed = list(points) + [points[0]]
    return abs(twice_area) / 2.0 * scale_factor ** 2, polyline_length(closed, scale_factor)


def angle_deg(p1: XY, vertex: XY, p2: XY) -> float:
    """Inside angle p1-vertex-p2 in degrees, 0 to 180. 0 if either arm has
    zero length."""
    v1x, v1y = p1[0] - vertex[0], p1[1] - vertex[1]
    v2x, v2y = p2[0] - vertex[0], p2[1] - vertex[1]
    mag = math.hypot(v1x, v1y) * math.hypot(v2x, v2y)
    if mag == 0:
        return 0.0
    # Clamped because rounding can push the cosine just past +-1.
    cos = max(-1.0, min(1.0, (v1x * v2x + v1y * v2y) / mag))
    return math.degrees(math.acos(cos))


def ellipse_circumference(a: float, b: float) -> float:
    """Circumference of an ellipse with semi-axes `a` and `b`.

    Ramanujan's second approximation: S. Ramanujan, "Modular equations and
    approximations to pi", Quarterly Journal of Mathematics 45 (1914),
    pp. 350-372. TODO: verify the equation number in the paper.

        C = pi (a + b) (1 + 3h / (10 + sqrt(4 - 3h))),  h = (a - b)^2 / (a + b)^2

    Valid for any a, b >= 0. Exact for a circle; the error grows with
    eccentricity to at most -0.04 % for a flat ellipse (b = 0 gives
    14 pi a / 11 against the exact 4a).
    """
    if a < 0 or b < 0:
        raise ValueError(f"Ellipse semi-axes must not be negative: a={a}, b={b}")
    if a + b == 0:
        return 0.0
    h = (a - b) ** 2 / (a + b) ** 2
    return math.pi * (a + b) * (1 + 3 * h / (10 + math.sqrt(4 - 3 * h)))


def ellipse_measures(corner0: XY, corner1: XY, scale_factor: float) -> dict:
    """Measures of the axis-aligned ellipse inscribed in the box between two
    opposite corners: circumference, major and minor diameters and area, in
    world units (area in world units squared)."""
    a = abs(corner0[0] - corner1[0]) / 2.0 * scale_factor
    b = abs(corner0[1] - corner1[1]) / 2.0 * scale_factor
    return {
        "circumference": ellipse_circumference(a, b),
        "diameter_major": 2.0 * max(a, b),
        "diameter_minor": 2.0 * min(a, b),
        "area": math.pi * a * b,
    }
