# SisuCutAI | Trip edits

Read [Editing and framing](EDITING.md) and any existing project report first. Use this workflow for an explicitly requested film. The pilot has separate commands. Run one media job at a time. Keep all generated files outside source folders.

## Resume a revision

Find the delivered edit IDs and revision numbers in the project report. Under `<data_root>/projects/<project>/edits/<edit>/vNNN/`, read `plan.json`, `preview.json`, `render.json` if present, `qa.json` and the available sheets. The plan includes the script. Check its manifest before using source numbers. A new cut or changed camera path needs a fresh script and revision. Reuse an existing revision only for matching work, such as resuming an interrupted render.

The PowerShell examples use `$projectId` for the chosen project, `$sourceDir` for a designated input folder, `$editId` for one cut, `$rev` for its positive integer revision and `$scriptFile` for its JSON script. Use the values recorded for the project.

Start with a private copy of the [fictional film script](examples/film.example.json). It assumes a flat recording followed by an X4 recording, with a score at least 16 seconds long. Run `recap --project ID` without a query and copy `data.manifest` into the script. Check `data.videos` for recording numbers and match the trims and camera methods to your own sources. Supply your own score and credits. Keep project scripts inside the local data directory.

## Use recordings from multiple projects

Use the [query guide](docs/DATABASE.md) to identify the project and asset ID of each selected original. Read the source projects' feedback, camera settings and lens decisions. Keep the existing film script fields, replacing the top-level `manifest` with an ordered `sources` list. For example, the following excerpt references two flat videos.

```json
{
  "sources": [
    {"project": "weekend", "asset_id": "flat-0123456789abcdef0123"},
    {"project": "spring", "asset_id": "flat-456789abcdef01234567"}
  ],
  "cuts": [
    [2, 4.5, 3.0, "flat", [], "Approach"],
    [1, 8.0, 2.5, "flat", [], "Reaction"]
  ]
}
```

Cut numbers are one-based positions in this list. List each original once. Reuse its number for separate trims. Supply only the references you need. The usual `film --project ID` sets the destination for revisions, feedback and published edits. It can name an existing project or start a regular library without a local folder. Later you can add folders with `index --source`.

The plan records the source projects, hashes, ranges and proxy mapping identity. A changed selected source requires a new revision. Unrelated new recordings leave the plan valid. The selected originals and their required proxies must be online. Source exclusions still apply. Use the destination project's `feedback --at` or `--shot` to revise a mixed edit. The original single-manifest format keeps its existing numbering.

## Scout

