"""Measurement maths, checked against hand calculations.

The ellipse reference is the exact circumference 4a E(e), with E the complete
elliptic integral of the second kind, integrated numerically here so the
check does not rely on the approximation under test.
"""
import math

import pytest

from vellum.core.measure import (
    angle_deg, ellipse_circumference, ellipse_measures, format_sig,
    polygon_area_perimeter, polyline_length,
)
from vellum.core.models import DiagramObject, ScaleInfo


def _exact_ellipse_circumference(a: float, b: float, n: int = 20000) -> float:
    """4a * integral_0^(pi/2) sqrt(1 - e^2 sin^2 t) dt, by Simpson's rule
    (n even). The integrand is smooth, so this converges far below 1e-9."""
    a, b = max(a, b), min(a, b)
    e2 = 1 - (b / a) ** 2
    h = (math.pi / 2) / n
    f = [math.sqrt(1 - e2 * math.sin(i * h) ** 2) for i in range(n + 1)]
    s = f[0] + f[-1] + 4 * sum(f[1:-1:2]) + 2 * sum(f[2:-1:2])
    return 4 * a * s * h / 3


def test_line_length_3_4_5():
    # 3-4-5 triangle: 5 px; at 0.2 m/px that is 1.0 m.
    assert polyline_length([(0, 0), (3, 4)], 0.2) == pytest.approx(1.0, abs=1e-12)


def test_polyline_length_sums_segments():
    # 10 px right then 5 px down: 15 px; at 2 m/px, 30 m.
    assert polyline_length([(0, 0), (10, 0), (10, 5)], 2.0) == pytest.approx(30.0, abs=1e-12)


def test_rectangle_area_and_perimeter():
    # 4 x 3 px rectangle at 0.5 m/px: 2 m x 1.5 m, area 3 m2, perimeter 7 m.
    area, perim = polygon_area_perimeter([(0, 0), (4, 0), (4, 3), (0, 3)], 0.5)
    assert area == pytest.approx(3.0, abs=1e-12)
    assert perim == pytest.approx(7.0, abs=1e-12)


def test_polygon_area_ignores_winding():
    cw = [(0, 0), (0, 3), (4, 3), (4, 0)]
    ccw = list(reversed(cw))
    assert polygon_area_perimeter(cw, 1.0) == polygon_area_perimeter(ccw, 1.0)


def test_triangle_area():
    # Right triangle with legs 6 and 8 px: area 24 px2, perimeter 6 + 8 + 10.
    area, perim = polygon_area_perimeter([(0, 0), (6, 0), (0, 8)], 1.0)
    assert area == pytest.approx(24.0, abs=1e-12)
    assert perim == pytest.approx(24.0, abs=1e-12)


def test_polygon_needs_three_points():
    assert polygon_area_perimeter([(0, 0), (1, 1)], 1.0) == (0.0, 0.0)


@pytest.mark.parametrize("p1, p2, expected", [
    ((1, 0), (0, 1), 90.0),
    ((1, 0), (-1, 0), 180.0),
    ((1, 0), (1, 1), 45.0),
    ((1, 0), (2, 0), 0.0),
    # Reflex side is never reported: 270 deg one way is 90 deg the other.
    ((1, 0), (0, -1), 90.0),
])
def test_angle(p1, p2, expected):
    assert angle_deg(p1, (0, 0), p2) == pytest.approx(expected, abs=1e-9)


def test_angle_zero_length_arm():
    assert angle_deg((0, 0), (0, 0), (1, 0)) == 0.0


def test_circle_circumference_exact():
    # h = 0, so Ramanujan's formula reduces to 2 pi r exactly.
    assert ellipse_circumference(5.0, 5.0) == pytest.approx(10 * math.pi, rel=1e-15)


def test_ellipse_circumference_against_elliptic_integral():
    # a = 10, b = 5: exact circumference 48.4422 (4a E(e), e^2 = 0.75).
    # Ramanujan II is accurate to about 1e-9 relative at this eccentricity.
    exact = _exact_ellipse_circumference(10.0, 5.0)
    assert exact == pytest.approx(48.4422, abs=1e-4)
    assert ellipse_circumference(10.0, 5.0) == pytest.approx(exact, rel=1e-8)


def test_flat_ellipse_error_bound():
    # b = 0 is the worst case: 14 pi a / 11 against the exact 4a, -0.04 %.
    c = ellipse_circumference(1.0, 0.0)
    assert c == pytest.approx(14 * math.pi / 11, rel=1e-15)
    assert c / 4.0 - 1 == pytest.approx(-4.0e-4, abs=1e-5)


def test_ellipse_rejects_negative_axis():
    with pytest.raises(ValueError):
        ellipse_circumference(-1.0, 2.0)


def test_ellipse_measures_from_box():
    # Box 20 x 10 px at 0.5 m/px: semi-axes 5 m and 2.5 m.
    m = ellipse_measures((0, 0), (20, 10), 0.5)
    assert m["diameter_major"] == pytest.approx(10.0, abs=1e-12)
    assert m["diameter_minor"] == pytest.approx(5.0, abs=1e-12)
    assert m["area"] == pytest.approx(math.pi * 5 * 2.5, rel=1e-15)
    assert m["circumference"] == pytest.approx(
        _exact_ellipse_circumference(5.0, 2.5), rel=1e-8)


@pytest.mark.parametrize("value, expected", [
    (12345.6, "12,350"),          # was "1.235e+04" with the "g" format
    (1234567.0, "1,235,000"),
    (1234.5678, "1,235"),
    (123.456, "123.5"),
    (1.5, "1.5"),                 # trailing zeros dropped
    (2.0, "2"),
    (0.00012346, "0.0001235"),    # small values stay plain
    (9999.6, "10,000"),           # rounding carries into a new digit
    (-0.98765, "-0.9877"),
    (0.0, "0"),
])
def test_format_sig(value, expected):
    assert format_sig(value) == expected


def test_label_never_scientific():
    obj = DiagramObject(kind="polygon", unit="m",
                        measures={"area": 123456.0, "perimeter": 1500.0})
    assert obj.measurements() == [("Area", "123,500 m²"), ("Perimeter", "1,500 m")]


@pytest.mark.parametrize("scale, expected", [
    (ScaleInfo(1.0, 1.0, "px"), False),       # a new page
    (ScaleInfo(100.0, 5.0, ""), False),
    (ScaleInfo(0.0, 5.0, "m"), False),
    (ScaleInfo(100.0, 0.0, "m"), False),
    (ScaleInfo(100.0, 5.0, "m"), True),
])
def test_is_calibrated(scale, expected):
    assert scale.is_calibrated is expected


def test_uncalibrated_labels_say_so():
    line = DiagramObject(kind="distance", unit="px", measures={"length": 120.0})
    assert line.measurements() == [("Length", "120 px (uncalibrated)")]
    angle = DiagramObject(kind="angle", unit="°", measures={"angle": 45.0})
    assert angle.measurements() == [("Angle", "45.00°")]
