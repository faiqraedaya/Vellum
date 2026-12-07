"""Page calibration: the transform between image pixels and world
coordinates, and calibration from points of known coordinates.

The transform is a similarity (uniform scale, rotation, translation):

    u = (x - x0, -(y - y0))                  image offset, y flipped to point up
    W = W0 + s * R(theta) * u

where (x0, y0) is the origin in image pixels, W0 its world coordinates, s the
scale in world units per pixel and theta the anticlockwise angle from the
page's x axis to the world x axis (so a plan drawn with grid north 30 deg
clockwise of page-up has theta = 30 deg). One scale serves both axes, so a
drawing stretched unevenly (a distorted scan) cannot be fitted; a check
point shows how far off such a drawing is.
"""
import math
from typing import Sequence, Tuple

XY = Sequence[float]


def img_to_world(pt: XY, origin: XY, origin_world: XY, scale_factor: float,
                 rotation_deg: float = 0.0) -> Tuple[float, float]:
    """World coordinates of the image point `pt`."""
    ux, uy = pt[0] - origin[0], -(pt[1] - origin[1])
    c, s = math.cos(math.radians(rotation_deg)), math.sin(math.radians(rotation_deg))
    return (origin_world[0] + scale_factor * (c * ux - s * uy),
            origin_world[1] + scale_factor * (s * ux + c * uy))


def world_to_img(w: XY, origin: XY, origin_world: XY, scale_factor: float,
                 rotation_deg: float = 0.0) -> Tuple[float, float]:
    """Image point of the world coordinates `w`; the inverse of
    img_to_world. `scale_factor` must be positive."""
    dx, dy = (w[0] - origin_world[0]) / scale_factor, (w[1] - origin_world[1]) / scale_factor
    c, s = math.cos(math.radians(rotation_deg)), math.sin(math.radians(rotation_deg))
    ux, uy = c * dx + s * dy, -s * dx + c * dy
    return origin[0] + ux, origin[1] - uy


def from_two_points(p1: XY, p2: XY, w1: XY, w2: XY) -> Tuple[float, float, float]:
    """Calibration from two image points and their known world coordinates,
    as (pixel_distance, real_distance, rotation_deg). With the origin at
    `p1` = `w1`, it maps `p2` onto `w2` exactly.

    Raises ValueError if the image points or the world points coincide.
    """
    ux, uy = p2[0] - p1[0], -(p2[1] - p1[1])
    wx, wy = w2[0] - w1[0], w2[1] - w1[1]
    pixel_distance, real_distance = math.hypot(ux, uy), math.hypot(wx, wy)
    if pixel_distance == 0:
        raise ValueError("The two calibration points are at the same place on the page.")
    if real_distance == 0:
        raise ValueError("The two calibration points have the same coordinates.")
    rotation = math.degrees(math.atan2(wy, wx) - math.atan2(uy, ux))
    # Keep the angle in (-180, 180] so it reads naturally.
    rotation = (rotation + 180.0) % 360.0 - 180.0
    if rotation == -180.0:
        rotation = 180.0
    return pixel_distance, real_distance, rotation


def check_error(predicted: XY, known: XY, baseline: float) -> Tuple[float, float]:
    """How far a check point lands from its known coordinates: (distance in
    world units, that distance as a percentage of `baseline`, the distance
    between the two calibration points)."""
    err = math.hypot(predicted[0] - known[0], predicted[1] - known[1])
    return err, (100.0 * err / baseline if baseline > 0 else float("inf"))
