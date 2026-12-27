"""Synthetic assembly rehearsal. The three media inputs are ordinary, already-flat clips."""
from __future__ import annotations

import array
import hashlib
import json
from pathlib import Path
import subprocess
import sys


def require(value, message):
    if not value:
        raise RuntimeError(message)


def read_text(path):
    return Path(path).read_text(encoding="utf-8-sig")


def load(path):
    return json.loads(read_text(path))


def run(args, binary=False, timeout=180):
    p = subprocess.run([str(s) for s in args], capture_output=True, timeout=timeout, shell=False)
    require(p.returncode == 0, f"{args[0]} returned {p.returncode}\n"
            + (p.stderr or p.stdout)[-1800:].decode("utf-8", "replace"))
    return p.stdout if binary else p.stdout.decode("utf-8")


def signature(directory):
    return {str(p.relative_to(directory)): [p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest()]
            for p in directory.rglob("*") if p.is_file()}


def probe(tool, video):
    info = json.loads(run([tool, "-v", "error", "-of", "json", "-show_format", "-show_streams", video]))
    return {s["codec_type"]: s for s in info["streams"]}


def make_inputs(media, ffmpeg, ffprobe):
    """Use a fixed synthetic projection for B. There is no camera decoder or tracking here."""
    media.mkdir()
    files = {"A": media / "A landscape ☃.mp4", "B": media / "B projected.mp4",
             "C": media / "C portrait ⛷.mov"}
    for key, size, rate, tone, sr in [
        ("A", "640x360", 30, 440, 44100),
        ("B", "1024x512", 25, 880, 48000),
        ("C", "360x640", 30, None, None),
    ]:
        args = [ffmpeg, "-nostdin", "-v", "error", "-n", "-f", "lavfi", "-i",
                f"testsrc2=size={size}:rate={rate}:duration=16"]
        if tone:
            args += ["-f", "lavfi", "-i", f"sine=frequency={tone}:sample_rate={sr}:duration=16",
                     "-c:a", "aac"]
        if key == "B":
            args += ["-vf", "v360=input=e:output=flat:yaw=179:pitch=-8:h_fov=100:w=640:h=360"]
        if key == "C":
            # Keep the first and last frame, with irregular presentation intervals.
            args += ["-vf", r"select=not(eq(mod(n\,10)\,8))", "-fps_mode", "vfr"]
        args += ["-c:v", "libx264", "-threads", "2", "-preset", "ultrafast", "-crf", "24",
                 "-pix_fmt", "yuv420p", files[key]]
        run(args)
        streams = probe(ffprobe, files[key])
        v = streams["video"]
        expected = (360, 640) if key == "C" else (640, 360)
        require((v["width"], v["height"]) == expected, f"Bad fixture size {key}")
        require(15.95 < float(v["duration"]) <= 16, f"Bad fixture duration {key}")
        require(("audio" in streams) == bool(tone), "Unexpected audio layout")
        if tone:
            require(int(streams["audio"]["sample_rate"]) == sr, "Bad fixture sample rate")
    packet_times = json.loads(run([ffprobe, "-v", "error", "-select_streams", "v:0",
                                   "-show_entries", "packet=pts", "-of", "json", files["C"]]))
    pts = sorted(int(p["pts"]) for p in packet_times["packets"])
    require(len({b - a for a, b in zip(pts, pts[1:])}) > 1, "Expected variable frame timing")
    print("PASS inputs | 3 x 16 s, 30 fps / 25 fps / VFR, landscape, projected view and silent portrait")
    return files


def assemble(base, files, plan, ffmpeg):
    args = [ffmpeg, "-nostdin", "-v", "error", "-n", "-filter_complex_threads", "2"]
    ops, pairs = [], []
    for i, shot in enumerate(plan["shots"]):
        key = shot["asset_id"]
        args += ["-i", files[key]]
        start, end = shot["source_in_ms"] / 1000, shot["source_out_ms"] / 1000
        # The synthetic view for B is already projected. This test exercises the assembly clock.
        ops.append(f"[{i}:v]trim=start={start}:end={end},setpts=PTS-STARTPTS,"
                   "scale=1280:720:force_original_aspect_ratio=decrease:force_divisible_by=2,"
                   "pad=1280:720:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=25,"
                   f"format=yuv420p[v{i}]")
        if key == "C":
            ops.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={end-start},asetpts=PTS-STARTPTS[a{i}]")
        else:
            ops.append(f"[{i}:a]atrim=start={start}:end={end},asetpts=PTS-STARTPTS,"
                       f"aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[a{i}]")
        pairs.append(f"[v{i}][a{i}]")
    ops.append("".join(pairs) + f"concat=n={len(pairs)}:v=1:a=1[outv][outa]")
    draft = base / "draft.mp4"
    args += ["-filter_complex", ";".join(ops), "-map", "[outv]", "-map", "[outa]",
             "-c:v", "libx264", "-threads", "3", "-preset", "ultrafast", "-crf", "25",
             "-c:a", "aac", "-ar", "48000", "-ac", "2", "-movflags", "+faststart", draft]
    run(args)
    return draft


