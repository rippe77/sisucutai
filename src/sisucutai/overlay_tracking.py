"""Track a chosen patch in an already framed shot for a local graphics overlay."""
import cv2
import numpy as np

from . import follow, tracking
from .core import require


def patch(frame, centre, size):
    return cv2.getRectSubPix(frame, tuple(np.rint(size).astype(int)), tuple(centre.astype(float)))


def advance(prev, frame, centre, size):
    """Estimate translation and uniform scale from locally consistent point motion."""
    w, h = np.rint(size).astype(int)
    x, y = np.rint(centre-size/2).astype(int)
    area = prev[y:y+h, x:x+w]
    points = cv2.goodFeaturesToTrack(area, 90, .008, max(3, min(w, h)/18))
    if points is None or len(points) < 5:
        return None
    points += np.float32([x, y])
    win = min(21, max(9, (min(w, h)//5)*2+1))
    opts = dict(winSize=(win, win), maxLevel=3)
    q, ok, err = cv2.calcOpticalFlowPyrLK(prev, frame, points, None, **opts)
    back, rev, _ = cv2.calcOpticalFlowPyrLK(frame, prev, q, None, **opts)
    keep = (ok & rev & (err < 28) & (np.linalg.norm(back-points, axis=2) < 1.5)).ravel().astype(bool)
    if keep.sum() < max(5, len(points)*.35):
        return None
    src, dst = points[keep, 0], q[keep, 0]
    matrix, mask = cv2.estimateAffinePartial2D(src, dst, ransacReprojThreshold=2.)
    if matrix is None or mask.sum() < max(5, .55*len(src)):
        return None
    good = src[mask.ravel().astype(bool)]
    if np.linalg.norm(np.ptp(good, axis=0)) < .28*max(size):
        return None
    scale = np.linalg.norm(matrix[0, :2])
    if not .8 < scale < 1.25:
        return None
    return matrix[:, :2] @ centre + matrix[:, 2], size*scale


def measure(frames, boxes):
    """Return one normalized centre and extent per frame. Hide uncertain targets."""
    centre = pattern = prev = size = None
    velocity = np.zeros(2)
    lost = 0
    for i, frame in enumerate(frames):
        dims = np.array(frame.shape[::-1])
        hit = None
        if i in boxes:
            rect = np.array(boxes[i]).reshape(2, 2)*dims/1000
            centre, size = rect.mean(axis=0), rect[1]-rect[0]
            require(min(size) >= 12, "Choose a larger patch for the tracking box.")
            velocity[:] = 0
            hit = centre, size
        elif pattern is not None and lost <= 15:
            # Give a briefly obscured target half a second to reappear.
            if not lost:
                hit = advance(prev, frame, centre, size)
            if hit is None:
                predicted = np.clip(centre+velocity*min(3, lost+1), 0, dims)
                match = follow.locate(frame, pattern, predicted, lost)
                if match and match[0] > (.8 if lost else .72):
                    hit = match[1:]
        if hit is not None:
            pos, extent = hit
            if (min(extent) < 10 or np.any(pos-extent/2 < 0) or np.any(pos+extent/2 > dims)):
                hit = None
        if hit is None:
            lost += 1
            yield None
        else:
            velocity = .5*velocity + .5*(pos-centre)/(lost+1)
            centre, size = pos, extent
            pattern = patch(frame, centre, size)
            lost = 0
            yield [round(float(z), 6) for z in np.r_[centre/dims, size/dims]]
        prev = frame


def trace(path, start, count, boxes, size):
    """Use only the requested span on a 30 fps flat proof or shot."""
    with tracking.video(path) as cap:
        require(abs(cap.get(cv2.CAP_PROP_FPS)-30.) < .001,
                "Track a constant 30 fps proof with the final framing and timing.")
        width, height = size
        w, h = cap.get(cv2.CAP_PROP_FRAME_WIDTH), cap.get(cv2.CAP_PROP_FRAME_HEIGHT)
        require(abs(w*height-h*width) <= max(width, height), "Tracking video aspect does not match the graphic.")
        if start:
            require(cap.set(cv2.CAP_PROP_POS_FRAMES, start) and round(cap.get(cv2.CAP_PROP_POS_FRAMES)) == start,
                    "Could not seek to the selected tracking frame.")

        def images():
            for _ in range(count):
                ok, image = cap.read()
                require(ok, "Tracking video ends before the graphic.")
                scale = min(1., 960/max(image.shape[:2]))
                if scale < 1:
                    image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
                yield cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)

        return list(measure(images(), boxes))