For general sampling, continue [one Luna conversation per recording](EDITING-TOOLS.md#recording-conversations) across the overview, detail requests and later targeted checks. Use `conversation.html` for the latest evidence. Keep earlier reports as historical references.

For an existing project, check its analysis type, active feedback and saved work first. The general adaptive pass covers arbitrary activities and camera placements. Older ski projects retain their original sampling strategy. See [the editing tools](EDITING-TOOLS.md) for precise windows, speech search, tracking and corrections. A search or a framing change alone does not require new analysis.

```powershell
$cut = '.\.venv\Scripts\sisucutai.exe'
& $cut --json projects
& $cut --json catalog --project $projectId
& $cut --json status --project $projectId
& $cut --json feedback --project $projectId
# For a project with an existing adaptive pass
& $cut --json recap --project $projectId
& $cut --json recap --project $projectId --query skinning --limit 8
```

Index a new source folder or check for changes within the requested scope. Check `mp4_projection_question` and [confirm untagged 360° MP4s](GOPRO-MAX.md#confirm-an-untagged-panorama) before analysis. Review unmatched pairs and mapping failures. X4 partners must have a matching directory, timestamp in the filename and sequence, a compatible layout and verified clock anchors. A creation tag discrepancy of up to one second is accepted only with audio and duration agreement within 40 ms. The same three-anchor verification still applies.

```powershell
# Only for requested discovery and adaptive analysis or resumption
& $cut --json index --project $projectId --source $sourceDir
& $cut --json analyze --library --recap --project $projectId
```

Both adaptive strategies measure motion, local contrast loss and audio levels at 5 Hz. General sampling adds detail around uncertain or important events and uses saved speech and sound cues. Legacy sampling uses blocks of up to 108 seconds. For spherical sources, the overhead view is projected into four horizon views locally. Check the [camera reference frame](GOPRO-MAX.md#camera-and-cache-boundaries) before planning a pan. Luna receives up to twelve reduced samples from one recording per request. Source paths, metadata and audio stay local. Repeating the adaptive command resumes missing work. The separate [dense library pass](LIBRARY.md) has its own cache and independent status. Check the `recap` field for adaptive progress.

The local HTML and JSON reports are in the project directory under the configured data root. A missing event can fall between samples. A helmet can resemble a short selfie pole. Check the physical evidence and movement in the preview. High spray can indicate a fall, and depth ratings do not measure snow depth. Preserve the before and after frames of the strongest hits.

## Direct, assemble and review

The JSON script binds a numbered source list to its manifest digest. Each cut gives the one-based source number in recap order, source start in seconds, duration in seconds or [bars and beats](EDITING-TOOLS.md#cutting-to-music), camera method, camera guide and editorial reason. The renderer refuses repeated ranges within a cut and limits the total duration to three minutes. A shorter brief takes priority.

| Film method | Camera decision and guide |
|---|---|
| `route` | Track the travel direction. The default snow POV starts at a horizontal field of view of 171° and pitch −34° in landscape, 98° and −31° in portrait. Check both the next turn and exposed ski tips. Adjust these values for other activities. |
| `selfie` | Track the near skier against snow. Check full-body coverage and equipment. For other backgrounds, trailing poles or a different subject, inspect the evidence and use manual keys as needed. |
| `keys` | Use 2–64 rows of `[shot-relative seconds, yaw, pitch, horizontal FOV]`. Times increase from zero to the shot duration. Angles are in degrees. Use for deliberate holds, unusual rigs, people, details and corrections through occlusion. |
| `flat` | Use FFmpeg with upright fit and deliberate padding. |
| `track` | Follow the focal subject on spherical or ordinary footage. Supply a [target or manual box](EDITING-TOOLS.md#following-a-subject). Inspect the preview for gaps, identity changes and clipping. |

X4 and [native GoPro MAX](GOPRO-MAX.md#native-gopro-max-56k) shots default to `world`. Leave this unchanged for routine edits. A stitched MP4 uses the orientation of its exported panorama.

For `route` and `selfie`, supply an empty guide or `[yaw, pitch, horizontal FOV]` with an optional fourth value for maximum yaw deviation from the guide. Tracking still needs usable measurements. Inspect each preview before accepting the camera path. Both formats can share measurements for the same source interval, reference frame and tracking method.

Music cues contain timeline start, track start, duration, fade in and fade out in seconds. Use a music file inside the data root. Automation rows give time and gain in dB. Original camera audio is retained, high-pass filtered, levelled and faded at the cuts. Set `credit` and optional `credit_detail` for the screen and `license` for the file metadata. See [local speech and sound](EDITING-TOOLS.md#local-speech-and-sound) for subtitles and music automation during speech. The title uses local Windows fonts. Each version has independent timing, overlays and camera choices.

These optional settings replace most custom assembly code.

See [shot finishing](docs/FINISHING.md) for a script fragment, parameter ranges, preview sheets and sound checks. Keep every accepted setting in the versioned film script. Apply changes to a new revision.

| Script field | Effect |
|---|---|
| `title_art`, `credit_art` | A transparent PNG in the output size, or a folder with frames `0000.png`, `0001.png` and so on at 30 fps, inside the data root. A folder plays once from the start time and carries its own fades. See [local HyperFrames graphics](docs/GRAPHICS.md) for HTML animation. |
| `credit_time` | Start and end of the closing credit in seconds. |
| `end_fade` | Length of the closing fade in seconds. The default is 0.55. |
| `grade` | Contrast and saturation. The default is `[1.025, 1.075]`. |
| `shot_speed`, `frame_sampling` | Set a constant speed or a ramp and choose how to fill missing frames. Durations and camera guide times use the output clock. |
| `flat_zooms` | Animate a zoom and its centre on an ordinary `flat` shot. Vary horizontal FOV in `keys` for spherical footage. |
| `sync_events`, `cut_offsets_ms` | Align a source event with a musical accent or deliberately advance or delay one cut. See [timing examples](docs/FINISHING.md#time-the-action). |
| `framing_style`, `compare_fov` | Choose `natural` for more selective spherical framing or keep the `classic` default. Compare fixed angles by shot ID in preview. |
| `shot_projections`, `compare_projections` | Choose a projection per spherical shot and compare selected lens and width combinations in the preview. |
| `shot_reference_frames`, `compare_reference_frames` | [Change how a native 360° shot follows the camera](docs/FINISHING.md#camera-motion-on-native-360-shots). Compare modes only on selected `keys` shots. |
| `colour_review`, `shot_grades` | Inspect the chosen crops and neighbouring shots. Apply explicit per-shot SDR corrections before the overall grade. |
| `colour_intent`, `colour_reference`, `lut` | Describe the desired palette, compare against one shot anywhere in the film and optionally apply a local 3D .cube look before artwork. |
| `audio_review`, `shot_audio` | Measure low-frequency energy and select local wind, speech, noise or natural sound treatment by shot ID. |
| `audio_cuts_ms`, `target_lufs` | Move a sound cut relative to its picture cut. Set an optional loudness target subject to peak headroom. |
| `max_bytes` | File size limit. Portrait films default to 2,000,000,000 bytes. |

Read `checks` in the preview result before rendering. It gives the length, screen time per camera placement, the longest run with one placement and any overlap with [published films](EDITING-TOOLS.md#published-films). Its warnings cover pans faster than 90° per second, tracking gaps of at least 0.8 seconds and music that runs past the end. Inspect these shots first. Use manual keys through a long tracking gap.

The mix is test-encoded and lowered if its decoded peak would exceed −1 dBFS. `sound.json` records the change. QA rejects audio that reaches full scale.

Run the stages for each requested format. Check exit status and JSON `ok` after each stage. A preview request stops after review of the preview.

```powershell
& $cut --json film --project $projectId --edit $editId --revision $rev --script $scriptFile --stage preview
# Inspect the preview sheets before rendering the selected revision.
& $cut --json film --project $projectId --edit $editId --revision $rev --script $scriptFile --stage render
& $cut --json film --project $projectId --edit $editId --revision $rev --script $scriptFile --stage qa
```

New film plans use 3840 × 2160 for 16:9 or 2160 × 3840 for 9:16. Legacy plans without a size retain their original 1080p dimensions. Render from originals at 30 fps with H.264 and 48 kHz stereo AAC. Keep previews and tracking proxies small. Check decoded sheets, timing, audio peaks and skipped or repeated frames. For paired cuts compare the actual source ranges and timeline, then inspect each framing. Save versioned copies and [update the project report](EDITING.md#leave-a-handoff). The human editor retains final approval.

## DaVinci Resolve export

Export a reviewed film revision when the editor asks to continue cutting in Resolve. The command uses the saved plan and works before or after the final movie has been rendered. Regular film renders leave out this export.

### Export a timeline

From the checkout, use the project, edit and revision from the [reviewed cut](#resume-a-revision). This example includes two seconds of extra footage per side and a separate graphics track.

```powershell
$cut = '.\.venv\Scripts\sisucutai.exe'
& $cut --json export-timeline --project $projectId --edit $editId --revision $rev --handles 2 --overlay
```

- **`--handles`** sets how many extra seconds you can reveal by extending either end of a shot in Resolve. The default is `2`. Fractions are allowed. Use `0` to keep only the footage required by the picture and sound cuts. The timeline length stays the same.
- **`--overlay`** includes the title and credits. Omit it to create your own graphics in Resolve.

Handles hold the nearest camera view and continue the speed at the cut. They stop at recording boundaries and rejected ranges. A split audio cut can require more footage than the requested handles. Check `data.adjusted_handle_frames` in the JSON output for the actual frame counts on any affected shots.

Each export creates a new folder under `projects/<project>/exports/`. Keep the `.otio` file and its media together. The timeline references files by absolute URL, so moving the folder may require relinking. Keep this folder private. Earlier exports, film revisions and camera originals stay untouched.

### Import into Resolve

1. Create a new Resolve project so you can set the frame rate before adding media.
2. Choose **File → Import → Timeline** and open the `.otio` file at `data.timeline` in the command output.
3. Enable **Automatically import source clips into media pool** and **Automatically set project settings**.
4. Check **Timeline resolution** against `data.size`. For a new 4K cut, use **3840 × 2160** for landscape or **2160 × 3840** for portrait. Set **Timeline frame rate** to **30 fps** and leave drop-frame timecode and interlace processing off.
5. Confirm the import. Check the first cut and the final frame, then play through a section with both music and camera audio. If clips are offline, relink them to the export folder.

### What you can edit

| Track | Media | In Resolve |
|---|---|---|
| V1 · Picture | One H.264 MP4 per shot | Trim, reorder and grade shots. Framing, stabilisation, projection, zoom and speed changes are rendered into the MP4s. |
| V2 · Graphics | Optional `title.mov` and `credit.mov` with transparency | Move, trim, replace or hide each graphic independently. Overlapping credits use V3. |
| A1 · Camera | Stereo AAC from each MP4 | Adjust location sound and split edits. Audio cuts can lead or follow picture cuts, rounded to the nearest frame. |
| A2 · Music | A 48 kHz stereo WAV when the script includes music | Adjust the music separately. The WAV includes cue timing, fades and volume changes. |

The export leaves shot colour corrections, the creative LUT and the final picture fade for finishing in Resolve. Check the final mix and loudness there too.

[Object selections](docs/GRAPHICS.md#select-objects-and-regions) normally share one graphic. [Compare the two track layouts](docs/SUBJECT-MASKING.md#resolve-track-layout). If the editor requests independent tracks, generate the artwork with `graphics --split-layers` and export with `--overlay`. Resolve receives one named track per saved layer in bottom-to-top order, aligned to the card start, without a duplicate composite. The picture track remains intact. A cutout includes the original visible pixels. Hiding it reveals the underlying shot. Changing only V1's grade can expose the cutout boundary.

With `--overlay`, FFmpeg's `prores_ks` encoder writes ProRes 4444 clips with straight alpha. Static cards use the film's fades. Animated PNG sequences play once with their own transparency and timing. For a wording change, replace the rendered graphic or update the script or artwork and export a new revision. Use the **Normal** composite mode. If edges look wrong, check **Clip Attributes → Alpha Mode → Straight**.

[See a 34-shot timeline imported into Resolve 21](README.md#finish-a-cut-in-davinci-resolve).

## Portrait delivery

The suggested delivery target for a finished 9:16 file is **2160 × 3840 and strictly under 2,000,000,000 bytes**, including audio and MP4 overhead. Landscape delivery has no corresponding size cap.

The `render` stage caps the bitrate for portrait films, so its file normally fits. It stops before publishing the file if the limit is exceeded. Use the following steps for files made in another way.

1. If the full-quality file already fits, use it. Otherwise target about 1.90 GB to leave headroom. Estimate the average video budget in bit/s as `floor(8 * 1900000000 / duration_seconds) - audio_bits_per_second`.
2. Use variable bitrate and NVDEC/NVENC where available. Reuse the verified 4K shots, framing, overlays and audio mix. Preserve the full duration and earlier masters. Save the smaller version under a separate name.
3. Check `(Get-Item -LiteralPath $portraitFile).Length` on the completed MP4. If the result is 2,000,000,000 bytes or more, lower the video bitrate and repeat. Verify playback, dimensions, frame count and audio sync. Record the measured size and link the compliant file as the primary portrait delivery.

## Optional NVIDIA rendering

Prefer [the `local-render-speed` build of `rippe77/reframe360`](USAGE.md#set-up-reframe360-on-windows). Set one executable in the existing `[tools]` section of `settings.local.toml`. SisuCutAI uses the reframe360 0.6 recording, shot and clip commands for stills, previews and exports on both native cameras.

```toml
[tools]
reframe360 = '..\reframe360\dist\reframe360.exe'
```

Paths are relative to the settings file. Keep the matching FFmpeg and FFprobe beside the executable. When upgrading, put your chosen build in `tools.reframe360` and remove the obsolete `[render]` section and `tools.reframe360_max`. SisuCutAI ignores those old overrides. For native `.360` footage, choose a [build with GoPro MAX support](GOPRO-MAX.md#one-windows-build-for-x4-and-max).

Run `sisucutai --json doctor` to check the selected tools and codecs.

- `x4_available` and `gopro_max_available` report which native inputs the installed tools support.
- `reframe360_reference_frames` lists the camera modes advertised by the selected renderer. Choose the [default or an occasional alternative](EDITING.md#choose-a-camera-mode-for-360-video) for each shot.
- `reframe360_nvenc` reports hardware encoding for MP4 previews and exports. `reframe360_preview_nvdec` and `reframe360_nvdec` report hardware decoding for video previews and original exports respectively. The checks use each command's advertised options and a one-frame FFmpeg test on this machine. Builds with export-only NVDEC still use software decoding for previews. Still sheets keep the renderer's default decoder. X4 lens profiles, camera curves, stabilisation and projection choices apply with either encoder.
- `encoder` and `decoder` report the separate FFmpeg choices for ordinary clips and final assembly. The FFmpeg executable under `[tools]` can differ from the one used by reframe360.

Each native export must pass frame count and size verification. Check the per-shot results in the revision's `render.json` and inspect the encoded film with `--stage qa`.

Render cache keys distinguish the accelerated pipeline from previous software renders. Repeating an interrupted render reuses completed matching shots. Existing finished revisions stay immutable. Select a new revision to re-render a finished edit with another backend.
