"""Validate the public examples with fictional sources and no media access."""
import jsonschema

from sisucutai import film
from sisucutai.core import ROOT, load


def test_observation_example_matches_schema():
    jsonschema.validate(load(ROOT / "examples/observation.example.json"),
                        load(ROOT / "templates/observation.schema.json"))


def test_film_example_timing_and_camera_path():
    script = load(ROOT / "examples/film.example.json")
    assets = {
        name: dict(asset_id=name, creation_time=None, kind=kind,
                   range=[0, 16000], mapping={"verified": True})
        for name, kind in (("A", "flat"), ("B", "x4"))
    }
    script["manifest"] = "demo"
    shots = film.compile_shots(dict(id="demo", assets=assets), script)
    assert [s["asset_id"] for s in shots] == ["A", "B", "A"]
    assert [s["timeline_in_ms"] for s in shots] == [0, 4000, 12000]
    duration = shots[-1]["timeline_out_ms"] / 1000
    assert duration == 16
    assert all(0 <= start < start + length <= duration for start, _, length, *_ in script["cues"])
    keys = film.steer(shots[1], script["aspect"] == "9:16", [])
    assert [k["offset_ms"] for k in keys] == [0, 4000, 8000]
