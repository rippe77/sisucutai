"""Original-media assembly, local audio mixing, titles and decoded review."""
from fractions import Fraction
from pathlib import Path
import wave

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from . import film, tracking, inventory
from .core import digest, load, publish, require, retain_review

RATE = 48000


def sound(cfg, a, start, n, wind_filter=False, *, report=None):
    if not a["audio"]:
        return np.zeros((n, 2), np.float32)
    at = start + a["start_s"]
    require(type(wind_filter) is bool, "Use true or false for wind_filter.")
    filters = ("highpass=f=190:p=2,highpass=f=140:p=2" if wind_filter else
               "highpass=f=105:p=2,highpass=f=67:p=2")
    raw = cfg.ff("-ss", max(0,at-a["format_start"]), "-copyts", "-i", a["path"],
                 "-map", "0:a:0", "-af", f"asetpts=PTS-({at})/TB,aresample=48000:first_pts=0,"
                 f"{filters}", "-ac", 2, "-t", n/RATE,
                 "-f", "f32le", "-")
    samples = np.frombuffer(raw, np.float32).reshape(-1, 2)
    if len(samples) < n - .12 * RATE:
        # Some stitched exports advertise a full-length audio track even
        # though the last AAC packet ends much earlier. Verify the actual
        # packet boundary before accepting silence at the end of the source.
        require(a["kind"] == "equirect", "Source audio ended too early.")
        packets = cfg.probe(a["path"], "-select_streams", "a:0",
                            "-show_entries", "packet=pts_time,duration_time").get("packets", [])
        end = max((float(p["pts_time"]) + float(p.get("duration_time", 0))
                   for p in packets if "pts_time" in p), default=None)
        require(end is not None and end <= at + len(samples) / RATE + .12,
                "Source audio ended too early.")
        if report is not None:
            report["padded_tail_ms"] = round((n - len(samples)) * 1000 / RATE)
    return np.pad(samples[:n], ((0,max(0,n-len(samples))),(0,0)))


def rms_db(samples):
    return float(10*np.log10(1e-10+(samples**2).mean()))


