import cv2
import pytest

from sisucutai.equirect import aim, projection_map, rays


def test_virtual_camera_wraps_at_the_longitude_seam():
    keys = [
        {"t": 0, "yaw": 170, "pitch": 0, "fov": 100, "ease": "linear"},
        {"t": 2, "yaw": -170, "pitch": 20, "fov": 100},
    ]
    size = (5, 3)
    directions = rays(size, 100)
    centers = []
    for time in (0, 0.5, 1, 1.5, 2):
        fixed, fractions = projection_map(directions, aim(keys, time), 360, 180)
        longitude, latitude = cv2.convertMaps(fixed, fractions, cv2.CV_32FC1)
        centers.append(((longitude[1, 2] + .5) % 360, latitude[1, 2] + .5))
    assert [x for x, _ in centers] == pytest.approx([350, 355, 0, 5, 10], abs=.04)
    assert [y for _, y in centers] == pytest.approx([90, 85, 80, 75, 70], abs=.04)
