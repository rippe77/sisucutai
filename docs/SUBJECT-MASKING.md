# Object segmentation and graphics

SisuCutAI uses Meta's **Segment Anything Model 2.1 Hiera Large** ([`facebook/sam2.1-hiera-large`](https://huggingface.co/facebook/sam2.1-hiera-large/tree/665f8e2ad61cf5f53d65644ff27c8ee525124610)). The [local runtime](../src/sisucutai/mask_runtime.py) pins the model revision and verifies its files. Inference runs on CUDA or CPU. A box and optional points select a visible object, such as a skier, a backpack or a board.

One title can pass behind several people on the same graphics track. Each selection ID has its own video session, crop and mask. Several points can share an ID to select a group. A moving label can use a separate optical track for its position and scale.

[![A single box surrounds skiers A and B. Two independently tracked masks make the same title transparent behind both skiers.](subject-mask.svg)](subject-mask.svg)

The colours distinguish the two IDs. Each mask stores opacity and can have soft edges, holes and disconnected regions. For installation, commands and the full parameter table, see [Select objects and regions](GRAPHICS.md#select-objects-and-regions) and [mask controls](GRAPHICS.md#tune-the-mask-for-a-shot).

## Data flow and feedback

[![Per-ID SAM inference, crop feedback, cached scores and the combined or split output layers](subject-mask-pipeline.svg)](subject-mask-pipeline.svg)

Read the top row from left to right. The amber path uses the raw scores from frame `n` to choose a crop for frame `n + 1`. The blue path reads the recorded crop and scores for the **same** frame `n`. This separation lets the editor change the edge threshold without moving the crop or rerunning the video model. The bottom row combines masks after mapping them back to the output frame.

## One box or several

[Select objects and regions](GRAPHICS.md#select-objects-and-regions) with a shared box and one or more points per ID. The ID can represent a person, a rock, a surface or a group. It has no semantic meaning to SAM. The box prompts the model and does not clip the final mask.

- The first three rows run separately for each ID, one after another. In the shared-box shortcut, each ID gets its own positive points and all other IDs' points as negatives. Each pass has independent temporal memory. A new box resets just that ID. A scene file can supply independent boxes and points explicitly.
- Points sharing an ID guide a single session. The optional group mode keeps the combined bounds of all connected regions with at least 64 score cells. This helps the crop follow a pair that moves apart. If one disappears, the other may still give the group a high presence score.
- [The compositor](../src/sisucutai/object_layers.py) maps each soft matte to its recorded rectangle on the output frame. It combines opacities **after** mapping. Taking the maximum avoids double attenuation where masks overlap. A single RGBA graphic can therefore pass behind any number of selected objects. Explicit layers can instead use the intersection, subtract a selection or invert a video mask.
- A cutout combines RGB decoded from the corresponding flat video frame with the mask as straight alpha. The compositor blends layers in order and writes one top-level sequence. Optional individual sequences keep the same zero-based clock. The [Resolve exporter](../src/sisucutai/timeline.py) places each at the same card start and skips the flattened copy. Existing sequences can also be stacked without inference.

### Resolve track layout

[![One masked title on V2 compared with an intact title on V2 and transparent skier cutouts on V3 and V4.](subject-mask-tracks.svg)](subject-mask-tracks.svg)

The example shows the title interval with two independently selected IDs. A single group mask can hide the same title behind both skiers but cannot isolate them on separate tracks. For separate tracks, keep the IDs distinct or [stack separate renders](GRAPHICS.md#reuse-separate-renders). See the [Resolve handoff](../TRIP-EDITS.md) for export settings.

## From video time to a model input

[graphics.render](../src/sisucutai/graphics.py) takes an already framed, constant 30 fps shot with the same aspect ratio and timing as the intended graphic. Overlay frame `i` corresponds to source frame `track_start + i`. The duration is a frame count. A change to camera motion, a speed ramp or a cut requires a matching reference video.

The editor supplies a whole-subject box in thousandths of the full frame. Optional positive and negative points identify pixels to include or exclude. A further box starts a new SAM video session, resets the reference area, initialises a new crop centre and clears the motion and edge history. The first box can come after frame zero. Earlier frames use the missing-mask policy.

[foreground.plan](../src/sisucutai/foreground.py) sizes the initial moving crop from the longest side of any supplied box in image space, multiplied by 1.33 by default. The worker enforces a 1024-pixel minimum on each axis, limited by the actual source dimensions. The crop can also be fixed, including the entire view.

For each frame, [sam_worker.segment](../src/sisucutai/sam_worker.py) reads the crop at source resolution and resizes it in memory to 1024 × 1024 with OpenCV `INTER_AREA` by default. It converts BGR to RGB and maps prompts into this grid. For source point `(x, y)`, crop origin `(L, T)` and crop dimensions `(w, h)`, the mapped position is

```text
u = 1024 × (x − L) / w
v = 1024 × (y − T) / h
```

A full 3840 × 2160 frame and a 1280 × 1280 crop both produce the same input dimensions. The crop gives the skier more samples across the body. The full view leaves room for unpredictable movement. A non-square input is scaled independently on each axis and mapped back through the same rectangle.

## What SAM returns

SAM 2.1 Hiera Large propagates the prompted object through its video session. Each inference returns a 256 × 256 grid of signed pixel scores, called logits. The worker also reads the object's presence logit and converts it to a score with a sigmoid. Three independent thresholds answer different questions.

| Question | Default | Effect of a failed check |
| --- | --- | --- |
| Can this region steer the **next crop**? | `--mask-min-area 0.20` | Hold the crop and clear its recent bounds. Continue inference. |
| Can the overlay use the **current mask**? | `--mask-presence 0.50` | Apply the missing-mask policy. |
| How much should this **pixel** hide the artwork? | `--mask-threshold 0.45` | Values below the midpoint hide less of the graphic. Softness controls the transition. |

A small visible glove can score highly for presence while failing the steering test. The title still passes behind the glove. Presence alone cannot establish that the full person is visible.

## Steering the next crop

1. Threshold the raw grid at zero and find the largest connected region by default. In group mode use the combined bounds and summed areas described above. The final artwork threshold has no influence on this step.
2. Compare its area with the complete positive area at the last prompt. Convert each count to source area using `count × w × h / 256²` and the crop dimensions at that frame. Ignore regions smaller than 64 grid cells, smaller than the configured area fraction, or covering at least 95% of the grid.
3. Map accepted bounds back to source coordinates. Keep the union of the last eight accepted rectangles by default. At 30 fps these cover about 0.27 seconds. On the first accepted observation after a gap, steering resumes with a fresh history.
4. On each axis, ignore small offsets near the centre, then move toward the union with gain 0.5. Protect a 10% margin and limit the translation step to 6% of the current span before resizing. Grow the window when translation cannot provide clearance. The source boundary limits available space.
5. Shrink only after the history fills and the padded union, safety margin and size floor leave over 2.5% spare room relative to the shorter side. Reduce each dimension by about 1% of the shorter side per frame. The crop may become smaller than the initial box plus its padding.

The stored crop belongs to the frame that produced the scores. Steering affects the following frame. A sudden jump can still cross the crop edge. Check `occlusion.first_crop_contact` and add a correction box or widen the crop when needed.

## Masking a skier in powder

These screenshots show the default single-ID crop behaviour in one 30 fps shot through a zoom and a burst of snow. The teal rectangle marks the source crop. Gold shows the predicted silhouette. **Relative area** compares the largest connected region with the initial mask in source pixels. It can exceed 100% as the skier gets larger in the frame.

### Zoom in · frame 33

At 1.72× zoom the crop has grown to 1907 × 1908 pixels. The preview title passes behind the skier. The model still receives a 1024 × 1024 image.

![The guide shows a teal crop around the skier, a gold silhouette and a relative area of 272.1% at 1.10 seconds.](subject-mask-zoom.jpg)

### Hold through spray · frame 90

Snow hides most of the skier. The remaining glove and arm cover 10.1% of the starting area, below the 20% steering threshold. The crop stays in place while SAM keeps processing frames. The title has already faded.

![A small gold fragment remains over the glove and arm while the 1999 × 2000 crop holds at 3.00 seconds.](subject-mask-hold.jpg)

### Resume following · frame 98

The jacket reappears and the relative area rises to 57.0%. The crop dimensions still match frame 90 because this detection guides the **next** frame. The skier’s legs are still obscured.

![The gold silhouette now covers the skier’s upper body and the guide reports Follow at 3.27 seconds.](subject-mask-return.jpg)

## Making transparent artwork

[foreground.matte](../src/sisucutai/foreground.py) bilinearly interpolates the logits to 1024 × 1024. It shifts the cutoff by the logit of the chosen pixel threshold `t`. With softness `s > 0`, the foreground opacity `M` is

```text
z = interpolated_logit − log(t / (1 − t))
M = clamp(0.5 + z / (2 × s), 0, 1)
```

Zero softness uses a hard `z > 0` test. Optional dilation or erosion adjusts the outline. Gaussian feathering follows, with a default sigma of 0.65 mask pixels. Temporal smoothing is off by default. When enabled it aligns the previous mask by translation and blends only if the bounding areas are similar.

[foreground.apply](../src/sisucutai/foreground.py) uses the recorded crop to map the matte to the requested HD or 4K output. For each pixel inside that rectangle it multiplies the browser-rendered straight alpha by the inverse of the bilinearly resized matte.

```text
output_alpha = artwork_alpha × (1 − M)
```

For example, a title pixel with 80% opacity behind a 75% foreground mask has 20% opacity after masking. RGB and alpha outside the crop stay unchanged on accepted frames. Missing masks hide the whole overlay by default. `show` keeps the original artwork and `error` stops the render. A sequence with no usable masks fails.

### Final composite · frame 33

Compare this frame with the [diagnostic view at the same instant](subject-mask-zoom.jpg). The final HyperFrames title uses different lettering. The skier’s arm and torso hide parts of the letters while the background stays visible through the gaps.

![The final red JAPAN title sits behind the skier’s arm and torso, with no tracking guides.](subject-mask-composite.jpg)

## Runtime and reuse

[mask_runtime.py](../src/sisucutai/mask_runtime.py) pins the model revision and verifies local files by SHA-256. A separate Python process runs offline. Automatic device selection prefers CUDA and can restart on CPU after CUDA memory exhaustion. The browser receives the composition and any independent optical track. Video decoding and segmentation stay in the local worker.

| Stored data | When it can be reused |
| --- | --- |
| `analysis/graphics/masks/<key>/scores.bin` and `result.json` | Source fingerprint, timing, aspect, prompts, device request, model, input sampling and crop controls match. |
| Transparent PNG frames and `graphics.json` | The score key, artwork code, graphics dependencies, optical track, output size and finishing controls also match. |

The binary cache stores one little-endian float16 grid per inferred frame, 128 KiB each or 3.75 MiB per second at 30 fps. JSON stores crop coordinates and presence scores. Changing the title, edge settings, presence cutoff or HD/4K output can reuse inference. Changing the starting box, points or steering sensitivity changes the model inputs. Inspect `occlusion.scores_reused` and top-level `reused` separately.

## Verification

[Model boundary tests](../tests/test_foreground.py) and [layer tests](../tests/test_object_layers.py) exercise crop boundaries, resets, device fallback, cache reuse, frame alignment and alpha preservation with synthetic inputs. For a real shot, check a quick turn, a partial obstruction and the first visible frame after it. Inspect the decoded composite. A nonempty mask may still miss a pole, include snow or follow the wrong person.
