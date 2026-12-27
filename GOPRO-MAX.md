# GoPro MAX | Import and shared code

## Choose a recording

| Source | Catalogue kind | What to copy | Heading |
|---|---|---|---|
| GoPro MAX camera original | `gopro_max` | One supported `.360` file. A matching `.LRV` is optional. | Follows camera yaw, with gravity leveling when available. |
| Stitched panoramic export | `equirect` | One tagged 2:1 MP4. | Follows the exported panorama. |
| Ordinary export | `flat` | A video with the desired framing already applied. | Fixed within the exported view. |
| Insta360 X4 | `x4` | Both the INSV original and its verified LRV. | Uses the existing world reference. |

### Camera original

The [MAX reader](src/sisucutai/gopro_max.py) accepts two 4096 × 1344 HEVC video tracks with GoPro handler names, matching colour information, no rotation and the same start and constant frame rate. The tracks can differ by one final frame. The shorter track sets the usable duration. The scanner compares the reported track clocks, frame counts and durations. It does not check every packet for damage.

Copy the `.360` alone or keep its same-stem `.LRV` in the same folder. Both image tracks and the first audio track come from the original. The preview does not need to be decoded. Keep the stitched export outside this source folder unless you want both versions catalogued. They have different file hashes.

### Stitched MP4

Use a stitched, upright, monoscopic **2:1 MP4** with equirectangular spherical metadata. The catalogue calls it `equirect`. A 2:1 frame size alone cannot identify a sphere. A flat export has already discarded the other directions. Export the entire panorama if you need to change the angle later.

The MP4 reader identifies the layout from stream metadata. A compatible export from another camera can follow the same path. It requires one non-cover video stream, zero rotation and zero spherical yaw, pitch and roll. An explicit `2D` stereo descriptor is valid. Stereo layouts, HDR and wide-gamut inputs require conversion before use.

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

If a panorama appears as `flat`, inspect its spherical metadata. If it is unresolved, check the container, aspect ratio, rotation, colour and stereo flags. Leave `kind` out of pilot range overrides so the scanner can classify the source. Never force lens data into a flat clip. FFmpeg needs the `v360` filter for stitched preview sheets and an HEVC decoder for camera originals.

