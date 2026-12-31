"""Local timecoded speech and sound events on the original video clock."""
import csv
from importlib.util import find_spec
import re

import numpy as np

from .core import digest, fingerprint, publish, require

RATE = 16000
WINDOW_MS = 60000


def model_folder(cfg, name):
    from .components import TOOLS
    options = cfg.settings.get("audio", {})
    if name in options:
        return cfg.root/options[name]
    return cfg.root/"models"/name/TOOLS["models"][name]["revision"]


def locations(cfg):
    def locate(name):
        folder = model_folder(cfg, name)
        if name in cfg.settings.get("audio", {}) or folder.is_dir():
            return folder
        return cfg.root/"models"/name
    return locate("whisper-small"), locate("yamnet")


def status(cfg):
    speech, sounds = locations(cfg)
    return dict(whisper=bool(find_spec("faster_whisper") and (speech/"model.bin").is_file()
                             and (speech/"tokenizer.json").is_file() and (speech/"config.json").is_file()),
                yamnet=bool(find_spec("onnxruntime") and (sounds/"yamnet.onnx").is_file()
                            and (sounds/"yamnet_class_map.csv").is_file()))


class LocalModels:
    def __init__(self, cfg, mode):
        self.mode = mode
        self.whisper = self.yam = None
        self.speech, self.sounds = locations(cfg)
        files = []
        if mode != "levels":
            files.extend([self.sounds/"yamnet.onnx", self.sounds/"yamnet_class_map.csv"])
        if mode == "full":
            files.extend(self.speech/p for p in ("model.bin", "config.json", "tokenizer.json"))
        require(all(p.is_file() for p in files), "Local audio weights missing.",
                r"Run .\scripts\setup.ps1 -Audio or use --mode levels.")
        self.identity = digest("local-audio-v1", mode, [fingerprint(p) for p in files])

    def scores(self, samples):
        """Return one row of sound class scores for each 480 ms step."""
        if self.yam is None:
            require(find_spec("onnxruntime"), "ONNX Runtime is missing.", r"Run .\scripts\setup.ps1 -Audio.")
            import onnxruntime as rt
            opts = rt.SessionOptions()
            opts.intra_op_num_threads = 3
            self.yam = rt.InferenceSession(str(self.sounds/"yamnet.onnx"), opts,
                                           providers=["CPUExecutionProvider"])
            with (self.sounds/"yamnet_class_map.csv").open(encoding="utf-8-sig") as file:
                self.labels = [r["display_name"] for r in csv.DictReader(file)]
        # YAMNet windows cover 960 ms with 480 ms hops.
        return self.yam.run(["output_0"], {"waveform": samples})[0]

    def events(self, samples, offset, end):
        scores = self.scores(samples)
        open_events = {}
        events = []
        for i, row in enumerate(scores):
            t = offset + 480*i
            if t >= end:
                break
            for j in np.argsort(row)[-4:]:
                label = self.labels[j]
                if label == "Silence" or row[j] < (.15 if 13 <= j <= 18 else .30):
                    continue
                if 13 <= j <= 18:
                    label = "Laughter"
                prev = open_events.get(label)
                if not prev or prev["end_ms"] < t:
                    prev = dict(start_ms=t, label=label, confidence=0)
                    open_events[label] = prev
                    events.append(prev)
                prev.update(end_ms=min(t+960, end), confidence=max(prev["confidence"], round(float(row[j]), 3)))
        return events

    def speech_segments(self, samples, offset, language):
        if self.whisper is None:
            require(find_spec("faster_whisper"), "Whisper is missing.", r"Run .\scripts\setup.ps1 -Audio.")
            from faster_whisper import WhisperModel
            self.whisper = WhisperModel(str(self.speech), device="cpu", compute_type="int8",
                                        cpu_threads=4, local_files_only=True)
        segments, info = self.whisper.transcribe(samples, language=language, vad_filter=True,
                                                 condition_on_previous_text=False, beam_size=3,
                                                 word_timestamps=True, vad_parameters={"min_silence_duration_ms": 400})
        result = []
        for s in segments:
            if not s.text.strip() or s.no_speech_prob > .8:
                continue
            result.append(dict(text=s.text.strip(), start_ms=offset+round(1000*s.start),
                               end_ms=offset+round(1000*s.end), language=info.language,
                               no_speech_probability=round(s.no_speech_prob, 3),
                               words=[dict(text=w.word, start_ms=offset+round(1000*w.start),
                                           end_ms=offset+round(1000*w.end)) for w in s.words or []]))
        return result


