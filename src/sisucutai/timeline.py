"""Opt-in Resolve handoff from an existing film plan, using finished camera moves."""
from fractions import Fraction
import math
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from . import feedback, film, finish, retime, soundtrack
from .core import digest, load, publish, require

FPS = 30
SAMPLES = finish.RATE // FPS


def extend(shot, bounds, handles, audio_start, audio_end):
    """Continue edge speeds and hold the framing outside the selected source range."""
    lo, hi = shot["source_in_ms"], shot["source_out_ms"]
    curve = shot.get("speed_curve")
    first, last = (curve[0][1], curve[-1][1]) if curve else (1, 1)
    # A split edit can use more of the recording than the picture, even with zero handles.
    frames = retime.frames(shot["timeline_out_ms"]) - retime.frames(shot["timeline_in_ms"])
    head = max(-audio_start, min(handles, math.floor((lo-bounds[0])*FPS/(1000*first))))
    tail = max(audio_end-frames, min(handles, math.floor((bounds[1]-hi)*FPS/(1000*last))))
    before, after = round(head*1000/FPS), round(tail*1000/FPS)
    left = min(lo-bounds[0], round(before*first))
    right = min(bounds[1]-hi, round(after*last))
    result = dict(shot, source_in_ms=lo-left, source_out_ms=hi+right)
    for field in ("audio_in_ms", "audio_out_ms", "audio_start_offset_ms", "audio_end_offset_ms"):
        result.pop(field, None)
    if curve:
        shifted = [[t+before, v, s+before*first] for t,v,s in curve]
        if before:
            shifted.insert(0, [0, first, 0])
        if after:
            t, v, s = shifted[-1]
            shifted.append([t+after, v, s+after*v])
        result["speed_curve"] = shifted
    if "keyframes" in shot:
        keys = [dict(k, offset_ms=k["offset_ms"]+left) for k in shot["keyframes"]]
        if left:
            keys.insert(0, dict(keys[0], offset_ms=0))
        if right:
            keys.append(dict(keys[-1], offset_ms=hi-lo+left+right))
        result["keyframes"] = keys
    if "zoom_keys" in shot:
        result["zoom_keys"] = [[t+before, *values] for t,*values in shot["zoom_keys"]]
    if isinstance(shot.get("framing"), dict):
        centers = [[t+left,x,y] for t,x,y in shot["framing"]["centers"]]
        result["framing"] = dict(shot["framing"], centers=centers)
    return result, head, frames, head+frames+tail


def available(shot, asset, decisions):
    """Keep handles inside both the verified recording and the editor's exclusions."""
    start, stop = asset["range"]
    a, b = soundtrack.span(shot)
    lo, hi = min(a, shot["source_in_ms"]), max(b, shot["source_out_ms"])
    require(start <= lo < hi <= stop, "Cut outside the recording.")
    for item in feedback.matches(decisions, shot["asset_id"], start, stop):
        if item["action"] != "reject":
            continue
        if item["end_ms"] <= lo:
            start = max(start, item["end_ms"])
        elif item["start_ms"] >= hi:
            stop = min(stop, item["start_ms"])
        else:
            require(False, f"{shot['shot_id']} overlaps a rejected range.")
    return start, stop


def time(frames):
    return dict(OTIO_SCHEMA="RationalTime.1", rate=FPS, value=frames)


def span(start, duration):
    return dict(OTIO_SCHEMA="TimeRange.1", start_time=time(start), duration=time(duration))


def clip(path, start, duration, available_frames):
    require(0 <= start < start+duration <= available_frames, "Invalid timeline trim.")
    media = dict(OTIO_SCHEMA="ExternalReference.1", target_url=path.as_uri(),
                 available_range=span(0, available_frames))
    return dict(OTIO_SCHEMA="Clip.2", name=path.stem, source_range=span(start, duration),
                media_references={"DEFAULT_MEDIA":media}, active_media_reference_key="DEFAULT_MEDIA")


def track(name, kind, clips):
    return dict(OTIO_SCHEMA="Track.1", name=name, kind=kind, children=clips)


def timeline(name, tracks):
    return dict(OTIO_SCHEMA="Timeline.1", name=name, global_start_time=time(0),
                tracks=dict(OTIO_SCHEMA="Stack.1", name="tracks", children=tracks))


def write_audio(path, pcm, frames):
    count = frames*SAMPLES
    # Match the rounded video end without stretching or moving earlier beats.
    audio = pcm[:count]
    if len(audio) < count:
        audio = np.pad(audio, ((0,count-len(audio)), (0,0)))
    peak = np.max(np.abs(audio))
    finish.write_wave(path, audio/max(1., peak/.95))