For an unsupported `.360` layout, use the [stitched MP4 option](#stitched-mp4). If you see an orphan LRV, check the folder and matching filename before removing anything. The optional GoPro preview and required X4 proxy follow different pairing rules.

For new visual observations, follow the [cloud consent instructions](USAGE.md#cloud-analysis) and the [adaptive workflow](TRIP-EDITS.md#scout). For an existing library, check its analysis mode before resuming. Use a fresh edit revision for new camera keys. See the [film workflow](TRIP-EDITS.md) for preview, render and QA.

## What changes in shared code

The spherical reader supplies views to the existing analysis and editing pipeline. It uses FFmpeg and OpenCV. The native X4 executable, settings schema, command names and cloud consent rules stay unchanged.

| Area and source files | Behaviour to review | Effect on existing sources |
|---|---|---|
| [Discovery](src/sisucutai/inventory.py) | Validate native MAX tracks together and classify supported MP4s by stream metadata. When the reported MP4 duration and frame count disagree by more than one nominal frame, check the final presentation timestamps. | Untagged MP4s retain ordinary handling. X4 still requires its verified INSV/LRV pair. |
| [Camera](src/sisucutai/camera.py) and [projection](src/sisucutai/equirect.py) | Inspect four directions, preview a chosen view and render animated stereographic camera keys. Interpolate yaw by the short route across ±180°. | X4 continues through `reframe360`. Ordinary footage keeps its upright fit or crop. |
| [Sampling](src/sisucutai/scout.py), [Luna](src/sisucutai/luna.py), [recap](src/sisucutai/recap.py), [adaptive](src/sisucutai/adaptive.py), [context](src/sisucutai/recording_context.py) and [tiered review](src/sisucutai/tiered.py) | Reuse the spherical panel layout. The four horizon views face 0°, 90°, 180° and −90°. Adaptive sheets add a downward view for context. | Flat frames stay single-view. The dense and pilot Codex cache keys for X4 and flat sources keep the original layout dictionary. |
| [Viewpoints](src/sisucutai/viewpoint.py), [motion](src/sisucutai/tracking.py) and [subject following](src/sisucutai/follow.py) | Convert a selected tile position back to a spherical direction with the matching camera optics. Use original media when no proxy is required. | X4 retains its lens curve and verified proxy. Flat tracking still moves a crop within the source bounds. |
| [Planning](src/sisucutai/plan.py), [evidence](src/sisucutai/evidence.py) and [pilot assembly](src/sisucutai/assembly.py) | Spherical shots can compete for the same story beats. Inspection uses absolute source times. Reframed previews use offsets within a shot. | A previously unresolved panorama can now change the shortlist on a new selection. Saved selections and revisions stay on disk. |
| [Film](src/sisucutai/film.py) and [finishing](src/sisucutai/finish.py) | Use the original first audio track. If a stitched export ends early, check its audio packet timestamps before padding and report substantial padding as `padded_tail_ms` in `sound.json`. Native MAX uses the standard audio length check. | Flat shots in a final film containing a stitched panorama or native MAX clip use the same limited-range Rec. 709 matrix as the spherical clips. This prevents a filter restart at a cut. Flat-only films keep their previous encoding path. |

### Native projection and leveling

FFmpeg stacks the two HEVC tracks in presentation order and stops at the shorter track. Each row has three equi-angular cubemap faces. The reader blends the 64-pixel overlap on each outer face, rotates the requested viewing rays and samples within the corresponding face. Stills and animated clips share the mapping. No intermediate panoramic MP4 is required.

The optional GPMF metadata track stays local. The reader uses `GRAV` vectors to estimate the up direction. It can interpolate isolated zero vectors, repeat the last sample for a one-sample shortfall and ignore up to two extra samples. Unreadable metadata, larger gaps or incompatible counts fall back to camera orientation. Near a vertical lens the previous right axis is carried forward to avoid a sudden half-turn.

Inspect `clips[].horizon` in the revision's `render.json` for each MAX shot. A value of `gravity` means pitch and roll were leveled. A value of `camera` means the view follows the camera on all axes. Neither mode provides world-locked yaw or GoPro Player stabilization. Review rapid turns, near-vertical motion and lens seams.

Local motion and contrast measurements use both HEVC tracks. Long MAX scans decode in windows of up to 120 seconds. The 4K projection work runs on the CPU and can be slow when the camera or gravity changes on every frame. The final assembly decoder and an individual shot's decoder can differ. The per-shot facts identify software projection.

### Camera and cache boundaries

MP4 yaw follows the exported panorama. A fixed yaw follows any rotation already present in the export. Check moving shots, the horizon and the longitude seam in every delivery shape. The projection stage decodes in software even when NVIDIA encoding is enabled.

Indexing can now include recordings that were previously unresolved. A corrected duration or a newly admitted asset can change the manifest digest. Check `catalog` and the numbered `recap` list before reusing a script. Preserve the previous script and plan when preparing a new revision. Use `catalog --project ID --backup` to take a catalogue snapshot before a large reindex.

The scanner can reuse older non-spherical stream metadata. It reprobes older spherical entries. Clip keys distinguish the revised projection and colour conversion. A new clip encode does not itself require new model calls. Changes to source content, time range or analysis settings can require new observations.

Native MAX stream metadata has its own cache. `camera.projection_key` versions derived MAX views, tracking measurements and renders separately. Changing `MAX_PROJECTION` leaves X4, flat and stitched projection keys unchanged. Adding or removing a matching MAX preview leaves the recording identity unchanged.

## Verify a change

Run the [offline checks](README.md#development) first. Then run the focused tests from the repository root.

```powershell
& .\.venv\Scripts\python.exe -m pytest -q -rs tests/test_equirect.py tests/test_gopro_max.py tests/test_library.py
```

| Check | Expected result |
|---|---|
| Cache compatibility | Adding the MP4 reader preserves the pre-existing X4 and flat inference keys. |
| Pilot and framing | Both sphere inspection and the selected camera view are available. Roll agrees between stills and video. A 29.97 fps source yields its last usable frame. |
| Mixed timeline | The synthetic flat / spherical / flat film decodes to 186 frames at 30 fps over 6.2 seconds. The colour test checks both Rec. 709 tags and decoded pixels. |
| Audio | A verified gap beyond the 120 ms tolerance at the end of a stitched export is reported. A missing decode with later audio packets fails the render. |
| Native MAX timing | The synthetic two-track test needs FFmpeg with `libx265` to **create** its fixture. The extra seventh frame stays outside the six-frame render. Both first and last views show the expected colours. |
| Native MAX orientation | Test both vertical crossings, interrupted gravity data, the six face centres and both lens overlaps. Check the maximum rotation between consecutive frames. |

**Real footage checked.** Two stitched GoPro exports exercised the end of the video and audio tracks. One export had valid frames after its declared video duration. The other had no audio packets past roughly 15 seconds despite a longer declared track. These are sample-specific findings.

One original MAX recording at 30000/1001 fps and its matching LRV indexed as one 50.751-second asset. A separate local comparison found 1,521 matching presentation timestamps and one extra frame on the first track. Reduced views were checked for direction, horizon and seams. Short landscape, portrait and 4K projections, stereo audio and a trim ending at the last pair were exercised. An additional synthetic flat / MAX / flat render retained all 186 frames.

**Separate checks.** Synthetic tests cannot verify a physical X4 pair, NVIDIA hardware, every camera firmware or a hosted model. Check those paths independently before claiming coverage.
