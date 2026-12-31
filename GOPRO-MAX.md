# GoPro MAX originals and 360° MP4 panoramas

## Native GoPro MAX 5.6K

The experimental native adapter reads a camera-original `.360` file with two 4096 × 1344 HEVC strips and GPMF metadata. The original works on its own.

Prefer [the Windows build from `rippe77/reframe360` on `local-render-speed`](USAGE.md#set-up-reframe360-on-windows). Other builds need native MAX support from [reframe360 PR #15](https://github.com/joshp123/reframe360/pull/15). Check the [renderer requirements](https://github.com/rippe77/reframe360/blob/local-render-speed/docs/GOPRO-MAX.md) for supported clocks, colour and sensor data. A version number alone cannot confirm MAX support.

### One Windows build for X4 and MAX

Set [`tools.reframe360`](TRIP-EDITS.md#optional-nvidia-rendering) to one compatible build for all X4 and MAX stills, previews and exports. A build without native MAX support leaves `.360` files in `unresolved` with a diagnostic. X4 pairs, ordinary video and stitched MP4 panoramas remain usable.

Run `sisucutai --json doctor` and check `gopro_max_available` and `x4_available`. Then use the import commands below. Look for one `gopro_max` asset per original. Import checks a real frame, the recording identity and the exact frame rate on both strips. Missing tools and incompatible recordings appear in `unresolved`. Camera identity stays linked to the original when you update the renderer.

The usable range ends at the last frame with both video strips and verified orientation data. Some renderers explicitly report `max_unoriented_tail_frames = 1` for older recordings missing the last pose. SisuCutAI excludes that frame only with this diagnostic. Other timing mismatches fail import. Check the original and the renderer's GPMF support if a recording is rejected.

### GPS on the original video clock

If the original contains valid GPS fixes, import stores a [local GPS track](docs/DATABASE.md#gps-tracks) for its usable frames. A GPX export is unnecessary. The sensor timestamps place the points relative to the first picture, even when the camera clock and GPS UTC disagree. A missing GPS lock leaves the recording available for editing and motion analysis.

### Optional MAX preview file

Keep the camera's `.LRV` or `.lrv` file beside the original, for example `GS010001.LRV` and `GS010001.360`. Run the usual `index` for a library or `scan` for a pilot after adding or replacing a companion. The pair counts as one recording. The original determines its asset ID. The companion fingerprint stays in the private catalogue.

With an LRV-capable renderer, SisuCutAI can use a verified companion for analysis views, tracking projections, preview sheets and draft clips. The renderer applies the MAX proxy's own geometry and checks pairing and timing before use. A missing, ambiguous, changed or incompatible companion falls back to the original. The importer always verifies an original frame. Timing, telemetry, raw motion and contrast measurements, audio, detailed sphere inspection and final film export use the `.360`.

Check `max_source_quality` in the film preview result or `preview.json` for each MAX shot. A value of `proxy` indicates LRV pixels and `original` indicates full-resolution input. Older cached previews can report `unknown`. Preview caches distinguish different companions while completed observations, shot scripts and original export keys remain tied to the recording. Compare fine detail and seams against the original before delivery.

Use the [film stages](TRIP-EDITS.md#direct-assemble-and-review) with manual keys or tracked angles. In the default `world` view, MAX yaw is relative to the levelled initial direction of the whole recording. Keep that view unless a shot calls for a [different reference frame](docs/FINISHING.md#camera-motion-on-native-360-shots). Choose the [projection and field of view](docs/FINISHING.md#choose-the-projection-at-the-first-framing-preview) for each shot. The default is stereographic. Leave the lens profile on auto. Preview and export share the same shot curves and paired frame clock. SisuCutAI mixes the original stereo audio separately. SisuCutAI [checks for NVDEC and NVENC](TRIP-EDITS.md#optional-nvidia-rendering) on video previews and exports. A build with NVDEC only on export can still use NVENC on previews.

For an existing test project, keep the previous revisions. Older camera-relative yaw keys include corrections for body movement. Review the subject again in the new world view and author a new script and revision. The catalogue retains the asset ID and raw scalar measurements. Projected evidence and renders have separate cache keys.

Run `python -m pytest -q tests/test_max_import.py tests/test_max_motion.py tests/test_max_camera.py tests/test_max_scout.py tests/test_max_providers.py` for offline adapter checks. For real footage inspect the rendered join, the fastest pan, both sides of each cut, any gravity warnings and the final sound. The film folder includes per-shot verification in `render.json`. A 4K output frame does not increase the detail captured in a narrow field of view.

### Check MAX motion on a ski run

Use an original 5.6K `.360` file with a known jump or impact. Note the event time in the original and where the camera was mounted. A steady section is useful for checking false alarms. Follow [the local import steps](#check-the-import-locally) with the MAX-capable build, then run these commands with the same project ID.

```powershell
& $cut --json moments --project $project --kind jump --kind impact --limit 50
& $cut --json moments --project $project --kind g_force --kind surge --kind action --kind still
```

For an existing library, run `& $cut --json moments --project $project --update` first. Add `--asset $assetId` to restrict the update to one recording. This fills in missing detector results locally and preserves earlier visual analysis.

- For a fresh import of one MAX original, expect `data.moments.computed.motion` to be 1 and `data.moments.failed` to be empty. A repeat import reuses the saved run. An empty event list can be valid.
- Check `data.items[].source.input` for `GoPro MAX motion sensor`. Compare `start_ms` and `end_ms` with the original video. For jumps, also compare `air_s` and `landing_g`. An impact means strong shaking. A moving pole or a hard landing can produce one without a fall.
- For feedback, report the mount, frame rate, expected event times, reported times, missed events and false alarms. Omit private paths, serial numbers, GPS data and footage.

The [reader](src/sisucutai/gpmf.py) extracts the original's [GPMF](https://github.com/gopro/gpmf-parser) data track with FFmpeg. It applies the scale and axis calibration to `ACCL` and `GYRO`, aligns each stream to the first `CORI` timestamp with reframe360's 10 ms picture delay and uses only the verified video range. The [same detectors as X4](EDITING-TOOLS.md#moments-found-on-import) then estimate events. An LRV or a stitched MP4 alone cannot supply this MAX analysis. Missing or invalid sensor data appears in the motion failure list for an indexed recording.

### Compare estimates with MAX GPS

Re-index an older library to import the embedded GPS track. For an inertial baseline, start with a recording that has never had a visual pass in this catalogue. A later `moments --update` reuses saved flow across projects. Save the first trace locally before running the second command.

```powershell
& $cut --json speed --project $project --asset $assetId > imu.json
& $cut --json speed --project $project --asset $assetId --visual --height-m 1.8 > visual.json
```

Replace 1.8 with the estimated camera height in metres. Check both JSON replies for `ok`. Match samples by `t_ms` and compare the first trace's `imu_kmh`, the second trace's `visual_kmh` and its `gps_free_kmh` with `gps_kmh` on the same bins. The second trace's inertial speed already includes visual stop checks. Leave missing measurements out and report how many bins remain. Using `speed_kmh` as a prediction would compare GPS with itself. See [speed and stops](EDITING-TOOLS.md#speed-and-stops).

### Test ground scale on other recordings

Choose at least two separate runs with the same camera type, confirmed mount and similar height. Prefer different descents. Check any provisional mount hint before setting the mount. For a helmet, replace the example height with an independent estimate.

```powershell
& $cut --json moments --project $project --asset $firstId --update --mount helmet
& $cut --json moments --project $project --asset $secondId --update --mount helmet
& $cut --json speed --project $project --asset $firstId --asset $secondId --visual --height-m 1.8 --calibrate
```

Add more `--asset` options for additional recordings. To reuse existing ground measurements, omit `--visual`. To investigate spray with an old ground pass, use `--refresh-ground` explicitly. Check `failed` and each recording's `gps_calibration`. For each held-out recording the report takes the median of other recordings' effective scales. It excludes all trims and aliases of the target content. Each training file needs at least five seconds of reliable overlap and a stable scale. A different file can still show the same descent, so choose the inputs carefully.

Compare `baseline_mae_kmh` and `calibrated_mae_kmh` on paired samples, including speed bands and travel phases. Smaller is better. Check sample counts and results on individual runs. The report never applies the fitted height to saved traces or camera settings. Slope, posture and moving poles can make a transferred scale worse.

For field feedback, include counts, mean errors, mount and approximate timestamps for correct, missed or false turns, stops, jumps, falls and spray. Check predicted sections during a loss of ground texture. Keep exact locations, source paths and original media private.

## Choose a stitched recording

Use a stitched, upright, monoscopic **2:1 MP4** that covers the entire sphere in equirectangular projection. The catalogue calls it `equirect`. A 2:1 frame size alone cannot identify a sphere. A flat export has already discarded the other directions. In [Insta360 Studio](https://onlinemanual.insta360.com/studio/en-us/operation-guide/file-management/instructions-for-vr-panoramic-video-editing-and-export), choose **2:1 (360° Panorama)** on the Project page and export an SDR MP4. Apply stitching and any desired stabilisation before export.

The MP4 reader identifies the layout from stream metadata. A compatible export from another camera can follow the same path. It requires one non-cover video stream, zero rotation and zero spherical yaw, pitch and roll. An explicit `2D` stereo descriptor is valid. Stereo layouts, HDR and wide-gamut inputs require conversion before use. Native `.360` files need a stitched export for this reader.

## Check the import locally

Run these commands in PowerShell from a [configured checkout](README.md#start-on-windows). Use a new library ID and a separate folder containing only the recordings you intend to index. Keep the data directory outside that folder.

```powershell
$cut = '.\.venv\Scripts\sisucutai.exe'
$project = 'max-check'
$source = Read-Host 'Folder containing the recording'
& $cut --json projects
& $cut --json index --project $project --source $source
& $cut --json catalog --project $project
```

Check the exit code and JSON `ok` after each command. For a folder with one supported recording, expect `data.asset_count` of 1 and an empty `data.unresolved` from `index`. Check `data.videos[0].kind` and `range_ms` in `catalog`. A pending analysis is normal. These commands do not call a vision model.

If a panorama is unresolved, check the container, aspect ratio, rotation, colour and stereo flags. Leave `kind` out of pilot range overrides so the scanner can classify the source. Never force lens data into a flat clip. FFmpeg needs the `v360` filter for stitched preview sheets.

## Confirm an untagged panorama

The importer recognises supported spherical metadata automatically. A single upright 2:1 MP4 video stream without projection or stereo tags can also be ordinary footage. Before analysis, check `data.mp4_projection_question` in the result of library `index`, pilot `scan` or `catalog`. It lists the affected asset IDs, dimensions and durations. The agent asks which recordings contain a stitched full sphere. Until answered, the catalogue shows them as `flat` and keeps the question available.

When using the CLI directly, repeat the import command with the current asset ID and one of these choices. Repeat `--projection` for several recordings in the same command.

| Choice | Effect |
|---|---|
| `equirect` | Confirm a full 360° panorama and enable spherical views and virtual camera keys. |
| `flat` | Confirm ordinary video and stop asking about this recording. |
| `auto` | Clear the saved answer and ask again if the projection is still unknown. |

For example, after checking the first listed recording in a library and confirming it is a full panorama, run the following commands.

```powershell
$catalog = & $cut --json catalog --project $project | ConvertFrom-Json
$id = $catalog.data.mp4_projection_question.asset_ids[0]
& $cut --json index --project $project --projection "$id=equirect"
& $cut --json catalog --project $project
```

For a pilot, use `scan` in place of `index`. Read the updated asset IDs from `catalog` after a change. Switching projection changes the ID prefix and which observations and renders can be reused. The project remembers decisions by file content across renames and reindexing. A replacement recording gets its own decision. No source file or shared stream metadata is modified.

Use the override only for a complete panorama. It cannot stitch raw lenses, restore a cropped view, process stereoscopic 3D or override conflicting spherical metadata.

For new visual observations, follow the [cloud consent instructions](USAGE.md#cloud-analysis) and the [adaptive workflow](TRIP-EDITS.md#scout). For an existing library, check its analysis mode before resuming. Use a fresh edit revision for new camera keys. See the [film workflow](TRIP-EDITS.md) for preview, render and QA.

## What changes in shared code

The spherical reader supplies views to the existing analysis and editing pipeline. It uses FFmpeg and OpenCV. The native X4 executable, settings schema, command names and cloud consent rules stay unchanged.

| Area and source files | Behaviour to review | Effect on existing sources |
|---|---|---|
| [Discovery](src/sisucutai/inventory.py) | Classify supported MP4s by stream metadata. When the reported video duration and frame count disagree by more than one nominal frame, check the final presentation timestamps. | Untagged MP4s retain ordinary handling. X4 still requires its verified INSV/LRV pair. |
| [Camera](src/sisucutai/camera.py) and [projection](src/sisucutai/equirect.py) | Inspect four directions, preview a chosen view and render animated camera moves with a [choice of four projections](docs/FINISHING.md#choose-the-projection-at-the-first-framing-preview). Interpolate yaw by the short route across ±180°. | X4 continues through `reframe360`. Ordinary footage keeps its upright fit or crop. |
| [Sampling](src/sisucutai/scout.py), [Luna](src/sisucutai/luna.py), [recap](src/sisucutai/recap.py), [adaptive](src/sisucutai/adaptive.py), [context](src/sisucutai/recording_context.py) and [tiered review](src/sisucutai/tiered.py) | Reuse the spherical panel layout. The four horizon views face 0°, 90°, 180° and −90°. Adaptive sheets add a downward view for context. | Flat frames stay single-view. The dense and pilot Codex cache keys for X4 and flat sources keep the original layout dictionary. |
| [Viewpoints](src/sisucutai/viewpoint.py), [motion](src/sisucutai/tracking.py) and [subject following](src/sisucutai/follow.py) | Convert a selected tile position back to a spherical direction with the matching camera optics. Use original media when no proxy is required. | X4 retains its lens curve and verified proxy. Flat tracking still moves a crop within the source bounds. |
| [Planning](src/sisucutai/plan.py), [evidence](src/sisucutai/evidence.py) and [pilot assembly](src/sisucutai/assembly.py) | Spherical shots can compete for the same story beats. Inspection uses absolute source times. Reframed previews use offsets within a shot. | A previously unresolved panorama can now change the shortlist on a new selection. Saved selections and revisions stay on disk. |
| [Film](src/sisucutai/film.py) and [finishing](src/sisucutai/finish.py) | Use the original first audio track. If a stitched export ends early, check its audio packet timestamps before padding and report substantial padding as `padded_tail_ms` in `sound.json`. | Flat shots in a final film containing a stitched panorama use the same limited-range Rec. 709 matrix as the spherical clips. This prevents a filter restart at a cut. Flat-only films keep their previous encoding path. |

### Camera and cache boundaries

MP4 yaw follows the exported panorama. A fixed yaw follows any rotation already present in the export. Check moving shots, the horizon and the longitude seam in every delivery shape. The projection stage decodes in software even when NVIDIA encoding is enabled.

Previews and renders select frames by their presentation timestamps, rounded to the catalogue's millisecond clock. A shot includes its start and excludes its end. Previewing the final millisecond shows the last frame inside the cut.

Indexing can now include recordings that were previously unresolved. A corrected duration or a newly admitted asset can change the manifest digest. Check `catalog` and the numbered `recap` list before reusing a script. Preserve the previous script and plan when preparing a new revision. Use `catalog --project ID --backup` to take a catalogue snapshot before a large reindex.

The scanner can reuse older non-spherical stream metadata. It reprobes older spherical entries. Clip keys distinguish the revised projection and colour conversion. A new clip encode does not itself require new model calls. Changes to source content, time range or analysis settings can require new observations.

## Verify a change

Run the [offline checks](README.md#development) first. Then run the focused tests from the repository root.

```powershell
& .\.venv\Scripts\python.exe -m pytest -q -rs tests/test_equirect.py tests/test_library.py
```

| Check | Expected result |
|---|---|
| Cache compatibility | Adding the MP4 reader preserves the pre-existing X4 and flat inference keys. |
| Pilot and framing | Both sphere inspection and the selected camera view are available. Roll agrees between stills and video. The first and last preview frames match the rendered cut at 23.976, 29.97 and 30 fps. |
| Mixed timeline | The synthetic flat / spherical / flat film decodes to 186 frames at 30 fps over 6.2 seconds. The colour test checks both Rec. 709 tags and decoded pixels. |
| Audio | Verified missing audio beyond the 120 ms tolerance is reported. A missing decode with later audio packets fails the render. |

**Real footage checked.** Two stitched GoPro exports exercised the end of the video and audio tracks. One export had valid frames after its declared video duration. The other had no audio packets past roughly 15 seconds despite a longer declared track. These are sample-specific findings.

**Untagged footage checked.** A separate offline test used 30-frame excerpts from the GoPro MAX and Insta360 X3 light-intensity recordings in the [University of Oslo AMBIENT dataset](https://doi.org/10.5281/zenodo.21611765). After confirmation, both untagged excerpts produced the same preview sheets and decoded 26-frame cuts as copies with spherical metadata. This check covered the processed clips in the dataset. Direct exports from other software can carry different metadata.

**Separate checks.** Synthetic tests cannot verify a physical X4 pair, NVIDIA hardware, every camera firmware or a hosted model. Check those paths independently before claiming coverage.
