"""Named trip edits with independent portrait and landscape cameras."""
import hashlib
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

import cv2
import numpy as np
from PIL import Image

from . import camera, grading, looks, music, recap, retime, sisu360_adapter, soundtrack, tracking, follow
from .core import SPHERICAL_KINDS, ScoutError, digest, identifier, load, publish, require

SIZES = {"16:9": (3840, 2160), "9:16": (2160, 3840)}
HD = {"16:9": (1920, 1080), "9:16": (1080, 1920)}


def output_size(data):
    """Stored plans made before explicit sizing always rendered at 1080p."""
    fallback = HD if "revision" in data else SIZES
    return tuple(data.get("size", fallback[data["script"]["aspect"]]))


def cache(cfg):
    folder = cfg.root/"cache"/"film"
    folder.mkdir(exist_ok=True, parents=True)
    return folder


def path_for(a, shot):
    """Share the exact measurement key with tracking-gap checks in cutcheck."""
    key = digest(a["sha256"], a.get("proxy", {}).get("sha256"), shot["source_in_ms"],
                 shot["source_out_ms"], shot["mode"], tracking.FOV, tracking.SIDE, "path1")
    key = camera.reference_key(key, shot.get("reference_frame", "world"))
    return camera.preview_key(a, camera.projection_key(a, key))


def measure(cat, a, shot):
    """Measure only a trimmed move. Use the same physical measurements for both cuts."""
    mode = shot["mode"]
    key = path_for(a, shot)
    points = cat.get("film_motion", key)
    if points is None:
        lo = max(a["range"][0], shot["source_in_ms"]-400)
        hi = min(a["range"][1]-40, shot["source_out_ms"]+400)
        path = cache(cat.cfg)/(key+".mp4")
        if not path.exists():
            tmp = path.with_suffix(".partial.mp4")
            keys = [dict(t=t/1000, pitch=-90, yaw=0, fov=tracking.FOV) for t in (lo, hi)]
            camera.native(cat.cfg, a, "reframe-clip", tmp, keys, size=(tracking.SIDE, tracking.SIDE),
                          reference_frame=shot.get("reference_frame", "world"))
            tmp.replace(path)
        raw = list(tracking.measurements(path, lo, hi, "flow" if mode == "route" else "skier"))
        points = tracking.smooth(raw, "helmet" if mode == "route" else "selfie")
        cat.put("film_motion", key, points)
    return points


def flow(keys):
    """Turn three or more manual keys into one continuous move.

    Easing every segment on its own would stop the camera at each key. Monotone slopes keep the speed
    through a key, hold still between equal keys and never swing past a requested angle.
    """
    at = np.array([k[0] for k in keys], float)
    step = np.diff(at)
    # Keep every requested time. Spend the remaining samples on the widest gaps.
    parts = np.ones(len(step), dtype=int)
    for _ in range(min(61, round(at[-1]/.08)+1)-len(keys)):
        parts[np.argmax(step/parts)] += 1
    spans = [np.linspace(a, b, n, endpoint=False) for a, b, n in zip(at, at[1:], parts)]
    x = np.concatenate([*spans, at[-1:]])
    index = np.clip(np.searchsorted(at, x, "right")-1, 0, len(at)-2)
    h, u = step[index], (x-at[index])/step[index]
    out = [x]
    for column in (1, 2, 3):
        v = np.array([k[column] for k in keys], float)
        if column == 1:
            v = np.unwrap(v, period=360)
        rate = np.diff(v)/step
        slope = np.zeros(len(v))
        for i in range(1, len(v)-1):
            a, b = rate[i-1], rate[i]
            if a*b > 0:
                p, q = 2*step[i]+step[i-1], step[i]+2*step[i-1]
                slope[i] = (p+q)/(p/a+q/b)
        out.append((2*u**3-3*u**2+1)*v[index]+(u**3-2*u**2+u)*h*slope[index]
                   +(3*u**2-2*u**3)*v[index+1]+(u**3-u**2)*h*slope[index+1])
    rows = np.array(out).T
    rounded = np.round(rows, 3)
    manual = np.r_[0, np.cumsum(parts)]
    rounded[manual] = rows[manual]
    return rounded.tolist()


