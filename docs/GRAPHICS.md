# Local HyperFrames graphics

Use this optional path for animated typography, maps, graphic transitions or illustrations. Keep simple cards on the existing Python path. Choose effects that support the edit. Never run HTML from a download or a media file without reviewing the code. Treat a composition like any other local script.

## Setup

Use Node.js 24 with npm and a local Chrome or Edge. Full setup includes graphics. For graphics alone, run the following from the checkout. The installer uses the [npm lock](../tools/hyperframes/package-lock.json) and keeps packages in the private data directory.

```powershell
.\scripts\setup.ps1 -Graphics
.\.venv\Scripts\sisucutai.exe doctor --deep
```

Set `HYPERFRAMES_BROWSER_PATH` for a nonstandard browser. The helper loads the pinned [HyperFrames runtime](https://github.com/heygen-com/hyperframes) directly, without CLI telemetry, update checks, hosted rendering or a preview server. It uses an offline browser page with a restrictive content policy. The browser receives only the composition, local animation libraries and optional target measurements. The video stays outside the browser. Review third-party licences before distributing code, fonts or artwork.

For `--three`, the renderer uses local esbuild to bundle the pinned Three.js modules in memory. Existing compositions keep using `window.THREE`. Older private installations can keep using matching packages. See [component maintenance](DEPENDENCIES.md) for upgrades.

## Make a graphic

Copy [the sample](../examples/graphics.html) under the private data root as `art/intro.html`. Run from that root with an existing project.

```powershell
.\sisucutai.cmd --json graphics --project weekend --html art/intro.html --aspect 16:9 --frames 90
.\sisucutai.cmd --json graphics --project weekend --html art/intro.html --aspect 9:16 --frames 90
```

The result's `art` is a data-relative directory of straight-alpha PNG frames starting at 0000.png. Use the matching directory for `title_art` or `credit_art` in the film script. Set the corresponding time range, for example `"title_time": [1, 4]` for 90 frames. Animated art plays once from that start frame with its own fades. Match the length exactly. The same artwork goes to the master and to Resolve when explicitly exported with `--overlay`. Check the **decoded** composite. Shot previews are for camera review.

Use `--hd` for a quick 1080p proof. Regenerate at the default 4K for a 4K film. Code, dimensions, frame count and tool versions determine the cache directory. Change the source to create a new sequence. The project keeps the source snapshot and previous runs. Installed fonts and browser builds can affect pixels on a new computer.

## Authoring

- Supply a single HTML fragment. Use inline CSS, JS, SVG, Canvas and embedded data images or fonts. Remote and filesystem assets are unavailable. Keep backgrounds transparent and audio in the film mix.
- The helper supplies GSAP, `window.__timelines` and `window.sisu` with width, height, frames and fps. Use one root composition with matching dimensions, 30 fps and duration. Register a paused timeline as in the sample. The runtime seeks each frame at n/30 seconds. Drive drawing from timeline time, including on reverse seeks. Avoid wall clocks and unseeded randomness.
- Use one composition with multiple timed elements for graphics throughout a cut. Keep critical text clear of the action. Reposition or reflow for portrait. Check legibility, frame edges, flashes and timing on both sides of each cut. For a brief overlap, see [select objects and regions](#select-objects-and-regions).

## Three.js inside HyperFrames

Copy [the 3D badge](../examples/three-label.html) to `art/badge.html` in the data root. A local preview without a tracking video places the rotating marker at the centre.

```powershell
.\sisucutai.cmd --json graphics --project weekend --html art/badge.html --aspect 9:16 --frames 60 --hd --three
```

With `--three`, the helper loads the pinned core build as `window.THREE` before the composition runs. No CDN, module imports or extra loaders are needed. HyperFrames seeks the paused GSAP timeline, calls the optional `sisu.draw({frame, time, target})` once for that output frame, waits for it to finish and captures the transparent page. Use seconds for `time`, a transparent renderer and `preserveDrawingBuffer: true`. Drive 3D transforms from the timeline or the supplied time. Avoid independent animation loops.

The browser chooses the WebGL 2 implementation. The result's `webgl` field reports a renderer hint (`hardware`, `software` or `unknown`) from a test context. Both GPU and software implementations can work. Render time and pixels may differ. If WebGL 2 is unavailable, choose another local browser or a 2D composition. A cached result describes the original render.

## Follow a subject

Pick one visible, textured region on the final flat shot, such as a jacket, a sign or the side of a vehicle. Use a constant 30 fps proof or shot inside the private data directory with the final framing, retiming and zoom already applied. Tracking works independently of Three.js. The director chooses the subject and label placement. OpenCV measures the track locally with no model requests.

```powershell
.\sisucutai.cmd --json graphics --project weekend --html art/badge.html --three --hd `
  --aspect 16:9 --frames 90 --track-video art/shot.mp4 --track-start 60 `
  --track-box 0 420 300 550 630
```

- `--track-start` is the zero-based frame in the proof corresponding to overlay frame zero. Here the overlay covers proof frames 60–149. When the proof starts at film time zero, set `title_time` to `[2,5]`.
- `--track-box FRAME LEFT TOP RIGHT BOTTOM` uses an overlay-relative frame and thousandths of the view. The example uses 42–55% of frame width and 30–63% of frame height. Keep the patch tight to the subject and leave out moving limbs, other people and background. Aim for at least 12 pixels per side at a 960-pixel long edge.
- Repeat the option to correct drift or resume after an obstruction, for example `--track-box 48 510 320 610 575`. Use the same part of the subject. Start a new track at cuts and track each aspect independently. The same measurements can be reused for a different style or 4K artwork with identical timing and framing.
- The tracker checks optical flow in both directions and estimates uniform scale and movement from agreeing points. A local template search can recover a briefly obscured patch. After half a second of missing evidence, supply another box. Inspect `tracking.visible`, `tracking.first_missing` and the decoded overlay. A similar-looking object, a turn, an occlusion or background detail may fool the tracker.
- `target` is null before the first box and on missing frames. Hide the label on those frames. Otherwise `target.x` and `target.y` are the centre in output pixels from the top left. `width` and `height` are the patch dimensions. `scale` is the square root of the area ratio to the first box. This measures apparent size including zoom, without estimating physical distance or reconstructing a 3D scene.
- The sample places the badge on the right. Mirror it for a subject near the right edge. Review headroom, edge clearance and label legibility at both extremes of scale. This sample uses a normal foreground overlay.

For a simple HTML label, add the following to the [2D example](../examples/graphics.html) inside its script. Apply tracking to the parent so GSAP can still animate the child.

```js
sisu.draw = ({target}) => {
  scene.style.visibility = target ? "visible" : "hidden";
  if (!target) return;
  const {x, y, height, scale} = target;
  scene.style.transform = "translate(" + (x-sisu.width/2) + "px," +
    (y-height/2-sisu.height/2-0.1*sisu.height*scale) + "px) scale(" + scale + ")";
};
```

## Select objects and regions

The optional segmentation model is Meta's **[SAM 2.1 Hiera Large](https://huggingface.co/facebook/sam2.1-hiera-large/tree/665f8e2ad61cf5f53d65644ff27c8ee525124610)**. Install it once with `.\scripts\setup.ps1 -Masks` from the checkout. Use a flat shot at 30 fps with the final framing, timing and aspect. All examples below run in the data workspace. Replace the sample coordinates with points from your own frame.

### One box, two selections, one title

```powershell
.\sisucutai.cmd --json graphics --project weekend --html art/title.html --hd `
  --aspect 16:9 --frames 60 --track-video art/shot.mp4 `
  --mask-box 0 180 185 793 987 `
  --mask-select blue 295 437 --mask-select olive 670 667
```

Draw one box around both skiers and point inside each. The two names identify independent masks. The result is **one** transparent animation. Use its `art` path as `title_art` or `credit_art`. Type `rock1` and `rock2` for two rocks if you like. Names are local IDs. The model uses the point coordinates. A big box alone can pick up one person, both or some of the surroundings.

- `--mask-box FRAME L T R B` uses thousandths of the full image. `--mask-select ID X Y` uses that same frame and coordinate system. Name each object once or add more points to refine it. For each ID, points on the other IDs become negative prompts. Exclude an extra object with `--mask-point 0 508 380 0`. Use the JSON form below for overlapping selections, different boxes or corrections later in the shot.
- For **one shared mask** in a single SAM pass, give both points the **same ID** and add `--mask-group`. This keeps substantial disconnected regions in the moving crop. It cannot force SAM to recognise both. Independent IDs are preferable for separate motion, crossings or different edge settings.
- Omit `--html` for an RGBA cutout of the selected pixels. With HTML, a title or a Three.js composition can pass behind all selected objects without copying any picture pixels into the graphic. Add `--track-box` separately to move the label with one textured feature.
- Add `--split-layers` only when editing individual layers in Resolve. The default split stack contains the intact HTML graphic if supplied, followed by one cutout per ID in prompt order. The combined top-level animation remains available for the film master. The cutouts contain actual source RGB, so match the shot's grade as well as the timing. Split output takes more disk space.
- Each independent ID runs a separate local SAM pass on a cache miss. Check `objects.<id>.visible`, `first_missing`, `first_crop_contact` and `scores_reused` for every ID. A missing cutout is transparent. With `on_lost: hide`, a missing required object hides the graphic. With `show`, remaining objects still mask it. Use `error` to stop. If a selected ID never produces a usable mask, the job fails.

For a fast zoom, test a wider initial crop such as `--mask-padding 3 --mask-margin 0.16`. These settings leave more room to move at the expense of detail on thin objects. Inspect the first large change in scale, then the narrowest gap between objects. A high presence score for a group can mean only one member is still visible. If an unwanted edge appears on the other rider in a separate cutout, try `--mask-threshold 0.6` and check for lost poles and gloves before accepting it.

### Reuse separate renders

You can also run the command once per selection without HTML. Keep the same framing, start and frame count. To stack existing renders, save just the layer list in a JSON object, replacing the paths with the returned `art` folders.

```json
{"layers": [{"id":"back","art":"art/cutout-a"}, {"id":"front","art":"art/cutout-b"}]}
```

Run `graphics --project weekend --hd --aspect 16:9 --frames 60 --objects art/stack.json --split-layers`. This reads the two RGBA sequences directly. No video or SAM pass is required. Each sequence carries its own mask in its alpha channel. Omit `--split-layers` if you only need the composite.

### A surface with several positive points

```powershell
.\sisucutai.cmd --json graphics --project weekend --hd --aspect 16:9 --frames 30 `
  --track-video art/shot.mp4 --mask-full-frame --mask-box 0 0 0 1000 1000 `
  --mask-select ground 155 345 --mask-select ground 485 911 --mask-select ground 573 620 `
  --mask-point 0 427 359 0 --mask-point 0 761 724 0
```

Point at different parts of the visible snow and exclude the riders. A fixed full-frame crop prevents the window from following an isolated patch of snow. Inspect the horizon, shaded snow and foreground obstacles. SAM can select a patch or merge several surfaces. The result is a two-dimensional region, with no depth or ground-plane estimate.

### Layer order and independent adjustments

Save the following as `art/selection.json`. Use `--objects art/selection.json` in place of the box and selections. Keep the same `--track-video`, `--html`, aspect and frame count.

```json
{
  "boxes": [[0, 180, 185, 793, 987]],
  "objects": [
    {"id": "blue", "mask": {"point": [[0, 295, 437, 1], [0, 670, 667, 0]], "threshold": 0.53}},
    {"id": "olive", "mask": {"point": [[0, 670, 667, 1], [0, 295, 437, 0]], "feather": 1}}
  ],
  "layers": [
    {"id": "back", "objects": ["blue"], "saturation": 0.6},
    {"id": "title", "art": "html"},
    {"id": "front", "objects": ["olive"], "exposure": 0.2}
  ]
}
```

Here the title covers the blue jacket and passes behind the olive one. The order is fixed from bottom to top. Split the shot or change the artwork when depth order changes. Omit `layers` for the automatic combined mask or cutout. An object's own `boxes` replaces the shared list. Additional box frames reset only that object's session. Options in `mask` override CLI defaults. Drop the `--mask-` prefix and use underscores, for example `min_area`, `on_lost`, `point` and `crop`. A fixed full-frame crop is `[0, 0, 1000, 1000]`.

| Layer field | Purpose |
| --- | --- |
| `id` | Unique name for a layer. Use short IDs with letters, digits, underscores or hyphens. |
| `objects` | Draw pixels from the flat shot through the selected masks. Set `invert` to true to target the rest of the frame. |
| `exposure`, `saturation`, `contrast`, `blur` | Optional adjustments to a video layer. RGB gain in stops (−4 to 4), saturation and contrast factors (0 to 4), Gaussian radius in output pixels (0 to 100). These are baked into the pixels. |
| `art` | Use `"html"` for the current trusted HTML, a local PNG path or a rendered RGBA sequence directory relative to the data root. Match size and sequence length. |
| `behind` | On an art layer, reduce alpha using the named object IDs. Omit for unobstructed art. |
| `combine` | On `objects` or `behind`, use `union` (maximum opacity), `intersection` (minimum) or `subtract` (first minus the union of the rest, floored at zero). |

To blur only the background, use a single layer such as `{"id":"snow","objects":["blue","olive"],"invert":true,"blur":8}` over the matching shot. Blur can bleed across the edge. For a replacement background, put `{"id":"scene","art":"art/background.png"}` below `{"id":"pair","objects":["blue","olive"]}`. An opaque background covers the base shot. Extracting a cutout leaves the original intact and cannot reconstruct pixels hidden behind an object.

See the [track layout comparison](SUBJECT-MASKING.md#resolve-track-layout). With `--split-layers`, explicit layers keep their order and grouping. Use the resulting top-level `art` in the film script and request [Resolve export](../TRIP-EDITS.md) with `--overlay`. Move the generated layers folder and `graphics.json` together with the top-level frames if relocating the artwork within the workspace. Without `--overlay` the Resolve export omits the graphics.

<a id="behind-one-person-experimental"></a>

## Single selection and mask controls (experimental)

[See the skier example](SUBJECT-MASKING.md#masking-a-skier-in-powder) for screenshots of zooming, holding the crop through snow and resuming tracking.

See [how the crop, SAM video session and alpha mask work together](SUBJECT-MASKING.md) for coordinate mapping and the cache format. Open the [technical data flow diagram](SUBJECT-MASKING.md#data-flow-and-feedback) to trace one frame.

Use this effect for a brief overlap when a subject passes in front of lettering or a 3D graphic. The mask reduces the **whole graphic's** alpha. Keep key information readable and review the decoded composite. Ordinary overlays need no model.

Install [SAM 2.1 Hiera Large](https://huggingface.co/facebook/sam2.1-hiera-large) once from the checkout with `.\scripts\setup.ps1 -Masks`. Use `-Config PATH` for a separate workspace. This explicit option installs the graphics dependencies and an isolated Python 3.13 environment under the private data root. Allow several GB for PyTorch and the verified weights. Setup selects CUDA wheels when it finds `nvidia-smi`. Rendering works offline. No video is sent to the browser or a model service.

Use a 30 fps flat shot with final framing and timing. Prefer the full-resolution source even for an HD graphics proof. Set `--track-start` to the video frame where the graphic begins. For a stationary title, use the following command from the private workspace. Replace the sample coordinates with a tight box around the **entire visible subject** on the first frame.

```powershell
.\sisucutai.cmd --json graphics --project weekend --html art/title.html --hd `
  --aspect 16:9 --frames 90 --track-video art/shot.mp4 --track-start 0 `
  --behind-object --mask-box 0 420 110 640 580
```

- `--behind-person` remains an alias for `--behind-object`. Both can mask a person, another object or a surface.
- A box is `FRAME LEFT TOP RIGHT BOTTOM` in thousandths of the full image from the top left. Frame zero is the first **overlay** frame. Repeat `--mask-box` to restart segmentation after an obstruction or drift. A stationary title needs no tracking callback.
- To guide segmentation directly, repeat `--mask-point FRAME X Y LABEL` on a box frame. Use full-image coordinates from 0 to 999 inside the crop. Put label `1` inside the subject and `0` on unwanted background or another person. For example, with the box above add `--mask-point 0 510 300 1 --mask-point 0 425 555 0` if those positions show the jacket and snow. Points guide the model without forcing exact alpha values. On a later frame, provide a new box with the points. Changing prompts reruns SAM.
- For a moving label add `--track-box` on a textured patch and supply `sisu.draw` as above. Motion tracking controls the label independently. Without `--mask-box`, SAM uses the tracking boxes, so use separate boxes when the tracker covers just a torso.
- The crop follows the largest connected mask region using recent bounds in source coordinates. It ignores small movements near the centre, shifts up to 6% per axis before growth and widens when the observed subject would otherwise get too close to an internal edge. It can shrink below the starting size by about 1% per frame once the buffer is full. A gap clears the buffer. A correction box restarts tracking at the initial crop size. The safety margin cannot recover pixels outside the source or anticipate sudden movement in the next frame. OpenCV resizes the source crop in memory to 1024 × 1024 using `INTER_AREA` by default at all crop sizes. The 256 × 256 score map is bilinearly interpolated before thresholding. The resulting matte is resampled bilinearly to the output crop. The final overlay stays at the requested HD or 4K size.
- Inspect `occlusion.visible`, `first_missing`, `moving`, `crop_pixels` (initial box), `min_crop_size`, `max_crop_size`, `device` and `options`. A partial silhouette still counts as a mask. If `first_crop_contact` is set, check that frame for clipping at an internal crop edge. Review fast hands, poles, spray, and the subject's first reappearance. Correct the box, widen the crop or shorten the effect if needed.

### Tune the mask for a shot

| Option | Default | Meaning |
| --- | --- | --- |
| `--mask-padding` | 1.33 | Crop side as a multiple of the longest prompt dimension, from 1 to 5. Increase for extended limbs or fast travel. |
| `--mask-group` | off | Use the combined bounds of regions of at least 64 score cells for crop steering. Only affects moving crops. |
| `--mask-follow` | 0.5 | Follow strength from 0 to 1. Zero fixes the crop around the union of all boxes. |
| `--mask-margin` | 0.10 | Target clearance as a fraction of each crop dimension, 0 to 0.25 per side. Zero disables resizing. Only used with a moving crop. |
| `--mask-buffer` | 8 | Keep the union of the last 1 to 60 accepted bounds in view. A larger buffer gives more travel room. |
| `--mask-min-size` | 1024 | Minimum automatic crop side in source pixels. Use 1024 or higher. On smaller sources each side is capped by the available pixels. |
| `--mask-min-area` | 0.20 | Minimum visible fraction of the starting mask for steering, 0 to 1. Keep the crop still through spray and resume on the first sufficient partial view. A new box resets the reference. |
| `--mask-crop L T R B` | automatic | Specify a fixed crop in thousandths enclosing all boxes. Include at least 1024 source pixels per axis or the full axis if shorter. Use instead of padding and moving crop controls. For the entire view use `--mask-full-frame`, shorthand for `--mask-crop 0 0 1000 1000`. Keep the full-subject prompt. The same 1024 × 1024 model input now represents the whole frame. |
| `--mask-resize` | `area` | Area-weighted resampling at every crop size, including full-frame input. Use `cubic` only for an explicit bicubic comparison. |
| `--mask-device` | `auto` | Prefer CUDA, use CPU if unavailable or after CUDA runs out of memory. Force `cuda` to fail instead of switching, or `cpu` to leave the GPU free. |
| `--mask-presence` | 0.5 | Minimum SAM object presence score, from 0.5 to less than 1. Raise to send uncertain frames through `--mask-on-lost`. A glove can still have high presence. |
| `--mask-threshold` | 0.45 | Pixel score cutoff between 0 and 1, exclusive. Lower to recover missing fabric or raise to exclude snow. |
| `--mask-softness` | 0.65 | Half-width of the transition around the cutoff in logit units, 0 to 8. Zero gives a hard threshold. |
| `--mask-expand` | 0 | Signed radius in mask pixels, −24 to 24. Try +1 to keep letters off clothing or −1 to reduce halos. |
| `--mask-feather` | 0.65 | Gaussian blur sigma in mask pixels, 0 to 12. Edge controls use the 1024-pixel grid. |
| `--mask-smoothing` | 0 | Previous mask weight after translation, 0 to 0.9. Can leave trails in fast motion. Gaps and new prompts reset it. |
| `--mask-on-lost` | `hide` | Hide the graphic on missing frames, `show` the original artwork or stop with `error`. Applies before the first prompt too. A sequence with no usable masks fails. |

Use `--mask-threshold` for **pixel sensitivity**. Try 0.35 if clothing disappears or 0.60 if too much background comes through. For **whole-frame acceptance**, inspect `occlusion.min_presence` and `below_presence`. SAM already suppresses absent objects below 0.5. Higher thresholds reject more masks but cannot ensure the silhouette is complete. These scores are model outputs, not calibrated accuracy estimates. Edge and presence changes reuse cached scores.

For partial obstructions, compare the largest connected mask area with the initial silhouette in source pixels. The default 20% threshold controls crop movement and growth only. SAM still processes every frame and usable partial masks still cut the graphic. Lower the threshold if a receding subject stops steering the crop. Raise it when a small visible fragment pulls the crop off course. The tracker always ignores isolated specks smaller than 64 score pixels.

Raw scores and crop positions stay in the project's `analysis/graphics/masks/` cache. Changing the HTML, edge controls, loss policy or output resolution reuses them when source, timing, aspect, prompts, device and crop settings match. Check `occlusion.scores_reused` for a new graphic or top-level `reused` for an identical render. Keep the shot short to limit inference time and cache size.
