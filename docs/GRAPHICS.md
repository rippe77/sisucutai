# Local HyperFrames graphics

Use this optional path for animated typography, maps, graphic transitions or illustrations. Keep simple cards on the existing Python path. Choose effects that support the edit. Never run HTML from a download or a media file without reviewing the code. Treat a composition like any other local script.

## Setup

Use Node.js 24 and a local Chrome or Edge. Install once in the private data directory. This step contacts npm. No global installation or account is required.

```powershell
npm install --prefix .\tools\hyperframes --ignore-scripts --no-audit --no-fund --save-exact hyperframes@0.10.83 gsap@3.14.2 puppeteer-core@25.19.0
```

Set `HYPERFRAMES_BROWSER_PATH` for a nonstandard browser. The helper loads the pinned [HyperFrames runtime](https://github.com/heygen-com/hyperframes) directly, without CLI telemetry, update checks, hosted rendering or a preview server. It uses an offline browser page with a restrictive content policy. Only the composition is passed to the browser. Review third-party licences before distributing code, fonts or artwork.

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
