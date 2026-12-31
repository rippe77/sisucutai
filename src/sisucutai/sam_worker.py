"""Offline SAM worker, launched with the isolated masking interpreter."""
from collections import deque
import gc
import json
import math
import os
from pathlib import Path


def recenter(span, limit, center):
    return min(limit-span, max(0, round(center-span/2)))


def axis(origin, span, limit, lo, hi, gain, margin):
    """First translate towards the subject. Grow if that cannot preserve the margin."""
    half = (hi-lo)/(2*span)
    error = ((lo+hi)/2-origin)/span-.5
    spare = max(0., .5-margin-half)
    delta = max(0., abs(error)-min(.05, spare))*gain
    if margin:
        delta = max(delta, abs(error)-spare)
    step = round(span*min(.06, delta))
    pos = max(0, min(limit-span, origin+(step if error > 0 else -step)))
    center = pos+span/2
    if not margin or span == limit:
        return center, span
    # Ignore a side already flush with the source boundary. No extra pixels exist there.
    reach = max(center-lo if pos > 0 else 0, hi-center if pos+span < limit else 0)
    needed = math.ceil(reach/(.5-margin))
    return center, min(limit, max(span, needed))


def follow(scores, rect, size, gain, min_area, margin, *, history, floor, padding, group=False):
    import cv2
    count, _, stats, _ = cv2.connectedComponentsWithStats((scores > 0).astype("uint8"))
    if count < 2:
        history.clear()
        return rect
    left, top, bw, bh, area = map(int, stats[1+stats[1:, cv2.CC_STAT_AREA].argmax()])
    if group:
        # Keep separated subjects inside one moving crop without chasing isolated specks.
        regions = stats[1:][stats[1:, cv2.CC_STAT_AREA] >= 64]
        if len(regions):
            left, top = map(int, regions[:, :2].min(axis=0))
            right, bottom = map(int, (regions[:, :2]+regions[:, 2:4]).max(axis=0))
            bw, bh = right-left, bottom-top
            area = int(regions[:, cv2.CC_STAT_AREA].sum())
    if not max(64, min_area) <= area < scores.size*.95:
        history.clear()
        return rect
    x, y, width, height = rect
    w, h = size
    # The crop itself moves, so retain bounds in source pixels, never crop coordinates.
    history.append((x+width*left/256, y+height*top/256, x+width*(left+bw)/256, y+height*(top+bh)/256))
    xs, ys, rs, bs = zip(*history)
    l, t, r, b = min(xs), min(ys), max(rs), max(bs)
    cx, new_w = axis(x, width, w, l, r, gain, margin)
    cy, new_h = axis(y, height, h, t, b, gain, margin)
    # Keep the initial shape until the source bounds constrain one dimension.
    growth = max(new_w-width, new_h-height)
    if not growth and margin and len(history) == history.maxlen:
        # Zoom back in slowly. Leave a small dead band between growing and shrinking.
        target = max(r-l, b-t)*max(padding, 1/(1-2*margin))
        safe = max(cx-l, r-cx, cy-t, b-cy)/(.5-margin)
        needed = math.ceil(max(target, safe))
        room = min(width-max(needed, floor[0]), height-max(needed, floor[1]))
        if room > .025*min(width, height):
            growth = -max(1, round(.01*min(width, height)))
    width, height = min(w, width+growth), min(h, height+growth)
    return recenter(width, w, cx), recenter(height, h, cy), width, height