def check_streams(draft, ffmpeg, ffprobe, expected_s=25):
    streams = probe(ffprobe, draft)
    require("video" in streams and "audio" in streams, "Missing draft stream")
    v, a = streams["video"], streams["audio"]
    require(v["codec_name"] == "h264" and (v["width"], v["height"]) == (1280, 720), "Video format")
    require(v["avg_frame_rate"] == "25/1" and v["sample_aspect_ratio"] == "1:1", "Frame timing or SAR")
    require(a["codec_name"] == "aac" and int(a["sample_rate"]) == 48000 and a["channels"] == 2, "Audio format")
    require(abs(float(v["duration"]) - expected_s) <= 0.04001, "Unexpected video duration")
    require(abs(float(a["duration"]) - expected_s) <= 0.04001, "Unexpected audio duration")
    gap = abs(float(v["start_time"]) - float(a["start_time"]))
    require(gap <= 0.04001, "A/V start offset exceeds one frame")
    run([ffmpeg, "-nostdin", "-v", "error", "-xerror", "-i", draft,
         "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-"])
    return dict(duration_s=float(v["duration"]), audio_duration_s=float(a["duration"]),
                start_offset_s=gap, video_frames=int(v["nb_frames"]))


def check_rehearsal(base, video, ffmpeg, ffprobe):
    result = check_streams(video, ffmpeg, ffprobe)
    require(result["video_frames"] == 625, "Expected 625 video frames")
    pcm = array.array("h")
    pcm.frombytes(run([ffmpeg, "-nostdin", "-v", "error", "-i", video, "-vn", "-ac", "1",
                       "-ar", "8000", "-f", "s16le", "-"], binary=True))
    if sys.byteorder == "big":
        pcm.byteswap()
    peaks = [max(abs(q) for q in pcm[t*8000:(t+1)*8000]) for t in (2, 8, 16, 22)]
    require(peaks[2] < 30 and min(peaks[0], peaks[1], peaks[3]) > 200, "Unexpected sound or silence")
    raw = run([ffmpeg, "-nostdin", "-v", "error", "-ss", "16", "-i", video, "-frames:v", "1",
               "-vf", "scale=128:72,format=gray", "-f", "rawvideo", "-"], binary=True)
    require(len(raw) == 128*72 and max(raw[36*128:36*128+20]) < 12
            and max(raw[36*128+48:36*128+80]) > 80, "Portrait framing was lost")
    frames = [0, 50, 99, 100, 212, 324, 325, 412, 499, 500, 562, 624]
    expr = "+".join(f"eq(n\\,{n})" for n in frames)
    sheet = base / "output-sheet.jpg"
    run([ffmpeg, "-nostdin", "-v", "error", "-n", "-i", video, "-an", "-vf",
         f"select={expr},scale=320:180,tile=4x3", "-frames:v", "1", "-q:v", "3", sheet])
    s = probe(ffprobe, sheet)["video"]
    require((s["width"], s["height"]) == (1280, 540), "Unexpected contact sheet dimensions")
    result.update(mode="synthetic_assembly", grid_times_ms=[n*40 for n in frames], audio_peaks=peaks,
                  visual_review="not performed", x4="not run", ollama="not run",
                  projection="Fixed FFmpeg v360 view of a synthetic pattern, without camera motion")
    (base / "qa.json").write_text(json.dumps(result, indent=2)+"\n", encoding="utf-8")
    print("PASS rehearsal | 25 s, 625 frames, stereo AAC, expected silence and portrait fit, 12 output frames")


def write_review(base, plan):
    """Provide an offline, labelled view of the synthetic output with frame links."""
    qa = load(base / "qa.json")
    rows = []
    kinds = {"A": "Landscape", "B": "Synthetic projection", "C": "Silent portrait"}
    for index, ms in enumerate(qa["grid_times_ms"]):
        shot = next(s for s in plan["shots"] if s["timeline_in_ms"] <= ms < s["timeline_out_ms"])
        # These labels are fixed by the test. No paths or arbitrary media text are interpolated.
        label = f"{ms/1000:05.2f} s · {kinds[shot['asset_id']]}"
        col, row = index % 4, index // 4
        rows.append(f'<button type="button" data-ms="{ms}"><span style="background-position:'
                    f'{col*100/3:.5f}% {row*50}%"></span>{label}</button>')
    page = """<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>SisuCutAI | Synthetic rehearsal</title>
<style>
*{box-sizing:border-box}body{font:16px/1.5 system-ui,sans-serif;background:#10181e;color:#eef6fa;
max-width:1060px;margin:auto;padding:2rem 1rem}h1{font-size:clamp(1.7rem,4vw,2.4rem);line-height:1.15}
small{color:#7ee9cc;font-weight:650;letter-spacing:.13em}p{color:#bacbd3;max-width:80ch}
video{width:100%;display:block;background:black;max-height:52vh}
section{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(204px,100%),1fr));gap:.8rem}
button{color:#eef6fa;text-align:left;background:#1a2933;border:1px solid #364955;border-radius:6px;
overflow:hidden;padding:0 0 .45rem;cursor:pointer;font:500 .84rem system-ui;text-indent:.55rem}
button:hover,button:focus{outline:2px solid #7ee9cc}span{display:block;width:100%;aspect-ratio:16/9;
background-image:url("output-sheet.jpg");background-size:400% 300%;margin-bottom:.5rem}
</style><main><small>SisuCutAI / SYNTHETIC REHEARSAL</small><h1>Four shots in 25 seconds</h1>
<p>Check the switch to a projected test pattern at 4 s, the silent portrait segment at 13 s and
the return of picture A and sound at 20 s. The audio track uses test tones. Start at low volume.</p>
<video id="draft" controls preload="metadata" src="draft.mp4"></video>
<h2>Check the cuts</h2><p>Select a frame to pause at its timeline position. The inputs are generated
patterns. This rehearsal does not test X4 decoding, animated reframing or a vision model.</p>
<section>""" + "".join(rows) + """</section></main>
<script>
const player=document.getElementById('draft');
player.volume=0.15;
document.querySelectorAll('button').forEach(button=>button.onclick=()=>{
  player.pause();
  player.currentTime=Number(button.dataset.ms)/1000;
});
</script></html>"""
    (base / "review.html").write_text(page, encoding="utf-8")