def mp4(cfg, asset, script, shot, source, target, head, count):
    """Reuse exact 30 fps pictures. Conform other clocks to the film's frame grid."""
    lo, hi = shot["source_in_ms"], shot["source_out_ms"]
    controls = script.get("shot_audio", {}).get(shot["shot_id"], {})
    pcm = finish.camera_audio(cfg, asset, lo, hi, script.get("wind_filter", False), controls, {}, shot=shot)
    finish.automate(pcm, script.get("natural_db", [[0,0]]), shot["timeline_in_ms"]*48-head*SAMPLES)
    wav = target.with_suffix(".wav")
    write_audio(wav, pcm, count)
    stream = cfg.probe(source, "-select_streams", "v:0", "-show_streams")["streams"][0]
    copy = (stream["codec_name"] == "h264" and int(stream["nb_frames"]) == count
            and Fraction(stream["avg_frame_rate"]) == Fraction(stream["r_frame_rate"]) == FPS
            and float(stream["start_time"]) == 0)
    conform = f"setpts=PTS-STARTPTS,fps=30,tpad=stop_mode=clone:stop_duration=0.25,trim=end_frame={count}"
    video = ["-c:v","copy"] if copy else ["-vf",conform,*cfg.encode_args(),"-pix_fmt","yuv420p"]
    cfg.ff(*([] if copy else cfg.decode_args()), "-i",source,"-i",wav,"-map","0:v:0","-map","1:a:0",
           *video, "-c:a","aac","-b:a","256k","-map_metadata","-1","-movflags","+faststart",target,timeout=1800)
    wav.unlink()
    picture, sound = cfg.probe(target)["streams"]
    require(int(picture["nb_frames"]) == count and Fraction(picture["avg_frame_rate"]) == FPS
            and abs(float(sound["duration"])-count/FPS) < .002
            and all(abs(float(s["start_time"])) < .001 for s in (picture,sound)),
            f"Timing mismatch on {shot['shot_id']}.")


def render_card(cfg, card, output, size, total):
    """Render a straight-alpha ProRes 4444 clip on its own zero-based clock."""
    path, start, end = card
    first = round(start*FPS)
    filters = ["format=rgba"]
    if path.is_dir():
        # The master plays the sequence once, with its own alpha and timing.
        images = sorted(path.glob("[0-9][0-9][0-9][0-9].png"))
        require(images and all(p.name == f"{i:04d}.png" and p.resolve().is_relative_to(cfg.root)
                               for i,p in enumerate(images)), "Use consecutive PNG frames starting at 0000.png.")
        count = min(len(images), total-first)
    else:
        count = min(round(end*FPS), total)-first
        # The master's static fades use absolute timestamps. Reset PTS only after applying them.
        filters.extend([f"setpts=PTS+{first}", finish.card_fades(start,end), "setpts=PTS-STARTPTS"])
    require(count > 0, "A graphic must occupy at least one frame.")
    filters.extend(["scale=iw:ih:out_color_matrix=bt709:out_range=tv", "format=yuva444p10le", "setsar=1"])
    cfg.ff(*finish.card_input(path), "-an", "-frames:v", count, "-vf", ",".join(filters),
           "-c:v", "prores_ks", "-threads:v", 4, "-profile:v", "4444", "-alpha_bits", 16,
           "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", output, timeout=600)
    stream = cfg.probe(output)["streams"][0]
    require(stream["codec_tag_string"] == "ap4h" and stream["pix_fmt"].startswith("yuva")
            and (stream["width"],stream["height"]) == size and int(stream["nb_frames"]) == count
            and Fraction(stream["avg_frame_rate"]) == FPS and float(stream["start_time"]) == 0,
            f"Invalid alpha or timing in {output.name}.")
    return first, count


def graphics(cfg, data, work, dest, total):
    size = film.output_size(data)
    seconds = data["shots"][-1]["timeline_out_ms"]/1000
    cards = finish.cards(cfg, data["script"], size, work.parent, seconds)
    layers, labels = [], []
    for kind, (path, start, end) in zip(("title", "credit"), cards, strict=True):
        label = "Graphics" if kind == "title" else "Credits"
        parts = [(label, path)]
        meta = path/"graphics.json"
        if path.is_dir() and meta.is_file():
            require(meta.resolve().parent == path, "Unsafe graphics metadata.")
            info = load(meta)
            if isinstance(info, dict) and "split_layers" in info:
                from .object_layers import split_paths
                count = len(list(path.glob("*.png")))
                require(count > 0 and count == info.get("frames"), "Incomplete split artwork.")
                parts = [(f"{label} / {name}", folder) for name, folder in
                         split_paths(path, size, count, info["split_layers"])]
        for i, (name, folder) in enumerate(parts):
            filename = f"{kind}.mov" if folder == path else f"{kind}-{i+1:02d}.mov"
            first, count = render_card(cfg, (folder, start, end), work/filename, size, total)
            layers.append((first, count, clip(dest/filename, 0, count, count)))
            labels.append(name)

    def row(label, items):
        children, cursor = [], 0
        for start, count, item in items:
            if start > cursor:
                children.append(dict(OTIO_SCHEMA="Gap.1", source_range=span(0, start-cursor)))
            children.append(item)
            cursor = start+count
        if cursor < total:
            children.append(dict(OTIO_SCHEMA="Gap.1", source_range=span(0, total-cursor)))
        return track(label, "Video", children)

    # Overlapping titles and credits need separate layers. Credits composite last in the master.
    if labels != ["Graphics", "Credits"]:
        return [row(label, [item]) for label, item in zip(labels, layers, strict=True)]
    title, credit = layers
    if title[0] < credit[0]+credit[1] and credit[0] < title[0]+title[1]:
        return [row("Graphics", [title]), row("Credits", [credit])]
    return [row("Graphics", sorted(layers))]