def natural_view(values, portrait, mode):
    """Re-centre the measured subject before choosing one stable zoom for the cut."""
    if mode == "route":
        # Leave room for the line ahead and the foreground below a helmet camera.
        pitch = np.clip(np.median(values[:, 1])-18, -42, -35)
        return pitch, 91 if portrait else 154
    # Undo the 16:9 stereographic projection and the 12 degree pad in tracking.subject.
    # Its lower estimate already extends beyond the feet towards the ski tips.
    radius = np.degrees(2*np.arctan(np.tan(np.radians(values[:, 2]/4))*9/16))-12
    # The detector extrapolates up to 42 degrees below the visible mask and
    # extends a clipped crown. Keep part of that reserve on each side.
    top = np.percentile(values[:, 1]+radius, 75)
    top -= np.clip(top-48, 0, 7)
    bottom = np.percentile(values[:, 1]-radius, 25)+14
    pitch = np.clip((top+bottom)/2, -65, 12)
    half = max(top-pitch, pitch-bottom)+3
    width = np.degrees(4*np.arctan(np.tan(np.radians(half/2))*(9/16 if portrait else 16/9)))
    # Portrait also needs lateral clearance for arms and poles.
    return pitch, np.clip(width, 98, 145) if portrait else np.clip(width, 140, 230)


def steer(shot, portrait, points):
    """Hold aim through whiteouts. Reject isolated large swings to trees and bystanders."""
    start, end = shot["source_in_ms"], shot["source_out_ms"]
    length = end-start
    mode, guide = shot["mode"], shot["guide"]
    if mode == "keys":
        output = retime.duration_ms(shot)
        require(2 <= len(guide) <= 64 and guide[0][0] == 0 and round(guide[-1][0]*1000) == output,
                "Manual keys must span the shot.")
        keys = [dict(offset_ms=round(retime.source_ms(shot,round(t*1000))),
                     **tracking.aim([yaw, pitch, fov])) for t,yaw,pitch,fov in guide]
        require(all(a["offset_ms"] < b["offset_ms"] for a,b in zip(keys, keys[1:])), "Keys must increase.")
        require(all(-90 <= k["pitch"] <= 90 and 5 <= k["fov"] <= 340 for k in keys), "Invalid camera.")
        return keys
    require(mode in ("selfie", "route") and points, "No usable tracking. Supply manual camera keys.")
    points = np.asarray(points, dtype=float)
    if guide:
        points = points[abs((points[:,1]-guide[0]+180)%360-180) < (guide[3] if len(guide)>3 else 78)]
    require(len(points)>0, "Missing measurements near the requested direction.")
    times = np.linspace(start, end, min(64, max(3, round(length/240)+1)))
    values = tracking.interpolate(points, times)
    # Reject isolated jumps before low-pass filtering the unwrapped heading.
    yaw = values[:,0].copy()
    for i in range(1,len(yaw)-1):
        if abs(yaw[i]-yaw[i-1]) > 25 and abs(yaw[i-1]-yaw[i+1]) < 22:
            yaw[i] = (yaw[i-1]+yaw[i+1])*.5
    yaw = np.convolve(np.pad(yaw, 2, mode="edge"), [0.07,0.22,0.42,0.22,0.07], "valid")
    if mode == "selfie":
        pitch = np.clip(values[:,1].mean()+3, -36, -10)
        fov = 110 if portrait else np.clip(np.percentile(values[:,2], 70)-8, 166, 220)
    else:
        # Include the foreground under a head camera without aiming away from the turn.
        pitch, fov = (-31, 98) if portrait else (-34, 171)
    if guide and len(guide) >= 3:
        pitch, fov = guide[1:3]
    elif shot.get("framing_style") == "natural":
        pitch, fov = natural_view(values, portrait, mode)
        if mode == "selfie":
            # Follow slow changes in elevation, with a limited lift for headroom.
            centre = np.median(values[:,1])
            tilt = np.convolve(np.pad(values[:,1]-centre, 2, mode="edge"), [.1,.2,.4,.2,.1], "valid")
            # Near-level cameras need extra headroom. Looking down, keep the ski tips.
            lift = np.clip(centre+29, -3, 8)
            pitch = min(pitch+lift, centre+10) + np.clip(tilt,-6,6)
    return [dict(offset_ms=round(t)-start, **tracking.aim([v,p,fov]))
            for t,v,p in zip(times,yaw,np.broadcast_to(pitch,times.shape))]


def source_inventory(cat, script, *, check=False):
    """Resolve the script's numbered sources without taking paths from the script."""
    refs = script["sources"]
    require(isinstance(refs, list) and refs and "manifest" not in script,
            "Use either a manifest or a nonempty sources list.")
    inventories, assets, identity, seen = {}, {}, [], set()
    for ref in refs:
        require(isinstance(ref, dict) and set(ref) == {"project", "asset_id"},
                "Each source needs a project and an asset_id.")
        project, aid = identifier(ref["project"]), identifier(ref["asset_id"])
        if project not in inventories:
            inventories[project] = cat.get("manifest", project, {}).get("assets", {})
        a = inventories[project].get(aid)
        require(a, "Recording missing from its source project.")
        require(aid not in assets and a["sha256"] not in seen, "List each recording only once.")
        if check:
            cat.check_media(project, [a])
        seen.add(a["sha256"])
        assets[aid] = a
        identity.append((project, aid, a["sha256"], a.get("proxy", {}).get("sha256"), a["range"],
                         a["kind"], a.get("mapping")))
    return dict(id=digest(identity), assets=assets)