def mix(cat, data, folder):
    script = data["script"]
    cfg = cat.cfg
    assets = cat.get("manifest", data["project"])["assets"]
    natural = []
    levels = []
    for shot in data["shots"]:
        n = (shot["source_out_ms"]-shot["source_in_ms"])*48
        a = assets[shot["asset_id"]]
        level = dict(shot=shot["shot_id"])
        samples = sound(cfg, a, shot["source_in_ms"]/1000, n, script.get("wind_filter", False), report=level)
        db = rms_db(samples)
        # Limit gain on quiet shots, preserve short impacts and ease through hard cuts.
        samples *= 10**(min(16,-23-db)/20)
        edge = min(n//3, round(.040*RATE))
        ramp = np.linspace(0,1,edge)[:,None]
        samples[:edge] *= ramp
        samples[-edge:] *= ramp[::-1]
        natural.append(samples)
        levels.append(dict(level, source_dbfs=round(db,2)))
    bed = np.concatenate(natural)
    score = cfg.root/script["music"]
    require(score.resolve().is_relative_to(cfg.root) and score.is_file(), "Local score unavailable.")
    track = np.frombuffer(cfg.ff("-i", score, "-ac", 2, "-ar", RATE, "-f", "f32le", "-"),
                          np.float32).reshape(-1,2)
    music = np.zeros_like(bed)
    for cue in script["cues"]:
        at, start, seconds, fade_in, fade_out = [round(t*RATE) for t in cue]
        require(0 <= at and 0 <= start and fade_in+fade_out <= seconds and seconds > 0 and
                0 <= fade_in and 0 <= fade_out and start+seconds <= len(track) and
                at+seconds <= len(bed), "Music cue out of bounds.")
        piece = track[start:start+seconds].copy()
        if fade_in:
            piece[:fade_in] *= np.linspace(0,1,fade_in)[:,None]
        if fade_out:
            piece[-fade_out:] *= np.linspace(1,0,fade_out)[:,None]
        music[at:at+seconds] += piece
    for name, audio in (("music_db", music), ("natural_db", bed)):
        envelope = np.array(script[name], dtype=float)
        require(len(envelope) and np.all(np.diff(envelope[:,0])>0), "Unordered audio automation.")
        gain = np.interp(np.arange(len(audio)), envelope[:,0]*RATE, envelope[:,1])
        audio *= (10**(gain/20))[:,None]
    if script.get("duck_db"):
        from .audio import duck
        duck(music, data["speech"], script["duck_db"], RATE)
    pcm = .91*np.tanh((bed+music)*1.12)
    path = folder/"mix.wav"
    with wave.open(str(path), "wb") as w:
        w.setparams((2,2,RATE,len(pcm),"NONE","not compressed"))
        w.writeframes((pcm*32767).astype("<i2").tobytes())
    publish(folder/"sound.json", dict(sources=levels, mix_dbfs=rms_db(pcm), score=script["credit"]))
    return path


def lettering(size, path, title, credit=False, detail=""):
    """High contrast opening lockup and a small closing music credit."""
    w,h = size
    portrait = h>w
    scale = max(1, round(min(size)/1080))
    base = Image.new("RGBA", size, (0,0,0,0))
    draw = ImageDraw.Draw(base)
    def line(text, font, max_w, top, height, spacing=0, fill="white"):
        height *= scale
        spacing *= scale
        for px in range(height, 9, -1):
            face = ImageFont.truetype(str(Path("C:/Windows/Fonts")/font), px)
            width = sum(face.getlength(ch) for ch in text)+(len(text)-1)*spacing
            if width <= max_w:
                break
        x = (w-width)/2
        for ch in text:
            draw.text((round(x),top),ch,font=face,fill=fill,anchor="lt")
            x += face.getlength(ch)+spacing
    if credit:
        for i in range(h//3):
            y = h-1-i
            draw.line((0,y,w,y),fill=(6,15,28,round(195*(1-i/(h//3)))))
        y = int(h*(.783 if portrait else .87))
        line(title, "arialbd.ttf", w*.77, y, 29, 1)
        if detail:
            line(detail, "arial.ttf", w*.76, y+43*scale, 21, 1)
    else:
        draw.rectangle((0,0,w,h),fill=(4,13,28,93))
        top = round(h*(.415 if portrait else .39))
        r = (46 if portrait else 53)*scale
        cx,cy = w//2, top-round(r*1.98)
        draw.ellipse((cx-r,cy-r,cx+r,cy+r),fill=(244,49,53,255))
        line(title[0], "impact.ttf", w*(.81 if portrait else .7), top, 258, 3)
        line(title[1], "arialbd.ttf", w*.75, top+(180 if portrait else 241)*scale, 44, 13)
    base.save(path)


def ridge_card(size, path, lines, closing=False):
    """Keep place titles clear of the lower part of a follow shot."""
    w, h = size
    portrait = h > w
    require(isinstance(lines, list) and len(lines) == 3 and
            all(isinstance(s, str) and 0 < len(s) <= 64 for s in lines),
            "The ridge style needs three short lines per card.")
    scale = min(size) / 1080
    canvas = Image.new("RGBA", size, (0,0,0,0))
    draw = ImageDraw.Draw(canvas)
    span = int(h * (.50 if portrait else .65))
    for y in range(span):
        a = round(156 * (.5 + .5 * np.cos(np.pi*y/span)))
        pos = h-y-1 if closing else y
        draw.line((0,pos,w,pos), fill=(6,26,45,a))
    cx = w / 2
    cy = h * ((.755 if portrait else .795) if closing else (.246 if portrait else .272))
    unit = (.77 if closing else 1.) * scale

    def label(text, face, height, tracking, offset, width, colour="white"):
        gap = tracking*unit
        font = ImageFont.truetype(str(Path("C:/Windows/Fonts")/face), max(1, round(height*unit)))
        def length():
            return sum(font.getlength(ch) for ch in text) + gap*(len(text)-1)
        ratio = min(1., w*width/length())
        gap *= ratio
        font = font.font_variant(size=max(1, int(font.size*ratio)))
        x = cx-length()/2
        for ch in text:
            draw.text((round(x),round(cy+unit*offset)), ch, font=font, anchor="lm", fill=colour,
                      stroke_width=max(1,round(scale*.65)), stroke_fill=(8,28,40,65))
            x += font.getlength(ch) + gap

    label(lines[0], "segoeuib.ttf", 33, 10, -95, .76)
    label(lines[1], "segoeuib.ttf", 143, 4, 0, .855 if portrait else .72)
    label(lines[2], "segoeui.ttf", 29 if not closing else 35, 4, 101, .84)
    for sign in (-1,1):
        start = cx + sign*min(.34*w, 240*unit)
        end = start + sign*min(.064*w, 105*unit)
        draw.line((start,cy-95*unit,end,cy-95*unit), fill=(147,235,237,240),
                  width=max(1,round(3*scale)))
    canvas.save(path)


def align_clocks(cfg, paths):
    """The concat demuxer interprets every segment in the first stream's time base."""
    aligned = []
    for path in paths:
        def clock(source):
            streams = cfg.probe(source, "-select_streams", "v:0", "-show_entries", "stream=time_base")
            return Fraction(streams["streams"][0]["time_base"])
        if clock(path) == Fraction(1,30000):
            aligned.append(path)
            continue
        out = path.with_suffix(".30k.mp4")
        # Preserve frame timing, even on a 24 fps shot. Only retime the container ticks.
        if not out.exists():
            tmp = path.with_suffix(".remux.mp4")
            cfg.ff("-i",path,"-map","0:v:0","-c:v","copy","-video_track_timescale",30000,"-y",tmp)
            require(clock(tmp) == Fraction(1,30000), "Could not normalise video clock.")
            tmp.replace(out)
        aligned.append(out)
    return aligned


def render(cat, data, folder):
    require((folder/"preview.json").exists() and load(folder/"preview.json")["plan"] == digest(data),
            "Review the matching preview first.")
    script = data["script"]
    cfg = cat.cfg
    final = folder/(data["edit"]+".mp4")
    if final.exists():
        return dict(video=str(final), reused=True)
    size = film.output_size(data)
    seconds = data["shots"][-1]["timeline_out_ms"]/1000
    intro, outro = folder/"title.png", folder/"credit.png"
    if script.get("title_style") == "ridge":
        ridge_card(size, intro, script["title"])
        if "end_card" in script:
            ridge_card(size, outro, script["end_card"], True)
        else:
            lettering(size, outro, script["credit"], True, script.get("credit_detail", ""))
    else:
        lettering(size, intro, script["title"])
        lettering(size, outro, script["credit"], True, script.get("credit_detail", ""))
    audio = mix(cat, data, folder)
    sources = film.clips(cat, data, original=True)
    if cfg.nvidia:
        publish(folder/"render.json", dict(encoder="h264_nvenc", decoder="nvdec",
                clips=[dict(shot=shot["shot_id"], cache=path.stem,
                            **cat.get("clip_verification", path.stem, {}))
                       for shot,path in zip(data["shots"], sources, strict=True)]))
    clips = align_clocks(cfg, sources)
    # The concat demuxer resets each segment to its exact edit duration.
    rows = ["ffconcat version 1.0"]
    for shot,path in zip(data["shots"],clips,strict=True):
        rows += [f"file '{path.name}'", f"duration {(shot['source_out_ms']-shot['source_in_ms'])/1000:.6f}"]
    listing = film.cache(cfg)/"film.ffconcat"
    publish(listing, "\n".join(rows)+"\n")
    title_at, title_end = script["title_time"]
    def overlay(i, start, end):
        return (f"[{i}:v]format=rgba,fade=t=in:st={start}:d=0.27:alpha=1,"
                f"fade=t=out:st={end-.38}:d=0.38:alpha=1[card{i}]")
    ops = [f"[0:v]setpts=PTS-STARTPTS,fps=30:start_time=0,setsar=1,tpad=stop_mode=clone:stop_duration=0.1,trim=end_frame={round(seconds*30)},"
           f"scale={size[0]}:{size[1]}:out_range=tv,eq=contrast=1.025:saturation=1.075[base]",
           overlay(2, title_at, title_end), overlay(3, seconds-3.85, seconds-.14),
           "[base][card2]overlay=shortest=1[main]",
           f"[main][card3]overlay=shortest=1,fade=t=out:st={seconds-.56}:d=0.55,format=yuv420p[v]"]
    tmp = folder/"master.partial.mp4"
    cfg.ff(*cfg.decode_args(), "-f", "concat", "-safe", 1, "-i", listing, "-i", audio, "-loop", 1, "-framerate", 30,
           "-i", intro, "-loop", 1, "-framerate", 30, "-i", outro,
           "-filter_complex_threads", 4, "-filter_complex", ";".join(ops), "-map", "[v]", "-map", "1:a:0",
           "-map_metadata", -1, "-metadata", f"title={script['name']}", "-metadata", f"comment={script['license']}",
           "-t", seconds, *cfg.encode_args(), "-pix_fmt", "yuv420p",
           "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-c:a", "aac",
           "-b:a", "256k", "-movflags", "+faststart", "-y", tmp, timeout=3600)
    streams = cfg.probe(tmp)["streams"]
    video = next(s for s in streams if s["codec_type"] == "video")
    sound_stream = next(s for s in streams if s["codec_type"] == "audio")
    require(int(video["nb_frames"]) == round(seconds*30) and
            all(abs(float(s["start_time"])) < .001 for s in (video, sound_stream)),
            "Assembly timing mismatch. Check the first and last presentation timestamps.")
    tmp.replace(final)
    return dict(video=str(final), seconds=seconds, original=True)


def qa(cat, data, folder):
    output = folder/(data["edit"]+".mp4")
    cfg = cat.cfg
    streams = cfg.probe(output)["streams"]
    v = next(s for s in streams if s["codec_type"] == "video")
    a = next(s for s in streams if s["codec_type"] == "audio")
    seconds = data["shots"][-1]["timeline_out_ms"]/1000
    width,height = film.output_size(data)
    require((v["width"],v["height"]) == (width,height) and v["avg_frame_rate"]=="30/1"
            and v["codec_name"]=="h264" and a["codec_name"]=="aac" and int(a["sample_rate"])==RATE
            and a["channels"]==2 and abs(float(a["start_time"])-float(v["start_time"])) < .034
            and all(abs(float(s["duration"])-seconds)<.04 for s in (a,v)), "Output format or sync mismatch.")
    audio = np.frombuffer(cfg.ff("-i",output,"-map","0:a:0","-f","f32le","-"),np.float32)
    wanted = {}
    for s in data["shots"]:
        lo,hi = [round(s[k]*.03) for k in ("timeline_in_ms","timeline_out_ms")]
        for n in np.linspace(lo,hi-1,6 if height>width else 5).round().astype(int):
            wanted[n] = s["shot_id"]
    images,labels,black,freezes = [],[],[],[]
    last = None
    with tracking.video(output) as cap:
        count = 0
        while True:
            ok,frame = cap.read()
            if not ok:
                break
            small = cv2.resize(frame, (96,54), interpolation=cv2.INTER_LINEAR)
            if small.mean() < 5 and count < seconds*30-18:
                black.append(count)
            if last is not None and cv2.absdiff(last, small).mean()<.1:
                freezes.append(count)
            last = small
            if count in wanted:
                images.append(Image.fromarray(cv2.resize(frame,(360,640) if height>width else (640,360))[:,:,::-1]))
                labels.append(f"{wanted[count]}  {count/30:.2f}s")
            count += 1
    require(count==round(seconds*30) and len(images)==len(wanted),
            f"Decoded {count} of {round(seconds*30)} frames, {len(images)} of {len(wanted)} samples.")
    sheets = film.sheet(images, labels, height>width, folder, "output")
    report = dict(file=str(output), frames=count, size=[width,height], seconds=seconds, fps=30,
                  audio_duration=float(a["duration"]), audio_peak_dbfs=float(20*np.log10(1e-9+abs(audio).max())),
                  rms_dbfs=rms_db(audio), black_frames=black, repeated_frames=freezes,
                  reviewed_samples=len(images), decoded_sheets=sheets, visual_review="pending", human_approval="pending")
    report["video_sha256"] = inventory.file_hash(output)
    retain_review(folder/"qa.json", report, report["video_sha256"])
    publish(folder/"qa.json", report)
    require(not any(b == a+1 for a,b in zip(freezes,freezes[1:])),
            "Consecutive repeated frames. Inspect the shot clock and decoded evidence.")
    return report
