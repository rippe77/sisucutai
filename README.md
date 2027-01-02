# SisuCutAI

**Find the few seconds you need in hours of footage.** SisuCutAI is a Windows command-line tool for searching large video collections, choosing camera angles and cutting films from ordinary video, native Insta360 X4 and [GoPro MAX 5.6K](GOPRO-MAX.md#native-gopro-max-56k) recordings and stitched **360° MP4** panoramas. Describe what you are looking for to an agent, then review the source timestamps and frames it finds.

> Find the rider in a blue jacket just before the trail splits. Show me the approach, the turn and the exit. Check the forward and rear views. Keep the original sound.

Once the footage is analysed, you can search for subjects, actions, places in a scene, spoken words or sounds. The local catalogue keeps the evidence for future cuts. A new brief or a portrait version can reuse the same observations.

Filmed the same run with two cameras? [Find overlapping angles](docs/MULTICAM.md), check their shared sound locally or mark a common instant by hand. You can correct a camera clock for one day and choose exactly where a second view helps the story. Linking recordings leaves the edit unchanged.

[Compare 360° framing, match colour and finish the sound](docs/FINISHING.md) on individual shots. Try four projections on the same move, balance shots against a reference shot and preview an optional 3D LUT before committing to a film look. Let a voice or a natural sound carry into the next picture.

## Why SisuCutAI?

**Sisu** is a Finnish word for the grit to keep going when things get tough. It takes a little sisu to sift through hours of footage for those few seconds when a skier nails a turn. **Cut** is the edit you make from moments like that. **AI** helps you find them.

On the command line, the name is `sisucutai`.

## An example from the field

[Watch Hokkaido 2026 Recap | Ski Touring & Freeride on YouTube](https://www.youtube.com/watch?v=tojwmudjbBs)

The project started with **78 Insta360 X4 recordings totalling 1 h 57 min 20 s**. Each camera original and its preview counted as one recording. The initial analysis measured motion, contrast and sound locally, then evaluated **1,235 sampled moments** using reduced views of the 360° scene. The finished 2 min 34 s edit uses 38 shots from 26 recordings.

A later analysis of the same library examined 4,037 sampled moments across all 78 recordings. It provided more detail for subsequent edits. These figures describe two runs on one collection. Sampling can miss brief events, especially during fast movement or occlusion.

The video is linked externally. The source recordings, sample frames and analysis stay with the editor.

## Animated overlays

Create [optional HyperFrames graphics](docs/GRAPHICS.md) with local HTML, CSS, SVG, Canvas, GSAP and Three.js. [Attach a label](docs/GRAPHICS.md#follow-a-subject) to a skier, vehicle or landmark. Local motion tracking moves and scales the artwork with the subject without per-frame AI calls. Render transparent artwork for either film shape and reuse the frames in a master or a separate Resolve graphics track.

To put a title behind [one or more objects](docs/GRAPHICS.md#select-objects-and-regions), isolate a subject or adjust a background, optionally install Meta’s **SAM 2.1 Hiera Large** with `.\scripts\setup.ps1 -Masks`. The [masking pipeline diagram](docs/SUBJECT-MASKING.md#data-flow-and-feedback) shows how each selection guides its next crop and how the masks combine into one graphic or [separate Resolve layers](docs/SUBJECT-MASKING.md#resolve-track-layout).

Want **over-the-top graphics**? Let the AI director design the effects or describe the look yourself in a single prompt.

> Turn this jump into a comic book panel. Pop an “AIR!” burst beside the skier, send 3D ice crystals spinning past the camera and keep the skier in view.

[![A frame from the POW! Hokkaido showcase with a skier in deep powder, a yellow AIR! burst, blue ice crystals and comic book speed lines.](docs/hyperframes-showcase.jpg)](docs/hyperframes-showcase.jpg)

## Finish a cut in DaVinci Resolve

Ask your agent to export a reviewed cut as an **OpenTimelineIO (OTIO) timeline**. You can trim individual shots in Resolve, move the titles, grade the footage and mix the camera sound separately from the music.

> Export the latest landscape cut to DaVinci Resolve. Give me two seconds of extra footage on each side of every shot and put the title and credits on a separate track.

[![Deep in Japan v2 in DaVinci Resolve 21. The title appears over a snowy mountain on V2, above the 34 shots on V1. Camera audio and music occupy separate tracks.](docs/davinci-resolve-timeline.jpg)](docs/davinci-resolve-timeline.jpg)

*Deep in Japan v2* after import into DaVinci Resolve 21. At the first cut, the camera sound continues for five frames into the next shot. You can adjust that cut on A1 without moving the picture on V1.

See [how to export and import the timeline](TRIP-EDITS.md#davinci-resolve-export) for the PowerShell command, handle length, optional graphics and Resolve project settings.

## Architecture

[![SisuCutAI architecture. The agent calls the Windows CLI. Local media processing and optional visual analysis with Codex or Claude Code feed a searchable SQLite catalogue. The editor reuses it to plan, render and review films.](docs/architecture.svg)](docs/architecture.svg)

The CLI coordinates one local media job at a time. Up to four workers can analyse different recordings in parallel. Each recording keeps its own conversation. Accepted results are saved locally so a later search or edit can reuse them.

- **Search across recordings.** Look for a subject by visible details, an action or a change in the scene. The agent turns your request into searches over stored descriptions and tags, then checks the strongest matches. Treat clothing as a visual clue. The tool does not verify identities.
- **Search across projects.** Use [read-only SQL](docs/DATABASE.md) to find footage by date, camera, available GPS metadata, speech, action or previous use. [Combine recordings from several projects](TRIP-EDITS.md#use-recordings-from-multiple-projects) in one film without copying the footage.
- **Find footage along a GPS track.** Index [GoPro MAX telemetry and GPX files](docs/DATABASE.md#gps-tracks) alongside X4, MAX and ordinary videos. Search by time, altitude or speed without sending a route to an online service.
- **Find jumps, falls and shouts on import.** The tool reads motion sensors in Insta360 X4 and [GoPro MAX originals](GOPRO-MAX.md#check-max-motion-on-a-ski-run) and analyses the sound of every recording locally. It estimates air time, strong forces and sudden speed changes. [See what it detects](EDITING-TOOLS.md#moments-found-on-import).
- **Cut to the beat or hold the shot.** Use bars and beats, [line up the action with a musical change](docs/FINISHING.md#time-the-action) or move one cut off the beat and return on the next.
- **Shape the movement.** Try slow motion, a speed ramp through a jump or a deliberate push towards a reaction. Preview the zoom and the sound before choosing a take.
- **Direct a 360° camera after recording.** Follow the route from a helmet camera, keep a rider in frame on a rear pole, track a subject or set manual camera keys. Check each crop in landscape and portrait.
- **Keep the sound.** Search locally transcribed speech, use natural audio, lower music during dialogue and export subtitle files. Supply your own music and credits.
- **Revise without losing earlier cuts.** Save feedback, camera paths and named revisions. The film workflow supports up to three minutes at 3840 × 2160 or 2160 × 3840. Review decoded frames and audio before delivery.

## Start on Windows

Already using SisuCutAI? After updating, run `.\scripts\upgrade.ps1` from the checkout to back up the catalogue and fill in recording metadata. See [upgrade and recovery](docs/DATABASE.md#update-an-existing-installation). The same script synchronizes the tested dependencies, including a managed [reframe360 build](USAGE.md#check-for-reframe360-updates).

Install Git, [uv](https://docs.astral.sh/uv/) and Python 3.11 or newer. Full setup also needs Node.js 24 with npm, Chrome or Edge and a signed-in [GitHub CLI](https://cli.github.com/) for the managed Windows x64 camera bundle. You can also supply the [tested Actions ZIP or an external build](USAGE.md#set-up-reframe360-on-windows). The camera bundle includes FFmpeg and FFprobe. For a minimal installation provide [FFmpeg and FFprobe](https://ffmpeg.org/download.html) with H.264 and AAC support. Put these tools on `PATH` for the offline development checks.

**Full setup is the default.** It installs the Python environment, two local audio models, the locked graphics packages including Three.js, and the managed native tools unless you configured an external renderer. The first run downloads large files. Use `.\scripts\setup.ps1 -Core` for a smaller installation. See [component maintenance](docs/DEPENDENCIES.md) for individual features, offline use and periodic update checks.

**For a new installation, keep a private workspace beside the Git checkout.** This keeps project files, settings and exports out of Git and lets you back them up together. Keep camera originals in their own folders.

Run these commands in PowerShell from the parent folder. If you already have a catalogue, keep your current settings and read [how storage layouts work](USAGE.md#separate-code-and-private-projects) before moving anything.

```powershell
git clone https://github.com/rippe77/sisucutai.git
Set-Location sisucutai

New-Item -ItemType Directory -Path ..\sisucutai-data -ErrorAction Stop
$settings = @'
data_root = '.'
storage_layout = 'split'
profiles_dir = '../sisucutai/profiles'

[privacy]
allow_codex_images = false
allow_claude_images = false
'@
New-Item -ItemType File -Path ..\sisucutai-data\settings.local.toml -Value $settings -ErrorAction Stop
$pointer = "config_file = '../sisucutai-data/settings.local.toml'"
New-Item -ItemType File -Path .\settings.local.toml -Value $pointer -ErrorAction Stop

.\scripts\setup.ps1
$cut = '.\.venv\Scripts\sisucutai.exe'
& $cut --help
```

Setup creates the Python environment and runs `doctor`. Check that `data_root` points to `sisucutai-data` and `database_dir` to its `database` folder. Check `flat_available` and `x4_available` for your intended sources.

Edit `..\sisucutai-data\settings.local.toml` for tool paths and privacy settings. The ignored file in the checkout contains only the pointer. Omitted settings inherit [the defaults](settings.example.toml). Run the examples below from the checkout.

| Task | Additional requirements |
|---|---|
| Offline demo, indexing and local catalogue | No model account required. The demo uses FFmpeg test patterns. |
| X4 footage | Matching INSV/LRV pairs and a Windows build with the 0.6 shot interface. [Install or build reframe360](USAGE.md#set-up-reframe360-on-windows) from the preferred [`rippe77/reframe360` branch `local-render-speed`](https://github.com/rippe77/reframe360/tree/local-render-speed). |
| GoPro MAX 5.6K originals | [Use the same build as X4](GOPRO-MAX.md#native-gopro-max-56k) and check `gopro_max_available` in `doctor`. Keep the optional matching `.LRV` beside the `.360` for analysis and previews. The original supplies telemetry, audio and final video. |
| 360° MP4 footage | A stitched, monoscopic 2:1 equirectangular panorama and FFmpeg with the `v360` filter. Examples include full-sphere GoPro MAX and Insta360 Studio exports. |
| Adaptive visual analysis | Codex CLI with ChatGPT sign-in, or Claude Code with claude.ai sign-in, and [explicit opt-in](USAGE.md#cloud-analysis). Model availability and usage limits depend on your account. |
| Local transcription and sound events | Included by default. Use `.\scripts\setup.ps1 -Audio` to install this feature separately. |
| Local HTML and Three.js graphics | Included by default. Run `sisucutai doctor --deep` for an offline [WebGL proof](docs/GRAPHICS.md). |
| Optional colour looks | [Install the 26 InQik LUTs](docs/FINISHING.md#install-the-inqik-luts) for Rec.709 footage from the publisher's ZIP. |
| NVIDIA acceleration | [Automatically detected](TRIP-EDITS.md#optional-nvidia-rendering) with a compatible GPU, drivers and FFmpeg. Software encoding is used when NVENC is unavailable. |

### Try a 25-second edit offline

```powershell
& .\.venv\Scripts\python.exe .\checks\acceptance.py --fixtures --out .\__pilot_demo__
```

Open `__pilot_demo__\review.html` locally. The four shots exercise timing, portrait framing and a silent section. Choose a new output directory to keep another run. This rehearsal needs no private footage, cloud calls or X4 camera.

### Search your own library

Choose a source folder outside the data directory. Indexing reads the files and checks recording pairs locally. Inspect unresolved items before analysis.

For new Insta360 X4 recordings, the agent asks once per import whether you used bare lenses, lens guards or ND filters. Tell it if the setup varied or you are unsure. When running the CLI directly, look for [`x4_lens_question`](EDITING-TOOLS.md#x4-lens-alignment) in the import result.

For **360° MP4** files, export the whole panorama so you can choose the viewing direction later. The importer reads spherical metadata automatically. For an eligible 2:1 MP4 without that metadata, the agent asks whether it is a 360° panorama or ordinary video. The project remembers your answer without changing the source. See [how to confirm a panorama](GOPRO-MAX.md#confirm-an-untagged-panorama). Stereoscopic 3D video with separate left and right eye views is unsupported.

```powershell
$sourceDir = Read-Host 'Folder containing your recordings'
& $cut --json index --project weekend --source $sourceDir
& $cut --json catalog --project weekend
```

For cloud analysis, read [what gets sent](USAGE.md#cloud-analysis) and sign in to Codex or Claude Code. Then set `allow_codex_images = true` or `allow_claude_images = true` under `[privacy]` in your local settings. Start with one recording. Remove `--limit 1` to continue through the remaining library when ready.

```powershell
& $cut --json doctor
& $cut --json analyze --library --recap --sampling general --project weekend --limit 1
& $cut --json status --project weekend
& $cut --json recap --project weekend --query 'blue jacket' --limit 5
```

Open `..\sisucutai-data\projects\weekend\analysis\conversation.html` for visual evidence. In the classic layout, open `.vs-data\projects\weekend\conversation.html`. The CLI matches all query words against saved English descriptions and tags. If a search is too narrow, try a single word such as `jacket`. Ask the agent to compare moments and build a [film script](examples/film.example.json) using your catalogue. For example, ask it to prepare a 45-second preview and wait for your review before rendering. Keep the same project ID when resuming.

## Working with Codex or Claude Code

Visual analysis runs through Codex with GPT-6 Luna or through Claude Code with Claude Haiku 5.5. The general pass uses a small set of frames for an initial camera and activity estimate, then keeps one conversation per recording. It checks difficult events at higher reasoning effort. See [the model and sampling details](EDITING-TOOLS.md#recording-conversations).

**Codex or Claude Code can direct the edit.** Claude Code has been used on Windows to search an existing catalogue, choose shots, set camera moves, render landscape and portrait 4K films and revise them from an editor's comments. It worked from [AGENTS.md](AGENTS.md) and the same `sisucutai --json` commands, without changes to the application. It reused the saved observations, so directing needed no new image analysis.

Start Claude Code in the private workspace and add the checkout with `--add-dir ..\sisucutai`. Ask it to read `AGENTS.md` and the role files under `.agents/skills`, which it may not discover by itself.

The signed-in services decide who looks at new footage:

| Signed in | Work directed from Claude Code | Work directed from elsewhere |
|---|---|---|
| Claude Code only | Haiku | Haiku |
| Codex only | Luna | Luna |
| Both | The agent asks you once per project and saves the answer | Luna, unless you choose Haiku |

See [how to choose or change the service](USAGE.md#choose-the-image-service). Finished analysis stays in use after a change. The two models describe the same frames differently, so expect small differences in labels and scores. In a first comparison on a few 360° ski recordings, Haiku located the rider more reliably but labelled a climb on skis as a descent, which Luna recognised. Try one of your own recordings before a large library.

## Privacy and storage

Cloud image analysis is off by default. When enabled, the application sends reduced images and analysis context to the service you allowed. Images may still reveal people, text and locations. Keep original media, proxies, audio, local settings, reports and catalogue backups private. An agent you run separately has its own access to the files and commands you give it.

Back up the private workspace and camera originals. Running setup without a settings file still creates the classic configuration with `.vs-data` inside the checkout. Codex and Claude Code store their conversation history separately, including the reduced images. See [catalogue backup and recovery](USAGE.md#reuse-an-analysis).

## Guides

| Goal | Read |
|---|---|
| Give an agent a task | [Project instructions and roles](AGENTS.md) |
| Try a small pilot with up to three recordings and 600 seconds | [Pilot guide](USAGE.md) |
| Search, sample and track a subject | [Analysis and editing tools](EDITING-TOOLS.md) |
| Use the separate dense analysis workflow | [Library guide](LIBRARY.md) |
| Import GoPro MAX originals or confirm 360° MP4 projection metadata | [360° MP4 guide](GOPRO-MAX.md) |
| Choose shots, angles and timing | [Editing and framing](EDITING.md) |
| Prepare a script and render 4K versions | [Film workflow](TRIP-EDITS.md) |
| Finish a cut in DaVinci Resolve | [Export an OTIO timeline, individual MP4 clips and optional title and credit overlays](TRIP-EDITS.md#davinci-resolve-export) |

If the agent cannot access the package cache or a signed-in GitHub session, [run setup from your own PowerShell window](docs/DEPENDENCIES.md#when-an-agent-cannot-run-setup). The agent can check the result afterwards.

## Development

See [development ideas](docs/IDEAS.md) for experiments to revisit when a future edit calls for them.

From a configured checkout with FFmpeg and FFprobe on `PATH`, run the offline checks before changing code.

```powershell
& .\.venv\Scripts\python.exe .\checks\acceptance.py
& .\.venv\Scripts\python.exe -m pytest -q
& .\.venv\Scripts\python.exe .\checks\acceptance.py --cli .\.venv\Scripts\sisucutai.exe
```

The CLI test uses generated clips and a mock model. Hardware decoding, native X4 projections and hosted models require separate checks.

### Experimental Sisu360 inventory checks

Use an isolated development environment and a temporary catalogue. Install a trusted local
Sisu360 0.1 wheel for the matching Python ABI. On Windows, point `FFMPEG_ROOT` at the matching
shared FFmpeg distribution containing `bin`. FFmpeg and FFprobe commands remain necessary for
stream inspection and clock alignment. The default installation and lockfile do not require Sisu360.

Set `native_inspector = "sisu360"` at the top level of the local TOML configuration, before
any table headers. Run `sisucutai --json doctor` and check `native_inspection`. Availability
means the package loaded. Inspection starts no projection or GPU work and does not qualify
stabilization. The existing camera availability fields still describe legacy rendering.

X4 import needs a matching LRV, verified clock alignment and the usual lens
question. A wheel at pixel revision 14 or newer can also import the
standard-mode X4 pair with 3840 × 3840 original lens tracks and a 1664 × 832
LRV at exact 24 fps. This import checks the original and proxy metadata.
For GoPro MAX 5.6K originals, install a wheel with `inspect(..., motion=True)`
and exact motion coverage. The inspector compares the sensor period to both video
clocks and excludes a verified one-frame tail without orientation. It does not
use a legacy cache entry or infer coverage from a rounded duration. Orientation
quality and MAX proxy rendering remain unqualified. A failed Sisu360 inspection never retries via
the legacy renderer. Final exports use the legacy renderer.
Remove the setting or set it to `"legacy"` to restore the normal import path.

### Experimental X4 pilot sampling

The integration branch can use the installed CUDA-enabled Sisu360 wheel (pixel
revision 14 or newer) for the pilot's four-view analysis sheets. Verify that
the selected assets were recorded with bare Insta360 X4 lenses and have an
aligned LRV. The supported pilot combinations use standard mode at 24 or
30000/1001 fps. Add the confirmed IDs from the pilot catalogue to the top level
of the private TOML configuration.

```toml
sisu360_bare_x4_analysis = ["CONFIRMED_ASSET_ID"]
```

Run `sisucutai analyze --pilot --project PROJECT_ID`. Sisu360 reads each
requested source picture once and renders the four views in process. Existing
legacy observations and the new capture observations use separate cache keys.
Remove the asset IDs to restore the pilot's original analysis path and cache.

### Experimental X4 film review sheets

Add a confirmed bare X4 asset ID to `sisu360_bare_x4_preview` in the
private configuration to generate review sheets directly from the proxy
in `film --stage preview`. The branch uses the installed CUDA wheel
for one-speed stereographic shots in the World frame. Shots with explicit
speed, zoom, other reference frames or other lenses continue through the
existing preview path. The preview report lists the shots rendered in
process. Remove the asset IDs to restore the original review path.

For repeated review sheets, optionally set `sisu360_preview_cache = true`
at the top level. This is off by default. It affects only shots already
selected for the in-process X4 preview. SisuCutAI still verifies the
camera pair, rebuilds labels and runs the normal film checks. The report
lists reused shots under `sisu360_preview_cache_hits`.

The private `cache/film/sisu360` directory under the data root contains
uncompressed image data. Keep it local and out of Git. Five landscape
views use about 7.8 MB per shot. New camera keys, selected positions,
source or proxy digests, calibration, color information or renderer pixel
revision produce a different entry. A damaged entry is rendered again.
Writes are skipped if less than 1 GiB would remain free. There is no
automatic eviction. Disable the option to stop reads and writes. You
can remove this cache between jobs to reclaim space.

### Experimental X4 original clips

On the integration branch, opt in only for verified recordings made
without lens covers. Use the same private asset IDs as for analysis.
Preview, inspection and original export have independent settings.
Leave the export list empty to keep the normal renderer for every cut.

```toml
sisu360_bare_x4_export = ["CONFIRMED_ASSET_ID"]
sisu360_export_backend = "cuda"
sisu360_export_cq = 16
```

Install the Sisu360 0.1 wheel with pixel revision 16 or newer and its
FFmpeg 9.1 runtime. This experiment also uses PyAV 19.1 built with
FFmpeg 9.1. Install it in the same environment if absent, for example
with `uv pip install --no-deps "av==19.1.0"`. On Linux use the locked
OpenCV headless wheel or a build with video decoding for film QA.

Eligible cuts use the original X4 at 24 or 30000/1001 fps, standard
color, World stabilization and stereographic camera keys at recording
speed. The camera mapping must be verified. Explicit speed curves, frame
sampling, zoom effects, other lenses or projections and unselected
assets keep their normal path. Selected clips require the chosen backend.
A missing dependency, mismatched source or failed draw stops that clip.

Choose `"cuda"` for NVDEC, CUDA projection and H.264 NVENC P6 or
`"cpu"` for software decoding, CPU projection and libx264. Both pass
a reusable 16-bit BGR image in host memory to PyAV. With the optional
DLPack-enabled [Sisu360 CUDA wheel](https://github.com/rippe77/Sisu360#optional-cuda-nv12-for-encoders),
`"cuda_nv12"` passes NV12 surfaces directly to the same NVENC P6
writer. Both NVENC inputs default to HQ VBR CQ 16. Set
`sisu360_export_cq = 18` to reproduce the pinned reframe360 clip
quality setting. The CPU route retains libx264 CRF 18. Final
assembly, audio, titles, grading and 30 fps output use the project's
normal tools and codec settings.

The private film cache uses separate keys for the render settings,
source, calibration, color, camera curves, backend and package versions.
A clip is published only after checking packet timing and format.
A changed or damaged file is regenerated. Empty the export list and
use a new revision to return to the previous renderer. A completed
revision keeps its existing film.

## Licence

SisuCutAI is released under the [MIT License](LICENSE). See [third-party components and licences](THIRD_PARTY.md) for separate terms. The linked film has its own rights.