def inventory_for_plan(cat, data, *, check=False):
    script, project = data["script"], data["project"]
    if "sources" in script:
        inv = source_inventory(cat, script, check=check)
        require(inv["id"] == data["source_manifest"], "A selected recording has changed. Use a new revision.")
    else:
        inv = cat.inventory(project) if check else cat.get("manifest", project)
        require(script["manifest"] == inv["id"], "Inventory changed.")
    return inv


def compile_shots(inv, script, *, cat=None, grid=None):
    if "sources" in script:
        assets = [inv["assets"][ref["asset_id"]] for ref in script["sources"]]
    else:
        require(script["manifest"] == inv["id"], "The inventory has changed. Check the source IDs.")
        assets = recap.ordered(inv)
    elapsed = 0
    shots = []
    offsets = retime.controls(script)
    for i, (n, start, duration, mode, guide, reason) in enumerate(script["cuts"], 1):
        require(type(n) is int and 1 <= n <= len(assets), "Invalid source number.")
        a = assets[n-1]
        lo = round(start*1000)
        sid = f"s{i:02d}"
        length = round(duration*1000)+offsets[i]-offsets[i-1]
        require(length >= 200, f"Invalid trim on shot {i}.")
        consumed, extra = retime.plan(script, sid, length, mode, a)
        if offsets[i-1]:
            extra["cut_offset_ms"] = offsets[i-1]
        if sid in script.get("sync_events", {}):
            require(grid is not None, "Event sync needs the music analysis.")
            lo,extra["sync_event"] = music.align_event(
                cat, a, script["sync_events"][sid], grid, script["cues"], lo, consumed, elapsed,
                dict(extra,output_ms=length))
        hi = lo+consumed
        if mode == "keys" and guide and guide[-1][0] == "end":
            guide = [*guide[:-1], [length/1000, *guide[-1][1:]]]
        require(a["range"][0] <= lo < hi <= a["range"][1],
                f"Invalid trim on shot {i}.")
        require((mode in ("flat","track") and a["kind"] == "flat") or
                (mode in ("keys","route","selfie","track") and a["kind"] in SPHERICAL_KINDS and a["mapping"]["verified"]),
                "Camera and source mismatch.")
        require(all(s["asset_id"] != a["asset_id"] or hi <= s["source_in_ms"] or lo >= s["source_out_ms"]
                    for s in shots), "Repeated source frames in edit.")
        shots.append(dict(shot_id=sid, asset_id=a["asset_id"], number=n, kind=a["kind"], **extra,
                          source_in_ms=lo, source_out_ms=hi, timeline_in_ms=elapsed,
                          timeline_out_ms=elapsed+length, mode=mode, guide=guide, reason=reason))
        if "sources" in script:
            shots[-1].update(source_project=script["sources"][n-1]["project"], sha256=a["sha256"])
        elapsed += length
    require(0 < elapsed <= 180000, "Trip edits must run for at most three minutes.")
    reference_frames(script, shots)
    return shots


def reference_frames(script, shots):
    """Choose the coordinate system before measuring or authoring a move."""
    native = {s["shot_id"]: s for s in shots if s["kind"] in ("x4", "gopro_max")}
    choices = script.get("shot_reference_frames", {})
    compare = script.get("compare_reference_frames", {})
    for field, options in (("shot_reference_frames", choices), ("compare_reference_frames", compare)):
        require(isinstance(options, dict) and options.keys() <= native.keys(),
                f"Use native X4 or GoPro MAX shot IDs in {field}.")
    for sid, frame in choices.items():
        require(frame in camera.REFERENCE_FRAMES, f"{sid}: Choose world, camera_heading, fpv or camera.")
        native[sid]["reference_frame"] = frame
    for sid, options in compare.items():
        require(native[sid]["mode"] == "keys",
                f"{sid}: Compare reference frames on a keys shot with explicit camera angles.")
        require(isinstance(options, list) and 2 <= len(options) <= 4
                and all(frame in camera.REFERENCE_FRAMES for frame in options)
                and len(set(options)) == len(options),
                f"{sid}: Compare two to four distinct modes from world, camera_heading, fpv and camera.")


