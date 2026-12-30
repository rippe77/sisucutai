"""Find shouts, whoops and laughter behind wind and ride noise.

A voice has a clear pitch, so look for strongly periodic sound that rises above the usual level of the
recording. When the optional sound model is installed, also classify a copy without the wind rumble.
"""
import numpy as np

from . import audio

VERSION = "2"
RATE = audio.RATE
SIZE, HOP = 1024, 640
CHUNK_MS = 60000
LOW, HIGH = 100, 1100  # Search low voices too, so that an overtone is not mistaken for a high voice.
# Saved with every result, like the motion settings.
SETTINGS = dict(shout_hz=280, shout_above_db=10, periodicity=.6, laughter_score=.12, shout_score=.15,
                speech_score=.7)
TAPER = np.fft.irfft(np.abs(np.fft.rfft(np.hanning(SIZE), 2*SIZE))**2)[:SIZE]


def measure(samples):
    """Return level in dB, pitch in Hz and periodicity from 0 to 1 for each 40 ms step."""
    count = max(0, (len(samples)-SIZE)//HOP+1)
    if not count:
        return np.empty((0, 3))
    frames = np.lib.stride_tricks.sliding_window_view(samples, SIZE)[::HOP][:count]*np.hanning(SIZE)
    power = np.abs(np.fft.rfft(frames, 2*SIZE))**2
    # Ignore rumble and wind below the voice range.
    power[:, :round(250*2*SIZE/RATE)] = 0
    wave = np.fft.irfft(power)[:, :SIZE]
    a, b = RATE//HIGH, RATE//LOW
    similar = wave[:, a:b]/(wave[:, :1]+1e-9)*(TAPER[0]/TAPER[a:b])
    strength = similar.max(axis=1)
    # Every multiple of the period matches equally well. Take the first local peak near the best match.
    inner = similar[:, 1:-1]
    peak = (inner >= similar[:, :-2]) & (inner >= similar[:, 2:]) & (inner >= .88*strength[:, None])
    lag = np.where(peak.any(axis=1), peak.argmax(axis=1)+1, similar.argmax(axis=1))
    return np.column_stack([10*np.log10(wave[:, 0]/SIZE+1e-10), RATE/(a+lag), np.minimum(1, strength)])


def detect(rows, start_ms):
    """Rank separate high-pitched moments by their level above the recording's median."""
    if len(rows) < 25:
        return []
    limit = 4+len(rows)*HOP//RATE//15
    level, pitch, strength = rows.T
    raw = np.where((strength > SETTINGS["periodicity"]) & (pitch >= SETTINGS["shout_hz"]), level-np.median(level), 0)
    score = np.convolve(raw, np.ones(5)/5, "same")
    out = []
    for i in np.argsort(-score, kind="stable"):
        if score[i] < SETTINGS["shout_above_db"] or len(out) >= limit:
            break
        a = b = int(i)
        while a and score[a-1] > score[i]/2:
            a -= 1
        while b+1 < len(score) and score[b+1] > score[i]/2:
            b += 1
        lo, hi = start_ms+a*HOP*1000//RATE, start_ms+(b*HOP+SIZE)*1000//RATE
        if any(lo < e["end_ms"]+1000 and e["start_ms"]-1000 < hi for e in out):
            continue
        voiced = slice(a, b+1)
        tone = float(np.median(pitch[voiced][raw[voiced] > 0]))
        out.append(dict(kind="shout", start_ms=lo, end_ms=hi, above_db=round(float(score[i]), 1),
                        pitch_hz=round(tone),
                        evidence=["pitch"],
                        score=round(float(score[i])/SETTINGS["shout_above_db"]*tone/SETTINGS["shout_hz"], 2)))
    return sorted(out, key=lambda e: e["start_ms"])


def clean(samples):
    """Remove rumble and even out the level, so that wind does not hide a voice from the sound model."""
    spectrum = np.fft.rfft(samples)
    spectrum *= np.clip((np.fft.rfftfreq(len(samples), 1/RATE)-200)/150, 0, 1)
    voice = np.fft.irfft(spectrum, len(samples))
    total = np.cumsum(np.r_[0, np.pad(voice*voice, RATE//4, mode="edge")])
    level = np.sqrt(np.maximum(0, total[RATE//4*2:]-total[:-(RATE//4*2)])/(RATE//4*2))[:len(voice)]
    return np.clip(voice*.1/np.maximum(level, .003), -1, 1).astype(np.float32)


def classify(scores, offset):
    """Join neighbouring model windows for laughter and shouting. Class numbers follow AudioSet."""
    out = []
    for kind, columns, floor in (("laughter", slice(13, 19), SETTINGS["laughter_score"]),
                                 ("shout", slice(6, 12), SETTINGS["shout_score"])):
        value = scores[:, columns].max(axis=1)
        for i in np.flatnonzero(value >= floor).tolist():
            t = offset+480*i
            if out and out[-1]["kind"] == kind and t <= out[-1]["end_ms"]:
                out[-1].update(end_ms=t+960, model_score=max(out[-1]["model_score"], round(float(value[i]), 2)))
            else:
                out.append(dict(kind=kind, start_ms=t, end_ms=t+960, evidence=["sound_model"],
                                model_score=round(float(value[i]), 2)))
    return out


def combine(events, labelled, speech=()):
    """Attach model scores to the matching shouts. Keep separate labels as their own events."""
    for item in labelled:
        same = [e for e in events if e["kind"] == item["kind"] == "shout" and
                e["start_ms"] < item["end_ms"] and item["start_ms"] < e["end_ms"]]
        for event in same:
            event["evidence"] = ["pitch", "sound_model"]
            event["model_score"] = max(event.get("model_score", 0), item["model_score"])
            event["score"] = round(event["score"]+4*item["model_score"], 2)
        if not same:
            floor = SETTINGS["laughter_score" if item["kind"] == "laughter" else "shout_score"]
            events.append(dict(item, score=round(item["model_score"]/floor, 2)))
    for event in events:
        if event["kind"] == "shout" and event.get("evidence") == ["pitch"]:
            # Speech is a broad class and can overlap a real shout. Keep the candidate.
            if any(t < event["end_ms"] and event["start_ms"] < t+960 for t in speech):
                event["speech_overlap"] = True
    return sorted(events, key=lambda e: (e["start_ms"], e["kind"]))


def analyze(cfg, asset, model=None):
    lo, hi = asset["range"]
    rows, labelled, speech = [], [], []
    # Whole steps per block keep the 40 ms grid continuous.
    for start in range(lo, hi, CHUNK_MS):
        end = min(hi, start+CHUNK_MS+(SIZE-HOP)*1000//RATE)
        samples = audio.decode(cfg, asset, start, end)
        rows.append(measure(samples)[:CHUNK_MS*RATE//HOP//1000])
        if model and len(samples) >= RATE and np.abs(samples).max() > .001:
            scores = model.scores(clean(samples))
            speech.extend(start+480*i for i in np.flatnonzero(scores[:, 0] >= SETTINGS["speech_score"]).tolist())
            labelled += [dict(e, end_ms=min(hi, e["end_ms"])) for e in classify(scores, start)
                         if e["start_ms"] < min(hi, start+CHUNK_MS)]
    return combine(detect(np.concatenate(rows), lo), labelled, speech)