def export(cat, project, edit, revision, handles, *, overlay=False):
    require(revision > 0 and math.isfinite(handles*FPS) and handles >= 0,
            "Choose a positive revision and a nonnegative handle length in seconds.")
    folder = cat.edit_dir(project, edit)/f"v{revision:03d}"
    data = load(folder/"plan.json")
    require((data["project"],data["edit"],data["revision"]) == (project,edit,revision)
            and (folder/"preview.json").is_file() and load(folder/"preview.json")["plan"] == digest(data),
            "Review the matching film preview first.")
    script, shots = data["script"], data["shots"]
    assets = film.inventory_for_plan(cat, data)["assets"]
    projects = {s.get("source_project", project) for s in shots} | {project}
    decisions = {p: feedback.active(cat, p) for p in projects}
    shifts = script.get("audio_cuts_ms", {})
    edges = [retime.frames(s["timeline_in_ms"]+shifts.get(s["shot_id"],0)) for s in shots]
    total = retime.frames(shots[-1]["timeline_out_ms"])
    edges.append(total)
    requested = math.floor(handles*FPS+.5)
    padded, trims, adjusted = [], [], {}
    for i, shot in enumerate(shots):
        start = retime.frames(shot["timeline_in_ms"])
        enter, leave = edges[i]-start, edges[i+1]-start
        require(leave > enter and shot["shot_id"] == f"s{i+1:02d}", "Invalid shot or sub-frame audio cut.")
        rules = decisions[project]
        source_project = shot.get("source_project", project)
        if source_project != project:
            rules = rules + decisions[source_project]
        bounds = available(shot, assets[shot["asset_id"]], rules)
        extra, head, length, count = extend(shot, bounds, requested, enter, leave)
        tail = count-head-length
        if head != requested or tail != requested:
            adjusted[shot["shot_id"]] = dict(before=head, after=tail)
        padded.append(extra)
        trims.append((head, length, count, head+enter, leave-enter))

    name = f"{edit}-v{revision:03d}"
    parent = cat.cfg.root/"projects"/project/"exports"
    require(parent.resolve() == parent, "Export folder must stay inside the project.")
    parent.mkdir(parents=True, exist_ok=True)
    dest = parent/f"{name}-resolve"
    number = 1
    while dest.exists():
        number += 1
        dest = parent/f"{name}-resolve-{number}"
    # Only expose a complete package. OTIO links to the final paths, never the transient render cache.
    with TemporaryDirectory(dir=parent) as tmp:
        work = Path(tmp)/"resolve"
        work.mkdir()
        layers = graphics(cat.cfg, data, work, dest, total) if overlay else []
        sources = film.clips(cat, dict(data, shots=padded), original=True)
        video, camera = [], []
        for shot, path, trim in zip(padded, sources, trims, strict=True):
            head, length, count, sound_start, sound_length = trim
            filename = shot["shot_id"]+".mp4"
            mp4(cat.cfg, assets[shot["asset_id"]], script, shot, path, work/filename, head, count)
            video.append(clip(dest/filename, head, length, count))
            camera.append(clip(dest/filename, sound_start, sound_length, count))
        tracks = [track("Picture","Video",video), *layers, track("Camera","Audio",camera)]
        if script.get("music"):
            music = finish.music_bed(cat.cfg, data, shots[-1]["timeline_out_ms"]*48)
            write_audio(work/"music.wav", music, total)
            tracks.append(track("Music","Audio",[clip(dest/"music.wav", 0, total, total)]))
        publish(work/(name+".otio"), timeline(name, tracks))
        work.rename(dest)
    return dict(timeline=str(dest/(name+".otio")), clips=len(video), size=list(film.output_size(data)),
                fps=FPS, frames=total, handles=handles, adjusted_handle_frames=adjusted,
                tracks=[t["name"] for t in tracks])