def projection_choices(script, shots):
    """Apply the director's lens choices only after tracking and explicit wider feedback."""
    spherical = {s["shot_id"]: s for s in shots if s["kind"] in SPHERICAL_KINDS}
    choices = script.get("shot_projections", {})
    compare = script.get("compare_projections", {})
    for options in (choices, compare):
        require(isinstance(options, dict) and options.keys() <= spherical.keys(),
                "Choose projections by spherical shot ID.")
    for sid, shot in spherical.items():
        selected = choices.get(sid, camera.DEFAULT_PROJECTION)
        if sid in choices:
            camera.check_projection(selected, [k["fov"] for k in shot["keyframes"]])
            shot["projection"] = selected
        if sid in compare:
            require(isinstance(compare[sid], dict) and 2 <= len(compare[sid]) <= 4,
                    f"Supply two to four projection names and angles for {sid}.")
            for name, angle in compare[sid].items():
                camera.check_projection(name, [angle])
        if sid in script.get("compare_fov", {}):
            camera.check_projection(selected, script["compare_fov"][sid])


def plan(cat, project, script, edit, revision):
    require(revision > 0 and script["aspect"] in SIZES, "Choose a revision and a supported aspect.")
    folder = cat.edit_dir(project, edit)/f"v{revision:03d}"
    folder.mkdir(parents=True, exist_ok=True)
    inv = source_inventory(cat, script, check=True) if "sources" in script else cat.inventory(project)
    if (folder/"plan.json").exists():
        data = load(folder/"plan.json")
        require(data["script"] == script, "Revision already exists. Use a new revision.")
        if "sources" in script:
            require(inv["id"] == data["source_manifest"], "A selected recording has changed. Use a new revision.")
        else:
            require(script["manifest"] == inv["id"], "The inventory has changed. Check the source IDs.")
        return folder, data
    grid = music.grid_for(cat,script) if script.get("sync_events") else None
    shots = compile_shots(inv, music.fit(cat, script, grid), cat=cat, grid=grid)
    grading.validate(script, shots)
    duck_db = script.get("duck_db", 0)
    require(type(duck_db) in (float,int) and 0 <= duck_db <= 36, "Use a music reduction from 0 to 36 dB.")
    require(type(script.get("subtitles", False)) is bool, "Use true or false for subtitles.")
    from . import feedback
    decisions = feedback.active(cat, project)
    feedback.constrain(decisions, shots, edit)
    sources = {s.get("source_project", project) for s in shots}
    foreign = {p: feedback.active(cat, p) for p in sources if p != project}
    soundtrack.plan(script, shots, inv["assets"], decisions, foreign)
    wider = {entry["id"] for entry in decisions if entry["action"] == "wider"}
    portrait = script["aspect"] == "9:16"
    style = script.get("framing_style", "classic")
    require(style in ("natural", "classic"), "Use natural or classic framing_style.")
    angles = script.get("compare_fov", {})
    spherical = {s["shot_id"] for s in shots if s["kind"] in SPHERICAL_KINDS}
    require(isinstance(angles, dict) and all(
        sid in spherical and isinstance(row, list) and 2 <= len(row) <= 5 and
        all(type(f) in (float,int) and 5 <= f <= 300 for f in row) and len(set(row)) == len(row)
        for sid, row in angles.items()), "Use 2 to 5 distinct horizontal angles per spherical shot in compare_fov.")
    profiles = script.get("lens_profiles", {})
    require(isinstance(profiles, dict) and all(
            aid in inv["assets"] and inv["assets"][aid]["kind"] == "x4" and profile in camera.LENS_PROFILES
            for aid,profile in profiles.items()),
            "Use X4 asset IDs and auto, bare, guard or nd in lens_profiles.")
    linear = script.get("linear_shots", [])
    require(isinstance(linear, list) and all(isinstance(s, str) and s in
            {cut["shot_id"] for cut in shots if cut["mode"] == "keys"} for s in linear),
            "Use manual shot IDs in linear_shots.")
    stepped = script.get("stepped_shots", [])
    require(isinstance(stepped, list) and all(isinstance(s, str) and s in
            {cut["shot_id"] for cut in shots if cut["mode"] == "keys"} for s in stepped)
            and not set(stepped).intersection(linear), "Use manual shot IDs in stepped_shots, not also in linear_shots.")
    for shot in shots:
        a = inv["assets"][shot["asset_id"]]
        if style == "natural" and shot["kind"] != "flat" and shot["mode"] != "keys":
            shot["framing_style"] = style
        profile = profiles.get(shot["asset_id"], "auto")
        if profile != "auto":
            shot["lens_profile"] = profile
        expand = bool(wider.intersection(shot.get("feedback_ids", [])))
        if shot.get("source_project") in foreign:
            hints = feedback.matches(foreign[shot["source_project"]], shot["asset_id"],
                                     shot["source_in_ms"], shot["source_out_ms"])
            require(not any(h["action"] == "reject" for h in hints), "Shot overlaps a rejected source range.")
            expand |= any(h["action"] == "wider" for h in hints)
            if hints:
                shot["source_feedback_ids"] = [h["id"] for h in hints]
        if shot["mode"] == "track":
            follow.direct(cat, a, shot, portrait, expand)
            if shot["kind"] in SPHERICAL_KINDS and expand:
                for key in shot["keyframes"]:
                    key["fov"] = min(300, round(key["fov"] * 1.12, 2))
            continue
        if shot["kind"] == "flat":
            shot["framing"] = "fit"
            continue
        try:
            points = measure(cat, a, shot) if shot["mode"] != "keys" else []
            shot["keyframes"] = steer(shot, portrait, points)
            smooth = (shot["mode"] == "keys" and len(shot["guide"]) > 2
                      and shot["shot_id"] not in (*linear, *stepped))
            if smooth:
                shot["keyframes"] = steer(dict(shot, guide=flow(shot["guide"])), portrait, points)
        except ScoutError as exc:
            raise ScoutError(exc.code, f"{shot['shot_id']}: {exc}", exc.hint, exc.status) from exc
        shot["measurements"] = len(points)
        if shot["mode"] != "keys" and expand:
            for key in shot["keyframes"]:
                key["fov"] = min(300, round(key["fov"] * 1.12, 2))
        shot["ease"] = "linear" if points or smooth or shot["shot_id"] in linear else "smooth"
    projection_choices(script, shots)
    data = dict(script=script, shots=shots, project=project, edit=identifier(edit), revision=revision,
                size=list(SIZES[script["aspect"]]))
    looks.freeze(cat.cfg, data, folder)
    if "sources" in script:
        data["source_manifest"] = inv["id"]
    if duck_db or script.get("subtitles"):
        from . import audio
        data["speech"] = audio.timeline(cat, inv, soundtrack.audible(script, shots))
        if script.get("subtitles"):
            audio.subtitles(folder, data["speech"])
    publish(folder/"plan.json", data)
    if "sources" in script and cat.get("source", project) is None:
        # A regular library can own edits before its first local folder is indexed.
        cat.put("source", project, "")
        cat.put("roots", project, [])
        cat.put("manifest", project, dict(id=digest([]), assets={}))
    cat.put("film", f"{project}/{edit}/{revision}", data)
    return folder, data


