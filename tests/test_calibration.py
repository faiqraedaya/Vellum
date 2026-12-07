"""Two-point calibration and the image-world transform, against hand
calculations on a 3-4-5 triangle and a 90 deg rotated grid."""
import pytest

from vellum.core.calibration import check_error, from_two_points, img_to_world, world_to_img

TOL = 1e-9


def test_unrotated_matches_old_transform():
    # The transform before rotation: (x - x0) * s + X0, -(y - y0) * s + Y0.
    w = img_to_world((130, 60), (100, 100), (500, 200), 0.5)
    assert w == pytest.approx(((130 - 100) * 0.5 + 500, -(60 - 100) * 0.5 + 200), abs=TOL)


def test_two_points_aligned_grid():
    # Image points 50 px apart along page x; world points 25 m apart along X.
    px, real, rot = from_two_points((0, 0), (50, 0), (1000, 2000), (1025, 2000))
    assert (px, real) == pytest.approx((50.0, 25.0), abs=TOL)
    assert rot == pytest.approx(0.0, abs=TOL)


def test_two_points_rotated_grid():
    # Page right (+x) is world north (+Y), so world east points down the
    # page: theta = atan2(20, 0) - atan2(0, 40) = 90 deg.
    p1, p2 = (100, 100), (140, 100)          # 40 px to the right
    w1, w2 = (500.0, 800.0), (500.0, 820.0)  # 20 m north
    px, real, rot = from_two_points(p1, p2, w1, w2)
    assert (px, real, rot) == pytest.approx((40.0, 20.0, 90.0), abs=TOL)
    s = real / px
    assert img_to_world(p2, p1, w1, s, rot) == pytest.approx(w2, abs=TOL)
    # 30 px up the page (y smaller) is then 15 m west (-X).
    assert img_to_world((100, 70), p1, w1, s, rot) == pytest.approx((485.0, 800.0), abs=TOL)


def test_two_points_3_4_5():
    # Image offset (30, -40) px, i.e. 50 px up and to the right; world
    # offset (0, 100) m due north. Scale 2 m/px. The page vector points at
    # atan2(40, 30) = 53.13 deg, north is 90 deg, so theta = 36.87 deg.
    px, real, rot = from_two_points((0, 0), (30, -40), (0, 0), (0, 100))
    assert (px, real) == pytest.approx((50.0, 100.0), abs=TOL)
    assert rot == pytest.approx(36.869897645844, abs=1e-9)


@pytest.mark.parametrize("rot", [0.0, 36.87, -120.0, 180.0])
def test_round_trip(rot):
    args = ((12.5, -3.0), (1000.0, 5000.0), 0.37, rot)
    for pt in [(0, 0), (250.5, 91.25), (-40, 300)]:
        back = world_to_img(img_to_world(pt, *args), *args)
        assert back == pytest.approx(pt, abs=1e-9)


def test_coincident_points_rejected():
    with pytest.raises(ValueError):
        from_two_points((5, 5), (5, 5), (0, 0), (1, 1))
    with pytest.raises(ValueError):
        from_two_points((0, 0), (5, 5), (1, 1), (1, 1))


def test_check_error():
    # Predicted 3 m east and 4 m north of known: 5 m off on a 200 m baseline.
    err, pct = check_error((103, 204), (100, 200), 200.0)
    assert err == pytest.approx(5.0, abs=TOL)
    assert pct == pytest.approx(2.5, abs=TOL)
