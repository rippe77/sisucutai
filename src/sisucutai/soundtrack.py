"""Local sound decisions, split edits and EBU R128 measurements."""
import math

import numpy as np

from . import feedback, inventory, retime
from .core import publish, require


def plan(script, shots, assets, decisions, foreign):
    settings = script.get("shot_audio", {})
    ids = [s["shot_id"] for s in shots]
    require(isinstance(settings, dict) and settings.keys() <= set(ids), "Use shot IDs in shot_audio.")
    require(type(script.get("audio_review", False)) is bool, "Use a boolean audio_review.")
    for sid, spec in settings.items():
        require(isinstance(spec, dict) and spec.keys() <= {"profile", "strength", "gain_db", "mute"},
                f"Unknown audio control on {sid}.")
        require(type(spec.get("mute",False)) is bool, "Use a boolean mute.")
        require(spec.get("profile", "natural") in ("natural", "wind", "speech", "denoise"),
                "Choose a natural, wind, speech or denoise audio profile.")
        for key, lo, hi in (("strength", 0, 1), ("gain_db", -36, 12)):
            value = spec.get(key, 0)
            require(type(value) in (float,int) and lo <= value <= hi, f"Use {lo} to {hi} for {sid} {key}.")
    if "target_lufs" in script:
        target = script["target_lufs"]
        require(type(target) in (float,int) and -30 <= target <= -10, "Use target_lufs between -30 and -10.")

    # Each incoming cut moves a shared audio boundary. Picture times stay locked.
    shifts = script.get("audio_cuts_ms", {})
    require(isinstance(shifts, dict) and shifts.keys() <= set(ids[1:]) and
            all(type(value) is int for value in shifts.values()), "Use integer offsets at incoming cuts after s01.")
    edges = [shifts.get(sid, 0) for sid in ids]+[0]
    for shot, enter, leave in zip(shots, edges[:-1], edges[1:], strict=True):
        if not (enter or leave):
            continue
        end = shot["timeline_out_ms"]-shot["timeline_in_ms"]+leave
        require(enter < end, "Audio cut crossing another cut.")
        lo = shot["source_in_ms"]+round(retime.source_ms(shot,enter))
        hi = shot["source_in_ms"]+round(retime.source_ms(shot,end))
        if "speed_curve" in shot:
            shot.update(audio_start_offset_ms=enter,audio_end_offset_ms=end)
        a = assets[shot["asset_id"]]
        require(a["range"][0] <= lo < hi <= a["range"][1],
                f"Audio cut outside the available range or crossing another cut on {shot['shot_id']}.")
        for entries in (decisions, foreign.get(shot.get("source_project"), [])):
            hits = feedback.matches(entries, shot["asset_id"], lo, hi)
            require(not any(e["action"] == "reject" for e in hits), "Audio cut overlaps a rejected range.")
        shot.update(audio_in_ms=lo, audio_out_ms=hi)


def audible(script, shots):
    """Shots whose camera sound is heard. Muted dialogue must not duck music or appear in subtitles."""
    settings = script.get("shot_audio", {})
    return [s for s in shots if not settings.get(s["shot_id"], {}).get("mute")]


def span(shot):
    return shot.get("audio_in_ms", shot["source_in_ms"]), shot.get("audio_out_ms", shot["source_out_ms"])


def filters(profile, strength, samples):
    """The input is already aligned to the picture and resampled to 48 kHz."""
    if profile == "wind":
        return f"highpass=f={105+85*strength}:p=2,highpass=f={67+73*strength}:p=2"
    chain = "highpass=f=105:p=2,highpass=f=67:p=2"
    if profile == "denoise" and strength:
        # afftdn has 25 ms latency. Flush its tail before removing the leading delay.
        chain += (f",atrim=end_sample={samples},apad=pad_len=1200,afftdn=nr={1+13*strength}:nf=-42:tn=1"
                  ",atrim=start_sample=1200,asetpts=N/SR/TB")
    if profile == "speech" and strength:
        chain += (f",equalizer=f=2800:width_type=o:width=1.5:g={3*strength},"
                  f"acompressor=threshold=0.1:ratio={1+2*strength}:attack=12:release=150,"
                  "alimiter=limit=0.94:level=0:latency=1")
    return chain


def noise(samples):
    """Estimate low-frequency energy and a quiet-window floor from 8 kHz mono."""
    blocks = samples[:len(samples)//800*800].reshape(-1,800).astype(float)/32768.
    if not len(blocks) or not np.any(blocks):
        return dict(low_energy_share=None, floor_dbfs=None)
    blocks -= blocks.mean(axis=1, keepdims=True)
    levels = np.mean(blocks**2, axis=1)
    power = (abs(np.fft.rfft(blocks*np.hanning(800)))**2).sum(axis=0)
    share = float(power[2:15].sum()/max(power[2:].sum(), 1e-12))
    floor = float(10*np.log10(1e-10+np.percentile(levels, 15)))
    return dict(low_energy_share=round(share, 3), floor_dbfs=round(floor, 1),
                possible_wind=bool(share > .55 and levels.mean() > 1e-6))


def review(cfg, data, assets, folder):
    from .finish import audition
    report = {}
    for shot in data["shots"]:
        a = assets[shot["asset_id"]]
        lo, hi = span(shot)
        sid = shot["shot_id"]
        facts = noise(inventory.pcm(cfg, a, lo, hi)) if a.get("audio") else dict(silent_source=True)
        controls = data["script"].get("shot_audio", {}).get(sid)
        if a.get("audio") and (controls or "speed_curve" in shot):
            path = folder/f"audio-{sid}.wav"
            audition(cfg, a, lo, hi, data["script"], controls or {}, path, shot=shot)
            facts.update(comparison=str(path), selected=controls)
        report[sid] = dict(source_range_ms=[lo,hi], **facts)
    path = folder/"audio-review.json"
    publish(path, report)
    return dict(report=str(path), possible_wind=[k for k,v in report.items() if v.get("possible_wind")])


def loudness(cfg, path):
    # A final silent block flushes between-sample peaks in a fractional last 100 ms.
    chain = "apad=pad_dur=0.1,ebur128=peak=true:metadata=1,ametadata=mode=print:file=-"
    raw = cfg.ff("-i", path, "-map", "0:a:0", "-af", chain, "-f", "null", "-")
    frames = raw.decode("ascii").split("frame:")[1:]
    require(frames, "Missing EBU R128 measurements.")

    def fields(frame):
        return dict(line.split("=", 1) for line in frame.splitlines() if line.startswith("lavfi.r128."))

    last = fields(frames[-2] if len(frames)>1 else frames[0])
    peak = float(fields(frames[-1])["lavfi.r128.true_peak"])
    level = float(last["lavfi.r128.I"])
    return dict(integrated_lufs=round(level, 2) if level > -70 else None,
                true_peak_dbtp=round(20*math.log10(peak), 2) if peak else None,
                range_lu=round(float(last["lavfi.r128.LRA"]), 2))