def clips(cat, data, original=False):
    cfg = cat.cfg
    inv = inventory_for_plan(cat, data, check=True)
    # Native previews enforce their own long-side limit.
    size = output_size(data) if original else HD[data["script"]["aspect"]]
    result = []
    confirmed = getattr(cfg, "sisu360_bare_x4_export", ()) if original else ()
    selected = {s["shot_id"] for s in data["shots"] if use_sisu360_shot(s, confirmed)}
    engines = {kind:cfg.render_id(kind) for kind in {s["kind"] for s in data["shots"] if s["shot_id"] not in selected}}

    def progress(shot, state):
        cat.put("film_progress", data["project"], dict(edit=data["edit"], revision=data["revision"],
                original=original, shot=shot["shot_id"], count=len(data["shots"]), state=state))

    # A matrix change on the concat input resets the final FFmpeg filter graph.
    # Match flat sources to the tagged spherical clips in mixed deliveries.
    match_colour = original and bool({"equirect", "gopro_max"}.intersection(engines))
    for shot in data["shots"]:
        a = inv["assets"][shot["asset_id"]]
        if shot["shot_id"] in selected:
            from .sisu360_export import X4Clip
            definition = camera.shot_spec(a, camera.recording_times(shot), size, True, lens_profile="bare")
            progress(shot, "preparing")
            clip = X4Clip(a, definition, cfg.sisu360_export_backend, cq=cfg.sisu360_export_cq)
            result.append(clip.cached(cat, cache(cfg)))
            progress(shot, "projected")
            continue
        length = retime.duration_ms(shot)/1000
        source_length = (shot["source_out_ms"]-shot["source_in_ms"])/1000
        change = "speed_curve" in shot
        zoom = "zoom_keys" in shot
        key = digest("film-v1", original, size, a["sha256"], a.get("proxy", {}).get("sha256"),
                     shot["source_in_ms"], shot["source_out_ms"], shot.get("keyframes"), shot.get("ease"))
        # Keep old auto renders reusable. Corrected optics require different pixels in both stages.
        profile = shot.get("lens_profile", "auto")
        projection = shot.get("projection", camera.DEFAULT_PROJECTION)
        frame = shot.get("reference_frame", "world")
        key = camera.reference_key(key, frame)
        if projection != camera.DEFAULT_PROJECTION:
            key = digest(key, "film-projection-v1", projection)
        if profile != "auto":
            require(a["kind"] == "x4" and profile in camera.LENS_PROFILES,
                    "Explicit lens profiles require an X4.")
            key = digest(key, "lens-profile-v1", profile)
        if isinstance(shot.get("framing"),dict):
            key = digest(key,"tracked-flat-1",shot["framing"])
        if match_colour and a["kind"] == "flat":
            key = digest(key, "flat-rec709-1")
        if a["kind"] == "equirect":
            key = digest(key, camera.EQUIRECT_PROJECTION)
        if engines[a["kind"]] != "software":
            key = digest(camera.projection_key(a, key), engines[a["kind"]])
        if not original:
            key = camera.preview_key(a, key)
        if change or zoom:
            key = digest(key, "playback-v2", cfg.render_id("flat"), shot.get("speed_curve"), shot.get("frame_sampling"),
                         shot.get("zoom_keys"), length)
        path = cache(cfg)/(key+".mp4")
        progress(shot, "preparing")
        if not path.exists():
            tmp = path.with_suffix(".partial.mp4")
            facts = {}
            spare = retime.lookahead_ms(shot, a["range"][1]) if change else 0
            if a["kind"] in SPHERICAL_KINDS:
                # Project the real source frames first, including native high frame rates.
                native = tmp.with_suffix(".source.mp4") if change else tmp
                keys = camera.recording_times(shot)
                if spare:
                    keys.append(dict(keys[-1], t=(shot["source_out_ms"]+spare)/1000))
                try:
                    facts = camera.native(cfg, a, "reframe-clip", native, keys,
                                          size=size, original=original, lens_profile=profile, projection=projection,
                                          reference_frame=frame)
                    if change:
                        stream = next(s for s in cfg.probe(native)["streams"] if s["codec_type"] == "video")
                        require(abs(float(stream["duration"])-source_length-spare/1000) < .09, "Wrong projection duration.")
                        cfg.ff(*cfg.decode_args(), "-i", native, "-vf", retime.playback_filter(shot),
                               "-an", *cfg.encode_args(), "-pix_fmt", "yuv420p", "-y", tmp, timeout=1800)
                finally:
                    if change:
                        native.unlink(missing_ok=True)
            else:
                width,height = size if original else tuple(i//3 for i in size)
                matrix = ":out_color_matrix=bt709:out_range=tv" if match_colour else ""
                tags = "," + camera.REC709 if match_colour else ""
                filters = follow.crop_filter(shot.get("framing"))
                if change:
                    filters += retime.playback_filter(shot)+","
                if zoom:
                    filters += ("" if change else retime.output_clock(shot)+",")+retime.zoom_filter(shot,width,height)
                    if matrix:
                        filters += f",scale=iw:ih{matrix}"
                else:
                    filters += (f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2{matrix},"
                                f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30")
                source_limit = ["-t",source_length+spare/1000] if change else []
                cfg.ff(*cfg.decode_args(), "-ss", shot["source_in_ms"]/1000, *source_limit,
                       "-i", a["path"], "-t", length, "-vf", filters+tags,
                       "-an", *cfg.encode_args(), "-pix_fmt", "yuv420p", "-y", tmp, timeout=1800)
            stream = next(s for s in cfg.probe(tmp)["streams"] if s["codec_type"] == "video")
            require(abs(float(stream["duration"])-length) < .09, "Wrong native duration.")
            if change or zoom:
                require(int(stream["nb_frames"]) == retime.frames(retime.duration_ms(shot)), "Playback frame count mismatch.")
                facts.update(playback_frames=int(stream["nb_frames"]), sampling=shot.get("frame_sampling","frames"))
            require(not original or (stream["width"],stream["height"]) == size, "Original dimensions mismatch.")
            if engines[a["kind"]] != "software":
                cat.put("clip_verification", key, facts)
            tmp.replace(path)
        result.append(path)
        progress(shot, "projected")
    return result


def sheet(images, labels, portrait, folder, prefix):
    per_page = 30 if portrait else 25
    out = []
    for i in range(0, len(images), per_page):
        page = folder/f"{prefix}-{i//per_page+1:02d}.jpg"
        canvas = camera.mosaic(images[i:i+per_page], labels[i:i+per_page], 6 if portrait else 5,
                               (173,308) if portrait else (320,180))
        canvas.save(page, quality=91)
        out.append(str(page))
    return out


def compare_angles(cat, data, folder, *, projections=False):
    """Render the same move at selected fixed widths. Keep the chosen plan untouched."""
    paths = []
    portrait = data["script"]["aspect"] == "9:16"
    for shot in data["shots"]:
        sid = shot["shot_id"]
        choices = data["script"].get("compare_projections" if projections else "compare_fov", {}).get(sid)
        if not choices:
            continue
        options = list(choices.items()) if projections else [
            (shot.get("projection", camera.DEFAULT_PROJECTION), f) for f in choices]
        variants = [dict(shot, projection=name, keyframes=[dict(k, fov=f) for k in shot["keyframes"]])
                    for name, f in options]
        prefix = "projections" if projections else "angles"
        labels = [f"{sid} {name} {f:g}°" for name,f in options]
        paths.append(comparison_sheet(clips(cat, dict(data, shots=variants)), labels, portrait,
                                      folder/f"{prefix}-{sid}.jpg"))
    return paths


def comparison_sheet(paths, names, portrait, out):
    """Align the same five output instants in every column."""
    columns = []
    for path in paths:
        with tracking.video(path) as cap:
            n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            frames = []
            for i in np.linspace(0, n-1, 5).round().astype(int):
                cap.set(cv2.CAP_PROP_POS_FRAMES, int(i))
                ok, frame = cap.read()
                require(ok, "Missing camera comparison frame.")
                image = Image.fromarray(frame[:,:,::-1])
                image.thumbnail((480,480))
                frames.append(image)
            columns.append(frames)
    labels = [f"{name} {i*25}%" for i in range(5) for name in names]
    camera.mosaic([im for row in zip(*columns) for im in row], labels, len(names),
                  (216,384) if portrait else (416,234)).save(out, quality=92)
    return str(out)


def compare_reference_frames(cat, data, folder):
    """Replay the same explicit angles in each coordinate system for motion review."""
    result = {}
    shots = {s["shot_id"]: s for s in data["shots"]}
    portrait = data["script"]["aspect"] == "9:16"
    for sid, modes in data["script"]["compare_reference_frames"].items():
        variants = [dict(shots[sid], reference_frame=mode) for mode in modes]
        paths = clips(cat, dict(data, shots=variants))
        labels = [f"{sid} {mode}" for mode in modes]
        image = comparison_sheet(paths, labels, portrait, folder/f"reference-frames-{sid}.jpg")
        result[sid] = dict(sheet=image, clips={m: str(p) for m,p in zip(modes, paths, strict=True)})
    return result


def preview_positions(shot, length, fps, count):
    indices = set(np.linspace(0, length-1, count).round().astype(int))
    event = None
    if "sync_event" in shot:
        time = (shot["sync_event"]["timeline_ms"] - shot["timeline_in_ms"])/1000
        event = min(length-1, round(time*fps))
        indices.update(i for i in range(event-1, event+2) if 0 <= i < length)
    return sorted(map(int, indices)), event


def use_sisu360_shot(shot, confirmed):
    return (bool(confirmed) and shot["asset_id"] in confirmed and shot["kind"] == "x4"
            and shot.get("lens_profile", "auto") in ("auto", "bare")
            and shot.get("reference_frame", "world") == "world"
            and shot.get("projection", camera.DEFAULT_PROJECTION) == camera.DEFAULT_PROJECTION
            and not {"speed_curve", "zoom_keys", "frame_sampling"}.intersection(shot))


def cached_preview_frames(cfg, capture, definition, indices):
    """Reuse the exact selected BGR8 images from a verified X4 proxy."""
    key = digest("sisu360-film-bgr8-v1", capture.identity, definition, indices)
    path = cfg.root/"cache"/"film"/"sisu360"/(key+".bgr")
    # The two HD review shapes both use a 960-pixel preview long side.
    shape = (definition["height"]//2, definition["width"]//2, 3)
    # Each render_into target must own its allocation.
    pixels = [np.empty(shape, np.uint8) for _ in indices]

    def checksum():
        state = hashlib.sha256(key.encode("ascii"))
        for frame in pixels:
            state.update(frame)
        return state.digest()

    try:
        with path.open("rb") as stream:
            expected = stream.read(32)
            if (all(stream.readinto(frame) == frame.nbytes for frame in pixels)
                    and not stream.read(1) and checksum() == expected):
                return pixels, True
    except OSError:
        pass

    reader, _ = capture.open_preview(definition)
    try:
        for index, target in zip(indices, pixels):
            reader.render_into(index, target)
    finally:
        del reader
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        size = 32 + sum(frame.nbytes for frame in pixels)
        if shutil.disk_usage(path.parent).free >= size + 1024**3:
            with TemporaryDirectory(dir=path.parent) as stage:
                pending = Path(stage)/"frames"
                with pending.open("wb") as stream:
                    stream.write(checksum())
                    for frame in pixels:
                        stream.write(frame)
                pending.replace(path)
    except OSError:
        # A cache write failure must not discard a completed review sheet.
        pass
    return pixels, False


def preview(cat, data, folder):
    images, labels = [], []
    frames = {}
    max_sources = {}
    use_cache = getattr(cat.cfg, "sisu360_preview_cache", False)
    cache_hits = []
    confirmed = getattr(cat.cfg, "sisu360_bare_x4_preview", ())
    selected = {shot["shot_id"] for shot in data["shots"] if use_sisu360_shot(shot, confirmed)}
    legacy = [shot for shot in data["shots"] if shot["shot_id"] not in selected]
    paths = iter(clips(cat, dict(data, shots=legacy)) if legacy else ())
    assets = inventory_for_plan(cat, data, check=True)["assets"] if selected else {}
    aspect = data["script"]["aspect"]
    count = 6 if aspect == "9:16" else 5

    def add(shot, index, fps, frame, event):
        image = Image.fromarray(frame[:, :, ::-1])
        image.thumbnail((640, 640))
        images.append(image)
        frames[shot["shot_id"]].append(image)
        mark = "  " + shot["sync_event"]["target"] if index == event else ""
        labels.append(f"{shot['shot_id']} #{shot['number']} +{index/fps:.2f}s{mark}")

    for s in data["shots"]:
        frames[s["shot_id"]] = []
        if s["shot_id"] in selected:
            asset = assets[s["asset_id"]]
            capture = sisu360_adapter.X4Capture(asset)
            definition = camera.shot_spec(asset["proxy"], camera.recording_times(s), HD[aspect],
                                          False, lens_profile="bare")
            rate = definition["frame_rate"]
            fps = rate["frames"]/rate["seconds"]
            indices, event = preview_positions(s, definition["duration_frames"], fps, count)
            try:
                if use_cache:
                    pictures, hit = cached_preview_frames(cat.cfg, capture, definition, indices)
                    if hit:
                        cache_hits.append(s["shot_id"])
                    for position, i in enumerate(indices):
                        add(s, i, fps, pictures[position], event)
                    del pictures
                else:
                    reader, _ = capture.open_preview(definition)
                    try:
                        for i in indices:
                            add(s, i, fps, reader.render(i), event)
                    finally:
                        del reader
            except (OSError, RuntimeError, ValueError):
                raise ScoutError("SISU360_PREVIEW_RENDER", "Sisu360 could not draw the X4 proxy preview.",
                                 "Verify the proxy and framing controls.") from None
            continue
        path = next(paths)
        if s["kind"] == "gopro_max":
            facts = cat.get("clip_verification", path.stem, {})
            max_sources[s["shot_id"]] = facts.get("source_quality", "unknown")
        with tracking.video(path) as cap:
            length = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            fps = cap.get(cv2.CAP_PROP_FPS)
            indices, event = preview_positions(s, length, fps, count)
            chosen = set(indices)
            for i in range(length):
                require(cap.grab(), "Preview decode failed.")
                if i in chosen:
                    ok, frame = cap.retrieve()
                    require(ok, "Missing preview frame.")
                    add(s, i, fps, frame, event)
    paths = sheet(images, labels, data["script"]["aspect"] == "9:16", folder, "preview")
    from . import cutcheck
    checks = cutcheck.summary(cat, data)
    if any(data["script"].get(key) for key in ("colour_review", "shot_grades", "colour_reference", "lut")):
        checks["colour"] = grading.review(cat.cfg, data, frames, folder)
    if data["script"].get("audio_review"):
        checks["audio"] = soundtrack.review(cat.cfg, data, inventory_for_plan(cat, data)["assets"], folder)
    if data["script"].get("compare_fov"):
        checks["angle_sheets"] = compare_angles(cat, data, folder)
    if data["script"].get("compare_projections"):
        checks["projection_sheets"] = compare_angles(cat, data, folder, projections=True)
    if data["script"].get("compare_reference_frames"):
        checks["reference_frame_previews"] = compare_reference_frames(cat, data, folder)
    sources = {"max_source_quality": max_sources} if max_sources else {}
    if selected:
        sources["sisu360_preview_shots"] = sorted(selected)
        if use_cache:
            sources["sisu360_preview_cache_hits"] = cache_hits
    publish(folder/"preview.json", dict(paths=paths, plan=digest(data), checks=checks, **sources))
    return dict(previews=paths, checks=checks, tracking={s["shot_id"]:s["tracking"] for s in data["shots"] if "tracking" in s},
                review=[s["shot_id"] for s in data["shots"] if s.get("framing_review")
                        or s.get("tracking",{}).get("review")], **sources)
