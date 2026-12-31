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
- Use one composition with multiple timed elements for graphics throughout a cut. Keep critical text clear of the action. Reposition or reflow for portrait. Check legibility, frame edges, flashes and timing on both sides of each cut. Foreground segmentation is outside this workflow.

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
- The sample places the badge on the right. Mirror it for a subject near the right edge. Review headroom, edge clearance and label legibility at both extremes of scale. This is a foreground overlay. No segmentation or depth mask is applied.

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
