# Finish a trip film

Use the normal [film workflow](../TRIP-EDITS.md#direct-assemble-and-review). All settings below are optional, local to one script revision. The preview reports proposals and the settings you chose. Save a new revision for changes. No detector changes the script.

For example, these fields can accompany three or more cuts. Here the first shot is spherical. The second shot has spare sound before picture in and after picture out.

```json
{
  "framing_style": "natural",
  "shot_projections": {"s01": "stereographic"},
  "compare_projections": {"s01": {"rectilinear": 120, "panini": 120, "stereographic": 120}},
  "compare_fov": {"s01": [130, 160, 190, 220]},
  "colour_review": true,
  "colour_reference": "s02",
  "colour_intent": "Keep texture in the snow, cool wooded shade and a touch of warmth in sunlight.",
  "shot_grades": {
    "s02": {"exposure_ev": 0.12, "shadows": 0.15, "highlights": -0.2, "temperature": 0.06}
  },
  "audio_review": true,
  "shot_audio": {
    "s01": {"profile": "wind", "strength": 0.6},
    "s02": {"profile": "speech", "strength": 0.4, "gain_db": 2},
    "s03": {"profile": "denoise", "strength": 0.35}
  },
  "audio_cuts_ms": {"s02": -300, "s03": 450},
  "target_lufs": -16
}
```

Shot IDs refer to the current cut order. Check these references after reordering. Keep audio decisions identical in paired exports. Review framing and colour on each shape.

## Time the action

Start with the rough cut at normal speed. Use the [music analysis](../EDITING-TOOLS.md#cutting-to-music) to hear where the pulse, changes in energy and section boundaries fit the action. Check its first downbeat against the track. Use [local moments](../EDITING-TOOLS.md#moments-found-on-import) and frames from the chosen take to find a landing, impact or reaction.

The following script fragment assumes a spherical first source and an ordinary second source. The chosen track has a downbeat at 0.56 s, then four beats per bar at 120 BPM. Use the actual track's values. The first proposed source trim must contain one detected jump, with room on either side to adjust the timing.

```json
{
  "music": "music/score.wav",
  "grid": {"first_downbeat": 0.56, "bpm": 120},
  "cues": [[0, 0.56, "end", 0.1, 0.3]],
  "cuts": [
    [1, 10, "2 bars", "keys", [[0, 25, -15, 145], [1, 28, -15, 120], [2, 30, -18, 155], ["end", 40, -20, 150]], "Open the view for the landing and hold through the spray."],
    [2, 5, "1 bar", "flat", [], "Move closer to the reaction."],
    [1, 20, "1 bar", "route", [], "Return to the pulse."]
  ],
  "shot_speed": {"s01": [[0, 1], [1, 1], [1.4, 0.5], [2, 0.5], [2.4, 1], ["end", 1]]},
  "frame_sampling": {"s01": "motion"},
  "sync_events": {"s01": {"moment": "jump", "point": "end", "to": "downbeat"}},
  "cut_offsets_ms": {"s02": 200},
  "flat_zooms": {"s02": [[0, 1, 0.5, 0.5], ["end", 1.35, 0.62, 0.45]]},
  "audio_review": true
}
```

### Choose where an action lands

Use one `sync_events` entry per selected shot. Give a detected `moment` kind and a `point` of `start` (default), `middle` or `end`. The chosen point must lie in the proposed source range. When there are several matches, no detection or a more accurate visual cue, specify an absolute recording time instead. For example, `{"source_ms": 12180, "to": "beat", "offset_ms": -50}` places that instant about 50 ms ahead of the nearest suitable beat.

- Use `beat` (default), `downbeat` or `section` for the musical target. Only grid points inside the shot and the actual music cues qualify. Check the choice around a crossfade.
- The planner moves the source interval under the fixed shot and rounds the target to a 30 fps frame. Speed changes are included. A cut cannot reuse a source range, cross an exclusion or extend outside a recording. Leave enough source material for the adjustment.
- Preview shows the chosen frame and its neighbours. Read `checks.rhythm` for the source instant, shift, music time, chosen frame time and rounding error. This error measures the plan. Verify the actual action against the music and camera sound. The end of a detected jump estimates the end of low acceleration. Visible contact may differ.

### Break the pulse deliberately

Give an incoming shot a signed `cut_offsets_ms` value to advance or delay just its start. The example holds s01 for an extra 200 ms and shortens s02 by the same amount. The recorded start of each take stays fixed unless event sync also selects a different trim. The next cut and total running time stay put. Each output shot needs at least 200 ms. Use `"end"` on the final camera, zoom and speed keys to follow duration changes. Adjust earlier keys if a shot gets shorter. Use seconds for a passage with free timing.

### Slow down or ramp through a movement

Use `"shot_speed": {"s01": 0.5}` for half speed or two to sixteen `[output seconds, speed]` keys for a ramp. Speeds range from 0.25 to 4. Start at zero and span the shot. A linear change between rates gives continuous motion. The duration in the cut always describes **screen time**. Two seconds at half speed consume one second of the recording. Manual camera keys, tracking seed offsets and zooms use shot-relative screen time. Source timestamps, detected moments and stored measurements use the recording clock.

The camera sound follows the same speed and pitch changes. Music keeps its tempo. Split sound cuts use the edge speed outside the picture. Check the local audio comparison for voices, impacts and wind. Keep dialogue at normal speed when the pitch change distracts. To silence one camera track, use `"shot_audio": {"s01": {"mute": true}}`. Muted dialogue also drops out of speech ducking and subtitles.

| `frame_sampling` | Suitable use |
|---|---|
| `frames` (default) | Keep original frames. At 60 fps, half speed can supply a 30 fps film. Lower rates can produce visible stepping. |
| `blend` | Blend adjacent frames for smoother motion. Look for double edges. |
| `motion` | Estimate motion between frames. Inspect poles, spray, trees and crossing subjects for distorted edges. The CPU filter can take considerable time at 4K. |

Interpolation is optional on speed changes and runs only when more frames are needed. It reads a few recorded frames past the cut so that movement continues to the last picture. Those frames are not shown. Leave about 0.2 seconds of recording after the cut. Otherwise the last recorded frame is held briefly. Spherical footage is projected at recording speed first. Preview and master apply the chosen timing after projection. Recheck `slow_motion_cadence` warnings on the decoded output, especially with variable frame rates.

### Zoom with a purpose

In a 360° `keys` shot, decrease horizontal FOV to push in or increase it to reveal space. Keep the angles within the selected projection's range. For a `flat` shot, `flat_zooms` accepts two to sixteen `[output seconds, zoom, centre x, centre y]` keys. Zoom 1 fills the delivery shape with a centred crop. Values up to 4 enlarge that crop. Coordinates run from 0 to 1 within it, starting at top left. The centre stays inside the usable bounds and eases between keys. Review portrait and landscape separately. Watch for lost resolution at high magnification. Use `track` for automatic subject following.

## Frame the subject

Check [how a 360° view follows the camera](../EDITING.md#choose-a-camera-mode-for-360-video) before planning a pan. Changing the projection changes the lens geometry and leaves stabilisation unchanged.

`framing_style` defaults to `classic` for compatibility. Try `natural` on new spherical footage. It reuses existing motion data. It affects unguided `selfie` and `route` moves and spherical `track` shots. Explicit camera guides and manual `keys` keep their angles. Earlier requests to widen a tracked shot still apply.

- **Selfie** estimates vertical extent from the snow tracker, re-centres the camera, smooths changes in elevation and holds the zoom through the cut. Allow extra width for jumps, outstretched arms and a close approach.
- **Route** starts at 154° horizontal in landscape and 91° in portrait. It adjusts tilt using the measured path. Check the ski tips and the exit of the turn together.
- **Track** compares coverage and movement with less extra width. Review the tracking gap and clipping estimates. A nearby pole, occlusion or a second rider can confuse the tracker.

Inspect `checks.horizontal_fov` and `wide_angle` warnings in the preview. At 200° in landscape or 135° in portrait the framing deserves a second look. These thresholds allow deliberate exceptions. The starting angles above assume stereographic projection. Use narrower views for a reaction, a distant subject or a landscape when the scene allows.

### Camera motion on native 360 shots

Leave both settings out for a normal cut. The default `world` keeps the horizon level. To convey the lean through one turn on a native X4 or GoPro MAX, a film script can override just that shot.

```json
{
  "shot_reference_frames": {"s03": "fpv"}
}
```

Choose `world`, `camera_heading`, `fpv` or `camera` per shot. Check `reframe360_reference_frames` in `doctor` for the installed build. An unsupported choice produces an error. Ordinary video and stitched MP4 panoramas have no native reference frame setting.

- `keys` angles are relative to the selected frame. Start a helmet test with a held view, for example `[[0, 0, -15, 130], ["end", 0, -15, 130]]`. Check where the front lens actually points.
- `route` and `selfie` measure the shot in its selected frame. A guide's yaw also uses that frame. Camera rotation can leave `route` without enough reliable motion to follow the trail. Keep the existing `world` shot in that case. If the brief specifically calls for FPV, try a held `keys` view and check it through the turn.
- `track` can use saved subject observations in `world`. In other modes supply a [manual box](../EDITING-TOOLS.md#following-a-subject) measured in the selected frame. Library observations and ground speed analysis stay in `world`.

For an occasional comparison on a `keys` shot, add `"compare_reference_frames": {"s03": ["world", "fpv"]}`. The preview accepts two to four distinct modes and replays the same numeric keys in each. The physical direction may differ. Open `checks.reference_frame_previews.s03.clips` for the videos and `.sheet` for five matching sample times. The comparison leaves the selected mode unchanged.

Check `checks.reference_frames` for the modes used in the cut. Preview, final render and Resolve media use the same choice. Save a new revision to change it.

### Choose the projection at the first framing preview

After the rough cut, the editor chooses a virtual lens for each spherical shot. Compare representative moves before polishing camera keys. Start with the same horizontal angle to isolate the geometry. Then vary the angle for each lens to see which composition carries the action. Review the edges during a pan, the shape of the subject and the cut to the next shot. A dramatic change of perspective can work well for a reveal or a jump.

| `shot_projections` value | Horizontal limits | What to check |
|---|---:|---|
| `stereographic` (default) | 5–340° | Broad action coverage. Watch for curved horizons and trees. |
| `rectilinear` | 5–145° | Straight lines. Keep people away from stretched corners at wide angles. |
| `panini` | 5–175° | Upright trees or buildings in wide views. Check headroom and the bottom of the frame. |
| `fisheye` | 5–220° | A close, immersive move. Check how much curvature the moment can carry. |

`compare_projections` takes two to four names and fixed angles per spherical shot. Each column in `projections-s01.jpg` follows the same camera move at five matching times. See `checks.projection_sheets` for the files. A comparison never changes the chosen view.

Record the choice in `shot_projections` and the reason in the cut. Set the actual angles in the guide or camera keys. Every angle after tracking and widening must fit the selected lens. For example, when switching a 154° route view to a rectilinear lens, tighten the framing to 145° or less and review the ski tips. Alternative projections work on native GoPro MAX, stitched spherical MP4 and native X4 with either software or hardware encoding. Flat clips keep their existing framing.

`compare_fov` accepts two to five distinct angles from 5° to 300° within the chosen lens limits. The preview renders the same move at each fixed width and places five moments side by side in `angles-s01.jpg`. Columns are widths. Rows follow time. First check whether changing the aim would keep the subject comfortably in the smaller view. Check movement before accepting a crop. Comparison clips are cached and do not enter the master.

## Match the colour

Once framing is stable, recommend a palette for the story. Record it in `colour_intent` (1–500 characters). This note guides the editor and has no filter effect. For a snow film, start with textured bright snow, cool shade, warm sunlight and recognisable jacket colours. Keep intentional changes in weather and time of day.

1. Enable `colour_review`. Choose a representative shot for `colour_reference` and adjust that shot first. The default `auto` proposes a shot near the film's typical brightness distribution when enough tonal detail is available. Pin the ID to keep the same reference across changes to the cut.
2. Read `checks.colour` for the reference, intent and file paths. Each row in `colour-*.jpg` shows the source, a suggestion against the reference, the chosen shot correction and the film look. The reference row shows its corrected image in the second column. Compare neighbouring rows in edit order. Check the other preview frames for changes within each shot.
3. Use `colour.json` to inspect `match` and `suggested`. Each comparable shot uses the same corrected reference, before the shared grade. The comparison considers brightness, tonal range, colour intensity and near-neutral areas when available. Very different light or insufficient detail leaves the matching suggestion empty. The independent `standalone` estimate can help balance the reference. Review blue shade, sunsets and whiteouts by eye.
4. Put chosen values in `shot_grades` in a new revision. A single set applies over the shot to avoid visible pumping. Preview again and check the transitions. The matching pass needs no LUT and never replaces an editor's settings.

Supplying `colour_reference`, `shot_grades` or a LUT also enables the review. The report includes a 16-bin luma histogram, 5th, 50th and 95th percentiles, near-black and near-white percentages and RGB statistics across reduced samples of the selected crop. Persistent black borders are excluded where detectable.

| Control | Range | Neutral | Effect |
|---|---:|---:|---|
| `exposure_ev` | −2 to 2 | 0 | Approximate stop adjustment for SDR |
| `temperature` | −1 to 1 | 0 | Cool to warm |
| `tint` | −1 to 1 | 0 | Green to magenta |
| `shadows`, `highlights` | −1 to 1 | 0 | Lower or raise the corresponding tones |
| `contrast` | 0.5 to 1.5 | 1 | Contrast about mid-grey |
| `saturation` | 0 to 2 | 1 | Greyscale to strong colour |

### Optional shared look

Start with the balanced shots. To try a creative SDR look across the film, add the following fields to a new script revision. Here the shared contrast and saturation are neutral so the last two preview columns isolate the LUT effect.

```json
{
  "grade": [1, 1],
  "lut": {"file": "looks/film.cube", "strength": 0.3}
}
```

Use a private path relative to the data root. Supply a UTF-8 3D RGB `.cube` for the working SDR image, with 2–65 points per axis, red varying fastest, a 0–1 input domain and a file size up to 32 MiB. A log conversion LUT expects a different input. Keep LUT files outside the Git checkout. Strength runs from 0 (off) to 1 (default, full effect). Try a light touch first and check skin, saturated clothing and highlight texture.

Planning saves the effective table as `film-look.cube` with the revision and records source and snapshot hashes. Preview and render verify the snapshot. Replacing the source file leaves existing revisions intact. Create a new revision for a new table or strength.

The master applies shot corrections on the 30 fps assembly clock, then the shared `grade`, then the optional LUT, followed by artwork and fades. Shot grading uses FFmpeg's `-/filter_complex` file option to keep long curves out of the Windows command line. Check the final decoded frames for clipping. Detail already clipped in the original cannot be recovered.

### Install the InQik LUTs

The optional [InQik library](https://inqik.com/tools/free-luts/) has 26 creative looks for Rec.709 footage. To use one, ask your agent to install the pack or follow these steps.

1. Check for the requested file in `looks/InQik/` under the configured data root. Reuse an existing installation or a previously downloaded `InQik-free-LUTs.zip`.
2. If you need the ZIP, open the publisher's page in a browser and choose **Download all 26 as a ZIP**. The browser builds the archive. Keep the download outside the checkout. The installer works offline once you have the ZIP.
3. From the checkout, run the following command with the actual download path. Use `--config PATH` if you use a separate settings file.

```powershell
& .\.venv\Scripts\python.exe .\scripts\install-inqik-luts.py "$HOME\Downloads\InQik-free-LUTs.zip"
```

The [installer](../scripts/install-inqik-luts.py) checks all 26 tables with SisuCutAI's LUT reader before installing them. A second run leaves identical files in place. If the folder differs, the script stops and preserves your copy.

For example, try Clean Bright at 65% by adding this field to a new film script. Preview the same frames with and without the look before settling on a strength.

```json
{
  "lut": {"file": "looks/InQik/InQik-Clean-bright.cube", "strength": 0.65}
}
```

## Shape the sound

`audio_review` measures each selected original sound interval locally. See `audio-review.json` for the low-frequency share (20–150 Hz on 8 kHz mono samples), a quiet-window level in dBFS and possible wind. A strong impact, engine or bass note can also trigger a flag. The report never applies filtering by itself.

In `shot_audio`, choose a `profile`. Set `strength` from 0 to 1, default 1, and an optional `gain_db` from −36 to +12 after shot levelling.

| Profile | Treatment |
|---|---|
| `natural` | Existing gentle low-cut filters for ordinary camera sound. |
| `wind` | Stronger low-cut filters. Full strength matches `wind_filter: true`. |
| `speech` | Presence boost, modest compression and a latency-compensated limiter. |
| `denoise` | FFT noise reduction with adaptive floor tracking and compensation for its 25 ms delay at 48 kHz. |

The film's `wind_filter` remains the fallback if a shot has no explicit profile. Compare speech, ski contact and the tail of a shout before committing to noise reduction. Lower strength when a sound loses its texture.

With `audio_review` enabled, shots with explicit controls and source audio also produce a private `audio-s02.wav` comparison. Listen to the natural profile first, then the selected treatment after half a second of silence. Both use the same cut fades and levelling as the mix with shared headroom. There is no music or timeline gain automation in the comparison. Keep these WAV files local.

### Split edits

Enter a signed offset in `audio_cuts_ms` against the **incoming** shot. The example starts s02 sound 300 ms early under s01 (J-cut) and lets it run 450 ms into s03 (L-cut). The other side of each sound cut moves by the same amount. Sound and picture retain the same source clock wherever they coincide. The picture, music clock and total duration stay fixed. Short edge fades follow the audio boundary. Subtitles and speech ducking use the sound intervals.

The first start and last end stay fixed. Both source intervals must fit permitted recording ranges and stay clear of rejected material. Sound cuts cannot cross. Use zero or omit an entry for an ordinary cut.

### Levels and checks

`target_lufs` is an optional integrated loudness target from −30 to −10 LUFS. A trial AAC encode determines a common gain. Positive gain is limited to 12 dB and peak headroom takes priority. With the new sound controls, the trial also checks true peak against −1 dBTP. A highly dynamic mix may stay quieter than the target.

`sound.json` reports source intervals, profiles, gain and the WAV measurement. The final decoded `qa.json` reports integrated LUFS, loudness range in LU, true peak in dBTP and the existing sample peak and RMS in dBFS. A silent or very short recording may have no measurable integrated loudness. Listen to the result to check intelligibility and musical balance.
