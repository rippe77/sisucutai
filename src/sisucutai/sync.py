"""Local, opt-in alignment of two original soundtracks on their video clocks."""
import numpy as np

from . import inventory
from .core import require


def milliseconds(pcm):
    # Low-pass to 1 kHz and suppress DC and slow wind rumble.
    mono = pcm[:len(pcm)//8*8].reshape(-1, 8).mean(axis=1)
    return np.diff(mono)


def correlate(a, b):
    """Normalise each lag on its actual shared interval. Return B time minus A time."""
    x, y = milliseconds(a), milliseconds(b)
    minimum = 3000
    if min(len(x), len(y)) < minimum:
        return None
    size = 1 << (len(x)+len(y)-1).bit_length()
    product = np.fft.rfft(y, size) * np.fft.rfft(x, size).conj()
    lag = np.arange(minimum-len(x), len(y)-minimum+1)
    lo, hi = np.maximum(0, -lag), np.minimum(len(x), len(y)-lag)

    def energy(values, start, end):
        sums = np.r_[0., np.cumsum(values*values)]
        return sums[end]-sums[start]

    norm = np.sqrt(energy(x, lo, hi)*energy(y, lo+lag, hi+lag))
    cross = np.fft.irfft(product, size)[lag]
    scores = np.divide(abs(cross), norm, out=np.zeros_like(cross), where=norm > (hi-lo)*16)
    best = int(scores.argmax())
    delay, score = int(lag[best]), float(scores[best])
    alternatives = scores[abs(lag-delay) > 20]
    if not alternatives.size or score < .24 or score-alternatives.max() < .08:
        return None

    # A single loud impulse, a loop or two clocks drifting apart is poor evidence.
    # Require agreement in separate parts of the overlap, allowing a few ms of jitter.
    start, end = int(lo[best]), int(hi[best])
    width = min(3000, (end-start)//3)
    matches = []
    for pos in np.linspace(start, end-width, min(7, (end-start)//width), dtype=int):
        left = x[pos:pos+width]
        right = y[pos+delay:pos+delay+width]
        scale = np.linalg.norm(left)*np.linalg.norm(right)
        if scale <= width*16:
            continue
        peak = np.abs(np.correlate(right, left, 'full')[width-41:width+40])/scale
        if peak.max() >= .22:
            matches.append(int(peak.argmax())-40)
    if len(matches) >= 2 and max(map(abs, matches)) <= 5:
        return delay, round(min(score, 1.), 4)


def measure(cfg, a, b, hint=None):
    """Search the pair even with wrong camera clocks. Bound memory on long recordings."""
    require(a.get("audio") and b.get("audio"), "Both originals need audio.",
            "Confirm the same visible instant with --at-ms A B.")
    limit = 300_000
    windows = []
    for i, asset in enumerate((a, b)):
        lo, hi = asset["range"]
        if hi-lo > limit:
            require(hint is not None, "Long recordings need an approximate shared instant.",
                    "Use --at-ms A B to centre a five-minute search on each recording.")
            lo = max(lo, min(hint[i]-limit//2, hi-limit))
            hi = lo+limit
        windows.append((lo, hi))
    signals = [inventory.pcm(cfg, asset, *span) for asset, span in zip((a, b), windows)]
    match = correlate(*signals)
    if match:
        delay, score = match
        return windows[1][0]-windows[0][0]+delay, score