def segment(job, device, windows, presence):
    import cv2
    import numpy as np
    import torch
    from transformers import Sam2VideoModel, Sam2VideoProcessor

    processor = Sam2VideoProcessor.from_pretrained(job["model"], local_files_only=True)
    model = Sam2VideoModel.from_pretrained(job["model"], local_files_only=True, use_safetensors=True).to(device).eval()
    boxes = {int(i): box for i, box in job["boxes"].items()}
    points = {int(i): group for i, group in job.get("points", {}).items()}
    first = min(boxes)
    gain = job.get("follow", 0)
    interpolation = cv2.INTER_CUBIC if job.get("resize") == "cubic" else cv2.INTER_AREA
    windows.clear()
    presence.clear()
    cap = cv2.VideoCapture(job["video"])
    try:
        if not cap.isOpened() or abs(cap.get(cv2.CAP_PROP_FPS)-30.) >= .001:
            return "fps"
        w, h = (round(cap.get(prop)) for prop in (cv2.CAP_PROP_FRAME_WIDTH, cv2.CAP_PROP_FRAME_HEIGHT))
        if min(w, h) <= 0 or abs(w/h-job["aspect"]) > 1/h:
            return "aspect"
        start = job["start"]+first
        if start and (not cap.set(cv2.CAP_PROP_POS_FRAMES, start) or round(cap.get(cv2.CAP_PROP_POS_FRAMES)) != start):
            return "seek"
        x, y, right, bottom = [round(v*n) for v, n in zip(job["crop"], (w, h, w, h))]
        width, height = right-x, bottom-y
        floor = min(w, job["min_size"]), min(h, job["min_size"])
        initial = max(width, floor[0]), max(height, floor[1])
        if gain:
            history = deque(maxlen=job["buffer"])
        elif initial != (width, height):
            if job.get("fixed_crop"):
                return "small"
            width, height = initial
            x, y = recenter(width, w, (x+right)/2), recenter(height, h, (y+bottom)/2)
        with torch.inference_mode(), open("scores.bin", "wb") as stream:
            for i in range(first, job["frames"]):
                ok, image = cap.read()
                if not ok:
                    return "short"
                if i in boxes and gain:
                    history.clear()
                    width, height = initial
                    l, t, r, b = boxes[i]
                    x = recenter(width, w, (l+r)*w/2000)
                    y = recenter(height, h, (t+b)*h/2000)
                windows.append([x/w, y/h, (x+width)/w, (y+height)/h])
                roi = cv2.resize(image[y:y+height, x:x+width], (1024, 1024), interpolation=interpolation)
                inputs = processor(images=cv2.cvtColor(roi, cv2.COLOR_BGR2RGB), return_tensors="pt")
                if i in boxes:
                    session = processor.init_video_session(inference_device=device, inference_state_device="cpu",
                                                           video_storage_device="cpu")
                    index = 0
                    box = [max(0, min(1024, round((v*n/1000-offset)*1024/span)))
                           for v, n, offset, span in zip(boxes[i], (w, h)*2, (x, y)*2, (width, height)*2)]
                    if box[0] >= box[2] or box[1] >= box[3]:
                        return "crop"
                    prompts = {}
                    if i in points:
                        coords = [[(px*w/1000-x)*1024/width, (py*h/1000-y)*1024/height]
                                  for px, py, _ in points[i]]
                        if any(not 0 <= c < 1024 for pair in coords for c in pair):
                            return "point"
                        prompts = dict(input_points=[[coords]], input_labels=[[[p[2] for p in points[i]]]])
                    processor.add_inputs_to_inference_session(
                        inference_session=session, frame_idx=0, obj_ids=1, input_boxes=[[box]],
                        original_size=inputs.original_sizes[0], **prompts)
                out = model(inference_session=session, frame_idx=index, frame=inputs.pixel_values[0])
                scores = out.pred_masks.cpu().squeeze().numpy()
                logit = session.get_output(0, index, "object_score_logits", is_conditioning_frame=index == 0)
                presence.append(float(logit.sigmoid().item()))
                if scores.shape != (256, 256) or not np.isfinite(scores).all():
                    return "scores"
                scores.astype("<f2").tofile(stream)
                session.processed_frames.pop(index-1, None)
                if gain:
                    # A glove alone can survive a snow plume. Do not chase it.
                    if index == 0:
                        min_area = job["min_area"]*np.count_nonzero(scores > 0)*width*height
                    x, y, width, height = follow(scores, (x, y, width, height), (w, h), gain,
                                                 min_area/(width*height), job["margin"], history=history,
                                                 floor=floor, padding=job["padding"], group=job.get("group", False))
                index += 1
    finally:
        cap.release()
    return None


def main():
    os.environ.update(HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1", HF_HOME=str(Path.cwd()/"hf"))
    import cv2
    import torch

    cv2.setNumThreads(1)
    torch.set_num_threads(min(6, max(1, (os.cpu_count() or 2)//2)))
    torch.set_num_interop_threads(1)
    job = json.loads(Path("job.json").read_text(encoding="utf-8"))
    device = job["device"]
    if device == "auto":
        device = "cuda" if torch.cuda.is_available() else "cpu"
    if device == "cuda" and not torch.cuda.is_available():
        return dict(error="cuda")
    windows, presence = [], []
    try:
        return dict(device=device, error=segment(job, device, windows, presence), windows=windows, presence=presence)
    except torch.cuda.OutOfMemoryError:
        if job["device"] != "auto" or device != "cuda":
            return dict(error="memory")
    gc.collect()
    torch.cuda.empty_cache()
    return dict(device="cpu", error=segment(job, "cpu", windows, presence), windows=windows,
                presence=presence, fallback="cuda_oom")


if __name__ == "__main__":
    Path("result.json").write_text(json.dumps(main()), encoding="utf-8")