def decode(cfg, a, lo, hi):
    at = a["start_s"] + lo/1000
    data = cfg.ff("-ss", max(0, at-a["format_start"]), "-copyts", "-i", a["path"],
                  "-map", "0:a:0", "-af", f"asetpts=PTS-({at})/TB,aresample={RATE}:first_pts=0",
                  "-t", (hi-lo)/1000, "-ac", 1, "-f", "f32le", "-")
    pcm = np.frombuffer(data, np.float32)[:(hi-lo)*16]
    return np.pad(pcm, (0, (hi-lo)*16-len(pcm)))


def levels(samples, lo):
    step = RATE//5
    x = np.pad(samples, (0, -len(samples) % step)).reshape(-1, step)
    db = 10*np.log10(1e-10+(x*x).mean(axis=1))
    events = []
    for i, level in enumerate(db):
        if i and level > -30 and level > np.median(db[max(0, i-10):i])+12:
            t = lo+i*200
            if not events or t-events[-1]["start_ms"] >= 1000:
                events.append(dict(start_ms=t, end_ms=min(t+200, lo+len(samples)//16),
                                   label="Sudden sound", rms_dbfs=round(float(level), 2)))
    return dict(peak_dbfs=round(float(20*np.log10(1e-6+abs(samples).max())), 2), events=events)


def clip_segment(s, lo, hi):
    start, end = max(lo, s["start_ms"]), min(hi, s["end_ms"])
    if start >= end:
        return None
    if not s.get("words"):
        return dict(s, start_ms=start, end_ms=end)
    words = [w for w in s["words"] if lo <= (w["start_ms"]+w["end_ms"])/2 < hi]
    if not words:
        return None
    return dict(s, words=words, text="".join(w["text"] for w in words).strip(),
                start_ms=max(start, words[0]["start_ms"]), end_ms=min(end, words[-1]["end_ms"]))


def index_key(a):
    return digest(a["sha256"], a["range"])


def cached(cat, a):
    return cat.get("audio_result", index_key(a), {})


def analyze(cat, project, asset=None, mode="full", language=None, limit=None):
    require(limit is None or limit > 0, "Invalid recording limit.")
    require(not language or re.fullmatch("[a-z]{2,3}", language), "Use a language code such as fi.")
    inv = cat.get("manifest", project)
    require(inv and (not asset or asset in inv["assets"]), "Unknown recording or inventory.")
    records = []
    engine = None
    fresh = 0
    for aid, a in inv["assets"].items():
        if asset and aid != asset:
            continue
        if limit and fresh >= limit:
            break
        if not a["audio"]:
            records.append(dict(asset_id=aid, state="no_audio"))
            continue
        if engine is None:
            engine = LocalModels(cat.cfg, mode)
        lo, hi = a["range"]
        windows = []
        misses = 0
        for start in range(lo, hi, WINDOW_MS):
            end = min(start+WINDOW_MS, hi)
            key = digest(index_key(a), engine.identity, language, start, end)
            result = cat.get("audio_window", key)
            if result is None:
                if not misses:
                    cat.check_media(project, [a])
                misses += 1
                left, right = max(lo, start-1500), min(hi, end+1500)
                data = decode(cat.cfg, a, left, right)
                part = data[16*(start-left):16*(end-left)]
                result = dict(start_ms=start, end_ms=end, speech=[], **levels(part, start))
                if result["peak_dbfs"] > -60:
                    if mode != "levels":
                        result["events"].extend(engine.events(part, start, end))
                    if mode == "full":
                        for s in engine.speech_segments(data, left, language):
                            clipped = clip_segment(s, start, end)
                            if clipped and clipped["start_ms"] < clipped["end_ms"]:
                                result["speech"].append(clipped)
                cat.put("audio_window", key, result)
            windows.append(result)
        fresh += bool(misses)
        saved = cached(cat, a)
        # A later levels-only run must not erase a transcript or sound classifications.
        if mode == "full":
            saved.update(speech=[s for w in windows for s in w["speech"]], language=language or "auto",
                         speech_model=engine.identity)
        if mode != "levels" or "events" not in saved:
            saved.update(events=sorted([s for w in windows for s in w["events"]], key=lambda s:s["start_ms"]),
                         event_model=engine.identity)
        saved.update(peak_dbfs=max(w["peak_dbfs"] for w in windows))
        cat.put("audio_result", index_key(a), saved)
        records.append(dict(asset_id=aid, state="ready", mode=mode, windows=len(windows), decoded=misses,
                            speech=len(saved.get("speech", [])), events=len(saved["events"]),
                            peak_dbfs=saved["peak_dbfs"]))
    return dict(recordings=records, analyzed=fresh, local=True)


def search(cat, project, asset=None, query="", limit=20):
    inv = cat.get("manifest", project)
    require(inv and (not asset or asset in inv["assets"]) and 1 <= limit <= 500, "Invalid asset or limit.")
    hits = []
    for aid, a in inv["assets"].items():
        if asset and asset != aid:
            continue
        info = cached(cat, a)
        rows = [*info.get("speech", []), *info.get("events", [])]
        for s in sorted(rows, key=lambda x:x["start_ms"]):
            if all(word in s.get("text", s.get("label", "")).casefold() for word in query.casefold().split()):
                hits.append(dict(asset_id=aid, **{k:v for k,v in s.items() if k != "words"}))
                if len(hits) == limit:
                    return dict(items=hits)
    return dict(items=hits)


def timeline(cat, inv, shots):
    """Clip transcript cues to cuts, map to the edit clock and omit unused words."""
    from .soundtrack import span
    from .retime import output_ms
    cues = []
    for shot in shots:
        a = inv["assets"][shot["asset_id"]]
        info = cached(cat, a)
        require(not a["audio"] or "speech" in info, f"Missing transcription for {shot['asset_id']}.",
                "Run audio --mode full on the selected recordings first.")
        lo, hi = span(shot)
        def clock(t):
            return shot["timeline_in_ms"]+round(output_ms(shot,t-shot["source_in_ms"]))
        for s in info.get("speech", []):
            cue = clip_segment(s, lo, hi)
            if cue and clock(cue["end_ms"]) > clock(cue["start_ms"]):
                cues.append(dict(start_ms=clock(cue["start_ms"]), end_ms=clock(cue["end_ms"]),
                                 text=" ".join(cue["text"].split()), shot_id=shot["shot_id"]))
    return cues


def duck(samples, cues, db, rate):
    """Apply one attack and release envelope, including overlapping cues."""
    gain = np.ones(len(samples), np.float32)
    floor = 10**(-db/20)
    for cue in cues:
        i = round(cue["start_ms"]*rate/1000)
        j = round(cue["end_ms"]*rate/1000)
        a, b = max(0, i-round(.18*rate)), min(len(samples), j+round(.45*rate))
        shape = np.interp(np.arange(a,b), [a,i,j,b], [1,floor,floor,1])
        np.minimum(gain[a:b], shape, out=gain[a:b])
    samples *= gain[:,None]


def subtitles(folder, cues):
    def stamp(t):
        return f"{t//3600000:02}:{t//60000%60:02}:{t//1000%60:02},{t%1000:03}"
    path = folder/"subtitles.srt"
    text = "\n\n".join(f"{i}\n{stamp(c['start_ms'])} --> {stamp(c['end_ms'])}\n{c['text']}"
                       for i,c in enumerate(cues,1)) + "\n"
    if path.exists():
        require(path.read_text(encoding="utf-8-sig") == text, "Subtitle file already edited. Keep this revision.")
    else:
        publish(path, text)
    return dict(path=str(path), cues=len(cues))
