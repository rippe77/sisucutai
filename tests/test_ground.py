"""Ground preview scheduling, bounded parallel matching and failure isolation."""
from threading import Event
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from sisucutai import ground
from sisucutai.core import ScoutError


@pytest.mark.parametrize("cpus,workers", [(None, 1), (1, 1), (2, 1), (4, 2), (6, 3), (8, 4), (64, 4)])
def test_cpu_budget(monkeypatch, cpus, workers):
    monkeypatch.setattr(ground.os, "process_cpu_count", lambda: cpus, raising=False)
    assert ground._workers() == workers


class Movie:
    def __init__(self, count, expected=None):
        self.frames = iter(range(count))
        self.count = count if expected is None else expected
        self.released = False

    def isOpened(self):
        return True

    def get(self, prop):
        return self.count if prop == cv2.CAP_PROP_FRAME_COUNT else 30000/1001

    def read(self):
        frame = next(self.frames, None)
        return frame is not None, frame

    def release(self):
        self.released = True


def test_match_order_odd_tail_and_worker_limit(monkeypatch):
    second = Event()
    def pair(a, b):
        assert b == a+1
        if a == 0:
            assert second.wait(5)
        if a == 2:
            second.set()
        return a

    monkeypatch.setattr(ground, "_pair", pair)
    movie = Movie(101)
    matches = ground._matches(movie, 2)
    assert next(matches) == (1, 0)
    assert movie.frames.__length_hint__() == 93
    assert list(matches) == [(i+1, i) for i in range(2, 100, 2)]


def test_parallel_measurement_matches_serial_and_restores_threads(monkeypatch):
    threads = cv2.getNumThreads()
    monkeypatch.setattr(ground, "_pair", lambda a, b: None if a % 10 == 0 else 6 + a/100)
    monkeypatch.setattr(cv2, "VideoCapture", lambda path: Movie(63))
    monkeypatch.setattr(ground, "_workers", lambda: 1)
    serial = ground.measure("test.mp4")
    monkeypatch.setattr(ground, "_workers", lambda: 4)
    assert serial and ground.measure("test.mp4") == serial
    movie = Movie(61, 63)
    monkeypatch.setattr(cv2, "VideoCapture", lambda path: movie)
    with pytest.raises(ScoutError, match="Incomplete"):
        ground.measure("test.mp4")
    assert movie.released and cv2.getNumThreads() == threads


def test_render_overlaps_previous_measurement_and_recovers(tmp_path, monkeypatch):
    measuring, rendered = Event(), Event()
    def render(cfg, asset, path):
        path.write_text(asset)
        assert len(list(path.parent.iterdir())) <= 2
        if asset == "B":
            assert measuring.wait(5)
            rendered.set()
            raise ScoutError("TOOL_ERROR", "Bad preview")

    def measure(path):
        asset = path.read_text()
        if asset == "A":
            measuring.set()
            assert rendered.wait(5)
        if asset == "C":
            raise cv2.error("Unreadable")
        return {0: asset}

    monkeypatch.setattr(ground, "_render", render)
    monkeypatch.setattr(ground, "measure", measure)
    results = list(ground.scan_many(SimpleNamespace(root=tmp_path), "ABCD"))
    assert [a for a, _, _ in results] == list("ABCD")
    assert [flow for _, flow, _ in results] == [{0: "A"}, None, None, {0: "D"}]
    assert isinstance(results[1][2], ScoutError) and isinstance(results[2][2], cv2.error)
    assert not list(tmp_path.iterdir())


def test_close_batch_removes_both_previews(tmp_path, monkeypatch):
    monkeypatch.setattr(ground, "_render", lambda cfg, a, path: path.touch())
    monkeypatch.setattr(ground, "measure", lambda path: {0: 2})
    scans = ground.scan_many(SimpleNamespace(root=tmp_path), "ABC")
    assert next(scans) == ("A", {0: 2}, None)
    scans.close()
    assert not list(tmp_path.iterdir())


def test_pair_measures_detail_along_both_axes():
    stripes = np.repeat(np.tile(np.array([140, 180], np.uint8), 32), 7)
    a = np.broadcast_to(stripes[None, :, None], (448, 448, 3)).copy()
    for frame in (a, a.transpose(1, 0, 2).copy()):
        assert ground._pair(frame, frame)["surface"] == pytest.approx((160., 20., 20.))
