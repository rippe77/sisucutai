# SisuCutAI | Reusable analysis and editing decisions

Start with the [editing guide](EDITING.md) and [trip workflow](TRIP-EDITS.md). Run one local media job at a time. Use PowerShell from the repository root. Set $projectId and $assetId to an indexed project and recording. The examples below use source milliseconds on the original video clock. Range ends are exclusive.

```powershell
$cut = '.\.venv\Scripts\sisucutai.exe'
& $cut --json projects
& $cut --json catalog --project $projectId
& $cut --json status --project $projectId
& $cut --json feedback --project $projectId
& $cut --json recap --project $projectId --query 'blue jacket' --limit 8
& $cut --json transcript --project $projectId --query 'laughter'
```

Read the last plan and active decisions before starting a new revision. Search uses saved results without media decoding or model calls. The CLI remains the interface for the agent.

## Local speech and sound

Run this optional setup once on a new installation. It adds the audio dependencies to the project environment and downloads pinned [multilingual Whisper small](https://huggingface.co/Systran/faster-whisper-small) and [YAMNet ONNX](https://huggingface.co/mydubber-org/yamnet-onnx) files under the configured data root. The installer checks the two model binaries against SHA-256 digests. The analysis runs locally on CPU. Keep raw audio, transcripts and paths local.

```powershell
.\scripts\setup.ps1 -Audio
& $cut --json doctor
& $cut --json audio --project $projectId --asset $assetId --language fi
& $cut --json transcript --project $projectId --asset $assetId --limit 50
```

| Audio mode | Saved evidence |
|---|---|
| --mode levels | Peak level and abrupt increases in loudness. No optional models needed. |
| --mode events | Levels plus likely sounds such as voices or laughter. |
| --mode full | Default. Adds speech with word timestamps. Omit --language for automatic detection. |

Omit --asset only for the requested wider scope. Use --limit 3 to process up to three recordings with missing work. The catalogue checkpoints one-minute windows, with 1.5 seconds of speech context where available. A lighter pass preserves existing transcripts. Sound labels and transcripts are estimates. Check wind, overlapping voices, language changes and exact quotations by ear.

For a new film script, add "duck_db": 9 to lower the music by 9 dB during speech, with a 180 ms attack and a 450 ms release. Set "subtitles": true for a separate UTF-8 subtitles.srt. Both features default to off. Transcribe the chosen sound-bearing recordings before planning. The plan stores cues trimmed to the selected words and shifted to the edit clock. To create a sidecar from a matching saved revision, use the following command. An edited subtitle file is protected.

```powershell
& $cut --json film --project $projectId --edit $editId --revision $rev --script $scriptFile --stage subtitles
```

## Moments found on import

`index` and pilot `scan` measure new recordings locally. They read motion sensor data from Insta360 X4 `.insv` and GoPro MAX 5.6K `.360` originals and the sound of every recording. No images leave the computer and no visual analysis starts.

```powershell
& $cut --json moments --project $projectId --kind jump --limit 10
& $cut --json moments --project $projectId --kind fall
& $cut --json moments --project $projectId --kind turn
& $cut --json moments --project $projectId --kind braking_turn
& $cut --json moments --project $projectId --kind stop_turn
& $cut --json moments --project $projectId --asset $assetId
& $cut --json moments --project $projectId --update
```

The last command fills in results for footage imported with an earlier version. Add `--asset $assetId` to update just one recording. Existing visual observations stay intact. See [the MAX field test](GOPRO-MAX.md#check-max-motion-on-a-ski-run) for timing checks.

| Kind | What it suggests | Saved measurements |
|---|---|---|
| `jump` | At least 0.18 s close to free fall | `air_s`, `low_fraction`, `landing_g`, `landing_ms`, `landing_supported`, `near_fall` and rotation. `rise_m` assumes a landing at take-off height and `drop_m` a fall straight off an edge. |
| `impact` | Hard shaking or a softer hit with evidence of a fall | `shake_g`, `peak_g`, `peak_ms`, `turn_deg`, `tumble`, `tilt_deg`, `compression`, `settled`, `fall_candidate` |
| `g_force` | Sustained load, such as a compression, a banked corner or a deep turn. Vibration is averaged out. | `peak_g`, `peak_ms` |
| `surge` | Strong horizontal acceleration during a launch, braking or a fast corner | `peak_g`, `speed_change_kmh`, `impact_overlap` |
| `turn` | A change of camera heading supported by lateral motion | `peak_ms`, `direction`, `heading_change_deg`, `imu_kmh`, `imu_error_kmh` |
| `turn_series` | Three or more alternating turns | `turn_count`, `spray_count`, `peak_ms` of the strongest turn |
| `spray` | A brief bright veil consistent with snow spray and motion | `peak_ms`, `brightness_gain` |
| `braking_turn` | Sharp deceleration during a turn, possibly followed by a stop | `peak_ms`, `direction`, `heading_change_deg`, `before_kmh`, `after_kmh`, `speed_delta_kmh`, `stopped_after`, optional `stop_ms` |
| `action` | The most energetic riding. Large snow clouds often fall here. | `score` |
| `still` | At least four seconds with a steady camera | length |
| `shout` | A loud, high-pitched sound or a shout identified by the sound model | `evidence`, `pitch_hz`, `above_db`, `model_score` when available |
| `laughter` | Laughter according to the optional sound model from `setup.ps1 -Audio` | `model_score` |

- All results are estimates. Look and listen before choosing a cut. A swinging pole can resemble air time, and a radio voice can resemble a shout.
- Compare scores within one kind and evidence group. Scores are ranking aids. A list without `--kind` takes the best of each kind in turn.
- A brief unloading while changing edges can trigger a jump candidate. If the jump lacks support, the same interval can still contribute to a turn when yaw and lateral motion agree. Supported jumps and impacts still mask the heading fit. A restored heading (`heading_restored`) can contribute to the turn arc and connect alternating turns. The speed trace keeps the original disruption flag. Radius estimates skip disrupted arcs.
- Use `--kind fall` to select `impact` rows with `fall_candidate`. Counts keep the original impact label. Check the lead-in and recovery. Large cumulative camera rotation (`tumble`) can come from repeated swings. The detector also checks the angle between averaged acceleration vectors before and after the shock. After an impact, look up to 4.5 seconds ahead for a distinct roll into a quieter posture. When present, `fall_ms` marks the estimated posture change and `quiet_after_ms` the start of a quieter second. Review both instants. A separate `soft_fall` candidate can have no hard hit or compression. It requires rotation, changed posture, slowing and a quiet aftermath. Without image confirmation require a stop and an estimated approach of at least 10 km/h. `tilt_deg` estimates this change of apparent vertical, which can include acceleration. `peak_ms` marks the strongest 40 ms load within the group. The first contact may occur earlier.
- On recordings of at least 20 seconds the detector adjusts its quiet thresholds to the calmer parts of that recording. A soft fall that only passes the original quiet check stays searchable with `marginal_quiet` and weak support.
- For a fixed camera, inspect `down_pose_ms`, `pose_return_ms` and `travel_after_ms` when present. The first two mark a sustained tilt away from the approach pose and a sustained return. The third needs another 1.6 seconds of ground motion. The search ends at the next impact or after 30 seconds. A change in camera pose alone cannot confirm that a skier got up. Selfie sticks skip this inference.
- Jump ranking checks the integrated downward velocity change during flight (`air_dv_m_s`) and how much is recovered in the first 650 ms after it (`recovery_m_s`). A brief spike can satisfy `landing_supported` while providing little upward impulse. `jump_supported` requires a supported landing and evidence of recovery. For a borderline recovery with little rotation, impulses on both sides of flight can supply additional evidence (`paired_impulses`). The load integrals in `launch_load_m_s` and `landing_load_m_s` include lateral forces. This fallback is disabled on a known selfie stick. A nearby fall or large speed loss reduces priority. Check `landing_ms` against the skis before cutting. For a confirmed selfie stick, `pole_swing` flags continuous fast camera rotation across at least two bins covering the apparent flight through landing. When the speed trend is unknown and all those bins have a short stop-anchored estimate below 6 km/h, `possible_handling` lowers jump support. The jump and measured loads remain searchable. A modelled or carried speed alone cannot lower support this way.
- For jumps and impacts, `speed_trend` compares the approach and exit when both are measurable. When the immediate comparison is inconclusive, a jump can use up to three seconds on each side to establish continued travel (`flow_window_ms`). This wider search excludes nearby impacts, stops and pole swings. A sharp slowdown can support a borderline fall with compression, rotation and tilt. Continued travel weakens a moderate tilt. `fall_support` ranks candidates. `speed_delta_kmh` is a signed difference of speed magnitudes. `horizontal_dv_kmh` at an impact is the magnitude of the change in the velocity vector over 1.5 s. A turn alone can produce a large vector change.
- Use `--kind braking_turn` to find strong braking through a bend, including turns where the skier continues at lower speed. `--kind stop_turn` selects the subset followed by a probable stop. Both return `braking_turn` rows. The estimated approach must reach 12 km/h and lose at least 9 km/h and 35% within two seconds. Check the picture at `peak_ms`, the centre of the sharpest 600 ms speed drop. The stop search spans four seconds after the window. If the last second was already at or below 3 km/h, the detector allows another 1.6 seconds for a quiet stop to register. An unconfirmed stop leaves `stopped_after` false. Check for resumed motion before assuming a stop. Residual ground motion can belong to the same sliding stop if the measured flow has fallen without interruption since the turn exit and drops by at least 20% over each three-bin check. Once this exception is used, renewed ground motion after a dip or gap ends the search. A later stop still needs its own stationary evidence. A changing camera heading alone is insufficient. Confirmed selfie sticks skip this detector.
- Motion v9 integrates horizontal acceleration in a gyro-stabilised frame at 50 Hz. `local_dv_kmh` is the magnitude of the change in the horizontal velocity vector over `local_window_ms` centred on `local_dv_ms`. `local_dv_error_kmh` accounts for endpoint variation and a tilt allowance. It is a heuristic. Large values of the vector change are compatible with constant speed through a turn.
- Across take-off and landing, `speed_trend=small_change` means the vector change plus the estimated error is at most 6 km/h. This can improve the ranking of an otherwise supported jump with uncertain absolute speeds. It cannot establish the approach speed or prove that the skier kept moving. The detector checks the measured impulse instead of assuming constant speed.
- For falls, inspect the strongest one-second impulse near the original hit and any delayed drop. `rapid_braking` needs corroborating slowdown evidence such as a loss of scene motion or a short speed estimate constrained by a nearby stop. A fall still needs separate evidence of a posture change or tumble. Rapid braking and a bend can occur without a fall.
- When available, `nearby_voice` in moment results lists model-supported shouts and laughter overlapping the three seconds following the landing, impact peak or delayed fall. An overlap is a cue for review. The detector cannot identify the speaker or determine the cause.
- Sound version 3 measures changes in non-tonal sound at contact (`contact_rise_db`), in flight (`air_quieter_db`) and afterwards (`levels_drop_db`, `rumble_drop_db`, `hiss_drop_db`). Low and high bands can include wind, ski noise and other sounds. A clear `contact_audio` cue can raise the priority of a supported jump. Sound alone cannot create a jump or fall.
- Shout searches favour agreement between pitch and the sound model, followed by model-only and pitch-only matches. Strong speech overlapping a pitch-only match sets `speech_overlap` and moves it to the last group. If the optional model fails to load, import reports `sound_model` in `failed` and continues with pitch alone. Run `moments --update` after repairing the model.
- The motion detector works without GPS, a mount label or image analysis. It propagates the vertical with the gyroscope and uses a scalar Kalman gain to correct tilt from the accelerometer, giving quiet spans more weight. `speed_change_kmh` measures the magnitude of the integrated horizontal velocity change across one short surge. Even a constant-speed turn can produce a large value. Avoid interpreting impacts or pole swings as rider velocity. Absolute speed requires a separate reference. Never accumulate these values across a descent.
- Without a speed reference the sensor cannot distinguish a steady glide from a stop. A single surge cannot establish braking. Keep the distinction between camera and skier motion, especially with a handheld pole.
- Times use the original video clock. Sensor and sound events agreed within about two video frames in the X4 test recordings.
- `recap --query jump` also returns matching sensor and sound moments in a separate `moments` list.
- A new general analysis takes up to two extra samples per 36 seconds at jumps, impacts and voices. Shouts supported by both detectors come first. Pitch alone has the lowest priority. Cues less than 450 ms apart share one sample. Recordings analysed earlier keep their samples and need no new model calls.

Results belong to the content of the recording, so other projects and edits reuse them. The `detections` table stores each run's recording hash, detector and version, input, model, thresholds, analysed range and time. The `moments` table refers to it. A changed detector adds a new run and keeps the earlier one as history. See [the catalogue tables](USAGE.md#catalogue-tables).

### Speed and stops

```powershell
& $cut --json speed --project $projectId --asset $assetId
& $cut --json speed --project $projectId --asset $assetId --visual
& $cut --json speed --project $projectId --asset $assetId --height-m 1.8
& $cut --json speed --project $projectId --visual --asset $firstId --asset $secondId
```

Motion version 14 saves an estimate every 200 ms on the source clock. For older imports run `moments --update` first. It recalculates the trace from the sensors and reuses ground motion and scene measurements from a previous visual pass. The first command reads the saved trace. A probable stop requires at least 1.6 s of quiet evidence outside jumps and impacts. A recording may start at speed. A push followed by quiet coasting should retain its velocity. After partial braking, a short integral from a recent stop can also preserve a steady glide when gravity is stable. A violent spin or shock interrupts integration.

A single speed report groups the trace into `phases`. The travel state uses different entry and exit speeds to avoid flicker. States include `unknown`, `stationary`, `starting`, `riding`, `turning`, `braking`, `jump`, `impact` and `possible_fall`. These are editing cues derived from the same estimates. They provide no independent confirmation. The braking label currently covers detected braking turns.

With an unknown mount, `mount_estimate` may suggest `helmet`, `chest`, `backpack` or `selfie`. The detector estimates an effective lever from angular acceleration and accelerometer changes across several four-second windows. Arm length, orientation and fit consistency are heuristic. The 90th percentile of two-second pose deviations (`pose_spread_deg`) helps distinguish a moving pole from an upright backpack mount. Ambiguous angles can leave the hint empty. The camera can move on its mount. A null result or hint means insufficient evidence. Confirm visually before setting a mount. Only explicit choices select a mount-specific policy.

For a confirmed selfie stick, run `moments --project ID --asset ASSET --update --mount selfie`. This applies to the whole recording by content across projects. Use `--mount unknown` to reset. Do not copy a single uncertain visual guess. Other mounts use the default model. A stick needs a longer unconfirmed stop. Fast swings suppress ground speed and braking evidence, raise uncertainty and cannot establish skier turns. The optional visual refinement keeps the mount. This is separate from editorial tracking overrides.

For a helmet, backpack, selfie stick or unspecified mount, the motion pass also checks whether rotation explains the measured acceleration. The fit needs at least three four-second windows, a consistent effective lever vector and a median fit of at least 0.65. A valid `lever_model` reports the arm in camera coordinates (metres) and the fit. This is a physical signal check independent of the mount label. A failed fit leaves the original inertial path intact.

The estimator subtracts rotation-induced motion in the inertial frame. The change in rotational velocity includes tangential and centripetal acceleration. Short integrations use that change, while the heading model subtracts the averaged velocity vector from its own speed fit. The raw stop checks, camera orientation, impact loads and airborne intervals remain independent of the correction. `lever_kmh` is the magnitude of rotational velocity and `lever_gain` tapers the correction when local evidence is weak. Hand translation and a flexing pole can still move the camera relative to the rider. Never subtract the scalar magnitude directly from ground speed.

With a camera height, the GPS-free series filters isolated ground matches and eases changes between visual and inertial estimates in both directions. The normal transition allowance is 5 km/h per 200 ms, or more when the IMU supports it. A changed value has source `smoothed` and keeps `unsmoothed_kmh`. Raw visual, IMU and GPS values remain separate. Smoothing improves continuity and can delay genuine changes.

A fall candidate can have `stopped_before` when a full stop immediately precedes the impact window. Picking up a camera can produce both high acceleration and large rotation. If the speed trend is unknown, this earlier stop weakens the fall ranking. The impact and fall candidate remain searchable. A fall from rest is still possible.

The detector rotates acceleration into a common frame with the gyroscope. Nearby stops provide vertical references and provisional zero velocities. When enough pairs of samples three seconds apart lie within stops, the detector estimates a small constant gyro offset from the apparent drift of gravity. This reduces the amount of gravity counted as horizontal acceleration. The detector integrates forward and backward and blends velocity vectors where estimates overlap.

The 12 s limit applies to integration from each stop. From 6 to 12 s the estimate gradually shifts to a local fit, even when that fit is uncertain. Disagreement raises the reported uncertainty. Gaps in the fit reduce its weight. Without a local fit the detector can carry a speed forward or backward with increasing uncertainty. The trace can span the whole recording.

| Status | Evidence |
|---|---|
| `stop` | Probable rest, including at the start if supported |
| `short` | Inertial estimate within six seconds of a stop |
| `drift` | 6–12 s from a stop, transitioning to a local fit when available |
| `model` | Speed from the relationship between camera heading and horizontal acceleration over a moving window of up to 20 s |
| `carried` | Interpolated between nearby estimates or held from the closest available one. Uncertainty grows with the gap |
| `unknown` | Insufficient evidence to establish any velocity in the interval, or a severe shock. Speed is null |

The local fit removes initial velocity and slowly varying tilt error. It estimates the angle between a camera axis and travel as well as a speed. This works best on a fixed mount with several bends. Straight paths, swinging poles and head turns make the result uncertain. `imu_error_kmh` is a heuristic uncertainty scale based on time from a stop, fit residual and available direction changes. It has no guaranteed coverage. The general before/after comparison requires a combined uncertainty of at most half the approach speed. Short local impulses have a separate uncertainty estimate.

Use `delta_1s_kmh` and `delta_3s_kmh` for signed changes of estimated inertial speed over the preceding one or three seconds. Compare uncertainty at both ends. Deltas remain null across gaps. The `turn` detector checks a 1.6 s change of heading against the observed change of velocity. Search for left or right turns with `archive_moments`. Positive angles indicate left turns. The angle describes camera heading and can exceed the rider's actual change of course. Verify direction and timing in the picture.

When the gyro supports a wider arc, `arc_deg` gives its signed angle, `duration_ms` its length in time and `turn_rate_deg_s` the mean absolute turning rate. `heading_change_deg` retains the original peak-window measurement. Inspect `before_kmh` and `after_kmh` with the nearby inertial uncertainties. Effective `radius_m` and `lateral_g` require compatible measured acceleration. With a well-constrained speed, `radius_source=trace` uses speed divided by mean angular rate. When that speed is uncertain, `yaw_accel` fits the rotating acceleration vector to the gyro yaw rate across the arc and its shoulders. A constant offset accounts for residual gravity. `arc_fit` gives the fraction of smoothed acceleration variance explained and `arc_kmh` is the implied speed. The local fit needs at least one second, 23 degrees of rotation, varying excitation and a fit of at least 0.65. It never feeds back into the speed trace. Both radius methods assume roughly constant speed. Head or pole motion can bias the fit. They cannot establish ski edge angle or exact trajectory.

Use `moments --kind turn_series` for sequences of at least three alternating peaks 0.6 to 6 seconds apart. A stop or disruption without a restored heading breaks the sequence. Use `--kind spray` for a possible burst of powder. The optional ground pass measures brightness and contrast on frames already being decoded. A bright veil needs contrast recovery and a nearby turn or horizontal movement. Against already bright snow, a weaker brightness increase requires at least two adjacent low-contrast bins. A partial veil requires a simultaneous loss of fine detail and contrast for at least 0.4 seconds between textured views. A peak from this weaker cue has `partial: true`. Its `partial_contrast_drop` is kept separate from full whiteouts and does not change visual speed weighting. Plain snow, glare or a moving camera can fool this check. Spray outside the downward view or lingering on the lens can go undetected. Inspect the picture. Older ground passes require an explicit `speed --refresh-ground` to collect these cues.

Use `--visual` on a full X4 or MAX recording for a local second pass. This renders a temporary stabilised downward preview and checks whether multiple patches of the ground move together. Motion in the image can veto a false stop. For a possible fall with an unclear trend, a wider view can supply relative scene motion (`scene_slowed` or `scene_carried`). The pass saves a new motion run shared across projects. Subsequent requests reuse a current pass. If an earlier pass lacks geometry, `moments --update` reuses the saved flow without generating new images. Use `speed --project ID --asset ASSET --refresh-ground` to explicitly measure the ground again. No cloud model is involved.

Repeat `--asset` for an explicit batch. Check `recordings` for per-recording summaries and `failed` for individual problems. Use one `--asset` to read the full trace. Successful measurements are saved separately, so a retry can skip completed work.

One local job renders at most one preview at a time. While the next preview renders, the previous preview is matched in frame order using half the logical CPUs available to the process, rounded down and limited to 1–4 workers. At most two temporary previews are needed. This keeps the original sampling rate and leaves the visual pass opt-in.

Optical flow is in camera heights per second. Supply `--height-m` with a nominal camera height above ground in metres for a visual speed estimate. You can change this assumption when reading the trace. Slope, variable pole height, airtime, spray and foreground objects can distort or hide motion. Check the picture before interpreting any value as rider speed.

On textured ground the matcher can separate translation from expansion. `clearance_rate` estimates the change in log clearance per second. `apparent_slope_deg` is a diagnostic of local perspective. Only a confirmed selfie stick enables automatic height adjustment. The detector accumulates at least a second of consecutive measurements relative to a rolling median. It applies a relative correction (`height_ratio`) only when it reduces local variation in ground speed. It also checks brief vertical motion (`heave_m`) against simultaneous image motion. Only corroborated lifts (`lift_supported`) can replace the geometry adjustment. A conflict or excessive drift can set `height_uncertain` and suppress that visual speed as a source. Where neither correction is available, the nominal scale remains an assumption. Uniform snow often gives too few matches. A slow change of pole height can look like a real acceleration.

When heights are known at different times, provide two or more points for one recording. Times are seconds on the original video clock. For example, a pole may rise from 1.1 m to 1.9 m then return to 1.3 m.

```powershell
& $cut --json speed --project $projectId --asset $assetId --height-at 0 1.1 --height-at 4 1.9 --height-at 9 1.3
```

The report interpolates linearly, holds the endpoint heights outside the supplied interval and skips automatic height adjustments. This option replaces `--height-m` and leaves the saved trace unchanged. Look for `height_m` on individual corrected or manually scaled visual samples.

Use `gps_free_kmh` to see the estimate even where the camera has GPS. Its `gps_free_source` describes which measurements contributed.

| Source | Rule |
|---|---|
| `imu` | Use `imu_kmh` when height is missing or ground motion lacks support. |
| `visual` | Use `visual_kmh` at the supplied height during sustained ground matches. |
| `fused` | Combine IMU speed with sustained or locally consistent ground motion, weighted by measurement uncertainty. |
| `rts` | Smooth a short uncertain interval with a forward Kalman filter and a backward Rauch–Tung–Striebel pass. |
| `predicted` | Continue recent visual or fused travel through a weak IMU-only tail or the start of a long gap. |
| `smoothed` | Continuity filtering changed the chosen estimate. |
| null | No eligible speed. |

For a direct combination, `ground_weight` ranges from 0 (inertial only) to 1 (ground only), before continuity filtering. A null weight indicates a gap repair or forecast. `ground_error_kmh` reflects the image speed scale, local variation, camera swing and possible spray. Sustained matches have more influence when inertial uncertainty is large. `gps_free_error_kmh` gives the resulting heuristic error scale, including disagreement and adjustments from smoothing. These are engineering estimates without guaranteed statistical coverage.

`flow_supported` marks at least 1.6 s of consecutive ground measurements. A brief loss of texture can split a smooth glide. When coverage breaks, the report checks whether nearby measurements can constrain inertial drift.

- The inertial status must be `drift`, `model` or `carried`, with uncertainty of at least 25% of the inertial speed.
- The search extends up to 3.2 s in each direction and stops at a clock gap, unknown speed, motion below 10 km/h or conflicting evidence. Each visual estimate must agree with the corresponding inertial estimate to within its uncertainty and within 50% of its speed. Continuous ground matches remain eligible at any speed.
- At least eight measurements must agree within 20% of the local visual median, including one within 1.6 s. The median must also pass the speed agreement check at the current time. Fusion gives the median more weight as inertial uncertainty increases. The 20% allowance and inertial uncertainty are heuristic.

The one-sided prediction requires 2.4 seconds of stable visual or fused travel with at least two direct measurements. It uses a fraction of the inertial speed change. The uncertainty grows with elapsed time and horizontal acceleration. The estimate fades back to inertial speed over the last two seconds of a six-second horizon. A clock break, shock, strong speed change, turn or conflicting measurement interrupts prediction. `forecast_ms` and `forecast_error_kmh` identify these bins even if continuity filtering changes the source to `smoothed`. See [held-out GPS comparisons](GOPRO-MAX.md#test-ground-scale-on-other-recordings) to test whether a different effective height transfers.

The two-sided filter runs only if local fusion leaves an IMU-only hole. For gaps up to four seconds it prefers sustained visual measurements at both ends. In patchy coverage it can also repair the IMU-only part between two seconds of combined evidence, one second on each side with at least two direct ground measurements per side. Both speeds must be at least 12 km/h and agree within 25% of the lower speed. Repaired speeds never serve as anchors. It skips stops, shocks, jumps, sharp turns, clock gaps and conflicting evidence. Normally the fitted speed must stay within the inertial uncertainty. A full loss of ground tracking can span up to six seconds when each side has at least 1.2 seconds of stable, sustained visual measurements within 20% of its anchor. In this case the filter accepts inertial estimates down to 6 km/h and disagreement up to 1.5 times the inertial uncertainty. A braking or possible fall phase blocks the repair. `before_rts_kmh` preserves the earlier estimate and `rts_error_kmh` combines filter variance, scale uncertainty and disagreement with the inertial model. It has no guaranteed statistical coverage.

All checks use the full recording before trimming. A fused estimate can span a brief gap in texture. `visual_kmh` and `flow_per_s` remain absent where there was no ground measurement. The choice is made when reading the report. It leaves local stop and event checks and the inertial speed deltas unchanged. A wrong camera height can still bias the result.

`speed_kmh` prefers a coincident GPS reading and otherwise uses `gps_free_kmh`. A reported DOP above 2 or a median absolute deviation above 1 km/h inside a bin can reduce `gps_weight` and give source `gps_fused` when an independent estimate has an error scale. A missing DOP alone incurs no penalty. GPS is never blended into `gps_free_kmh`. Use `gps_kmh` for the raw reference and `gps_free_kmh` to validate the estimator. GPS comes from the current unambiguous MAX or GPX match, excludes reported DOP above 5 and never enters detection. `gps_comparison` gives the sample count and mean absolute error in km/h for each inertial status, all raw visual estimates and the GPS-free result on overlapping bins only. Inspect coverage alongside error. With at least five seconds of usable overlap, `gps_scale_check` reports the 10th, 50th and 90th percentiles of GPS speed divided by ground flow. This effective scale in metres includes slope and camera movement. It stays separate from the GPS-free calculation. No coordinates are returned.

**To support another camera,** add a reader to `READERS` in `src/sisucutai/motion.py`. A reader receives the asset and configuration. It returns acceleration in g and angular velocity in rad/s on a 1 kHz grid, with times in milliseconds from the first video frame. The detectors need no changes. Test the reader with real files, including the clock offset. The X4 and MAX readers have been checked with camera originals. The MAX checks included synthetic events and ski recordings with embedded GPS.

### Optional visual odometry benchmark

[The OpenCV experiment](checks/visual_odometry.py) runs separately from import, event detection and speed estimation. Use a short, reduced, constant-frame-rate rectilinear preview with fixed horizontal field of view, no cuts, zoom or retiming. Pass the original timestamp of frame zero in milliseconds and the matching single-recording speed report. Keep both inputs in private storage.

```powershell
& $cut --json speed --project $projectId --asset $assetId --height-m 1.8 | Set-Content -Encoding utf8 $trace
.\.venv\Scripts\python.exe checks\visual_odometry.py $preview --fov 100 --start-ms 0 --seconds 5 --trace $trace
```

Choose the actual camera height and preview FOV. Omit `--trace` to check tracking alone. ORB runs locally without weights. To compare XFeat, pass `--xfeat` with a trusted 640 × 640 ONNX model. The script downloads nothing.

The single-camera trajectory has arbitrary scale. The benchmark fixes it per continuous segment using the first 1.6 seconds of qualifying GPS-free estimates. It scores subsequent 200 ms intervals against simultaneous GPS, only where both estimates exist. A gap resets calibration. Compare paired error alongside coverage and repeat the run. A pose in every frame does not guarantee consistent scale. The trial measures 3D camera displacement, while GPS measures horizontal travel. Slopes, camera handling and drifting reconstructions can dominate the difference.

## Adaptive visual scouting

Use the general pass for new projects. Run audio first if speech and reactions should guide the sampling. To extend an older project, begin with a single recording or a known gap. Only broaden the analysis within the editor's requested scope.

```powershell
& $cut --json analyze --library --recap --project $projectId --sampling general --asset $assetId
& $cut --json analyze --library --recap --project $projectId --asset $assetId --start-ms 2000 --end-ms 5500
& $cut --json recap --project $projectId --query 'bike repair'
```

- The local pass measures motion, contrast loss and sound every 200 ms. General sampling spreads observations roughly four seconds apart, adds local peaks and uses cached audio cues. A second pass checks neighbours at 250 ms increments around high-value, uncertain or partially hidden events within a budget. A targeted window takes samples every 250 ms for up to 30 seconds. All selections snap to actual frames inside the recording or window.
- The visual model is Luna in Codex or Haiku in Claude Code. The text below names Luna and Astra. [Haiku through Claude Code](#haiku-through-claude-code) lists the differences.
- After independent image estimates and explicit corrections, the timeline can resolve a short mount disagreement or unknown interval bracketed by matching, trusted camera positions. Both anchors must be within 12 seconds and the outlier samples must span at most four seconds, with a frame of rounding tolerance. Conflicting known mounts normally require two observations per side. Camera handling, a reported handoff, a fall, explicit corrections and manual overrides take priority. Inspect `observed_mount` for the prior label. Search, subject tracking and cut checks use the resolved observations. Reads preserve original data and never request new images. A sustained disagreement or conflicting analyses can still need visual review.
- Luna receives up to 12 ordered reduced views of one recording per request. It returns activity, surroundings, mount, subject, evidence, tags, visibility, confidence and a target box where supported. The lower view on spherical sheets helps identify placement. A scene without a distinct subject can have an empty box.
- New adaptive projects default to general sampling. Projects with an earlier ski pass keep legacy sampling. A scoped --asset run preserves the project default. An explicit unscoped --sampling general or --sampling legacy selects the default for subsequent adaptive runs. Repeating the same general request reuses matching sample times from other general passes. Changes to the media, proxy, range, prompt, schema or model can require new work.
- Use --limit for the number of recordings needing fresh calls. Pause general sampling with the pause command, then repeat the same analysis to resume. Completed batches remain in SQLite. Avoid starting the separate dense library queue to resume a recap.
- The general pass writes conversation.html and conversation.json in the project directory. The earlier adaptive.html and recap.html remain separate. A targeted window alone never marks an entire recording complete.

## Recording conversations

The general pass keeps one continuing Luna thread per recording and analysis signature. A matched X4 original and proxy share one logical recording. Each visual turn carries up to 12 ordered reduced images and their source times. Detail and targeted turns can revisit earlier parts of the recording. Only missing timestamps receive new base observations. The model updates a running recording summary alongside each batch. Long conversations can be compacted by Codex. Individual accepted observations remain available in SQLite.

The coordinator prepares media serially. It starts up to four local `codex app-server` workers on demand over stdio. Each worker keeps its process open for the job. A recording keeps the same worker until completion, with at most one outstanding turn. The next recording receives its own thread, even when reusing the process. Workers exit when the job ends. A failed connection may require another process start. Unlimited runs start longer recordings first. Limited runs retain catalogue order. Both use the same source numbers in reports.

### Recording context from Astra

Before the first missing base samples of a full general analysis, GPT-6.3 Astra High receives up to five reduced images in one temporary thread on the same worker. The program divides the indexed source interval into five equal parts and uses the actual presentation time nearest each midpoint (10%, 30%, 50%, 70% and 90%). Very short clips use one part per second rounded up. Repeated presentation times collapse to one. Spherical samples use labelled horizon panels and a downward overview. Ordinary video uses upright images.

Astra estimates mount, main activity and setting independently at each instant. The coordinator compares labels at 70% confidence or higher, skips unknowns and records possible changes indicated by Astra or inferred from conflicting estimates. This threshold is a working heuristic. For each Luna slot, only matching confident labels from the surrounding samples are supplied. Outside the sampled span, the closest endpoint supplies context. A possible change suppresses the affected hint between its bounding samples. Other fields can still be useful. For example, a switch from skiing to dining can leave the camera mount unchanged. Sparse sampling can miss brief changes. Luna must prefer current visual evidence. Its prompt receives category labels, confidence values and change intervals. Free-text explanations stay in the local report.

The profile is saved before Luna starts. SQLite keys include recording and proxy hashes, source bounds, media kind, sample policy, prompt, schema and model. A pause after profiling can resume with no repeat Astra call. A targeted window may reuse a saved profile and never requests a full-recording profile. Completed recordings keep their observations without automatic backfill. Set `astra_context = false` under `[vision]` in the local settings to disable new profiles and their injection into upcoming turns. Previously saved observations and thread history remain in place.

### Haiku through Claude Code

When [the project uses Claude](USAGE.md#choose-the-image-service), Claude Haiku 5.5 does the work of both Astra and Luna. Sampling, the basic prompts, stored results and event checks stay the same, with these differences:

- Each turn runs `claude -p` once. It has no tools, plugins, MCP servers or project files and ignores API keys in the environment. The claude.ai sign-in and its usage limits apply.
- New samples use Low effort instead of Medium. Haiku reasons much more than Luna at the same level, and Low gave equally good labels and boxes in a comparison on real footage. Event checks and context samples use High.
- The prompt defines activities, camera placements and the value scale. Without the definitions Haiku gave lower values than Luna and confused a selfie pole with other mounts. Going uphill on skis should count as `hiking`, but Haiku still labelled a tested climb as `skiing`. Check the direction of travel in the frames.
- Text that is longer than the stored limit is cut after a full sentence. Claude Code would otherwise reject the whole answer and Haiku would write it again.
- Every image has a slot number beside it. Without one, Haiku mixed up neighbouring samples in long batches.
- Haiku gives positions in pixels of the attached image. The CLI converts them to the view and coordinates that Codex results use. If the position lies in another view than the one named, the position decides. A position outside the horizon views is stored as no target.
- The `astra_` fields in status and reports count recording context from either service. Each new turn stores its `model`, and `recap.images_by_model` shows how many samples each model saw.
- Claude Code keeps its conversations on this computer, including the reduced images, and deletes old ones after its `cleanupPeriodDays` setting. If a conversation is gone or contains a rejected answer, the next turn starts a new one with the saved recording summary. Observations stay in SQLite.

### Single visual pass and event review

| Luna effort | Scope | Effect on stored results |
|---|---|---|
| Medium | Every new coarse, detail or targeted sample | Store activity, evidence, mount, selected view, focal subject and box together. Keep separate event and framing confidence values and a running recording summary. |
| High | Possible falls, impacts, recoveries, burial, severe spray, visibility below 35% or confidence below 55% | Include up to two preceding and three following samples within 6.5 seconds of the trigger. Reassess the event, visibility and outcome in time order. |

If a High request boundary crosses a sharp change in visibility, check the transition again in one ordered group. The adjacent samples must be at most 1.5 seconds apart, with visibility reaching both 10% or less and at least 35% near that boundary. Include the approach and outcome where available. These additional High turns appear as `transition` reviews. Previously checked boundaries are reused.

The combined spherical request separates the four horizon rectangles with labelled headers. The top row is v1 then v2. The second row is v3 then v4. The square below is for placement context. A box is local to the selected rectangle and excludes the header. Ordinary video keeps its single upright view. Check the actual subject before using an automatic crop. A full-tile box gives little tracking information.

The gallery, search and tracking consume the combined observations. High updates event evidence while preserving combined Medium framing. Separate camera-only turns are reserved for unfinished older Low X4 samples. Earlier Low summaries, camera checks and completed conversations remain usable. Review counts include second looks at the same instants. A change to the review policy can invalidate its completion marker while preserving compatible base samples. The separate pilot, dense library and legacy modes retain their existing behaviour.

```powershell
& $cut --json analyze --library --recap --sampling general --project $projectId
& $cut --json status --project $projectId
& $cut --json pause --project $projectId
```

Use the first command to start or resume, the second to check progress and the third only when stopping. A pause drains in-flight requests. Each accepted turn commits its session binding and samples together. The next invocation resumes by exact thread UUID. Codex stores session history locally, including reduced images. Keep that history on the workstation for continuation. The SQLite backup protects observations and session identifiers. It does not contain the Codex session files.

Read `recap.general_ready` for completed conversations, `recap.conversation_images` for their total samples including work in progress, and `recap.last_run.active_recordings` for current workers. `independent_ready` counts prior independent batches by complete recording. `legacy_ready` counts completed ski passes. Combined `ready` includes older results. The HTML refreshes after each group of completed recordings and on normal exit or pause.

Independent batches cannot restore an earlier thread. The first conversational pass reuses local measurements, audio results and matching projections and submits fresh visual turns. Earlier batches retain their own cache keys. Unchanged conversational samples are reused on subsequent runs. The separate dense and legacy queues retain their existing behaviour.

Use `recap.visual_ready` for completed visual work and `recap.general_ready` for completion including any required visual transition checks. Compare `recap.combined_images` with `recap.conversation_images` to see how many base samples used the combined pass. `recap.reviewed_images` counts additional visual checks separately. The gallery and `videos[].astra_profile` in conversation.json show the estimates and possible changes.

For the last run, `calls` includes Astra. `calls_by_effort` and `images_by_effort` count Luna only. Read `astra_calls`, `astra_images`, `astra_changes` and `astra_usage` for new Astra work. The catalogue reports `recap.astra_profiles`, `recap.astra_images`, `recap.astra_changes` and `recap.astra_usage` across saved profiles. `recap.conversation_usage` counts accepted Luna conversation turns including reviews. Each recording contributes its latest cumulative counters once. `recap.usage` also includes the Astra profiles and earlier independent batches. Request times may overlap across recordings. Token counts alone do not measure subscription quota.

### Completion and historical corrections

General analysis ends after the last required visual turn. Each batch updates the running summary in the same recording conversation. Full runs, resumes and targeted windows skip the former automatic text-only review. A completed recording remains ready without a final review record. Repeating an unchanged run makes no model calls.

Earlier context reviews and corrections remain in SQLite. Their historical counts appear in `recap.revision_checks` and `recap.corrections`. Revised observations continue to feed search, tracking and reports. The gallery shows the supporting timestamp and reason, and the recording's `corrections` list in the JSON preserves the earlier and updated fields.

## Following a subject

Each example below is one six-field row for the film script's cuts array. Source numbers follow recap order. Start and duration are in seconds. Use words from the focal subject description. A mention of another person in the surrounding scene is insufficient to identify their position.

```json
[1, 2.0, 4.5, "track", {"target": "blue jacket"}, "Keep the lead rider in view through the turn."]
```

When the target is unambiguous in a reviewed frame, a manual seed can bypass visual inference.

```json
[2, 1.0, 3.0, "track", {"view": "flat", "offset_s": 0.3, "box": [250, 150, 500, 900]}, "Follow the person carrying the dish."]
```

The box gives left, top, right and bottom in thousandths of the selected view from its top left. The offset is relative to the trim. Use flat for an upright ordinary frame, v1 through v4 for individual spherical horizon panels, or down for the local 260° downward tracking projection. The entire contact sheet has a different coordinate system.

Local tracking measures the selected trim and reuses measurements between delivery shapes. Spherical planning compares a steady view, a lead into movement and a wider view. The close skier mode can use a snow-specific silhouette. Ordinary footage uses a moving crop or fits the whole frame if coverage is uncertain. Check the preview's review list, tracking method, longest gaps and estimated clipping. Inspect both formats through turns, obstructions and similar-looking subjects. Re-seed, shorten the trim, use manual camera keys or fit the flat frame if the target drifts.

## Cutting to music

```powershell
& $cut --json music --project $projectId --track music/score.wav
```

The local analysis returns the tempo, the first beat of each bar and the points where the music changes. Section levels are relative to the loudest section. A fast song can fit two tempos equally well. Check `half_beat_ambiguous` and `downbeat_margin`, then listen. Pass `--first-downbeat 0.56` or `--bpm 220` if the grid is off, and put the same values in the film script.

A cut length in the script can be seconds or music, such as `"2 bars"`, `"1 bar"` or `"3 beats"`. Cut points follow the beats of the current music cue and land on whole video frames. Use `"end"` as the time of the last manual camera key and as the length of a music cue, because the exact length in seconds follows from the music.

```json
"grid": {"first_downbeat": 0.56},
"cues": [[0, 0.56, "end", 0.05, 1.5]],
"cuts": [[1, 12.4, "2 bars", "keys", [[0, 170, -20, 115], [1.5, 190, -18, 115], ["end", 215, -18, 110]], "Follow the turn."]]
```

Use [event timing and playback controls](docs/FINISHING.md#time-the-action) to land an action inside a shot on a beat, downbeat or section change. Look for an existing `moments` result or choose a source timestamp from the frames. Check `checks.rhythm` and the marked preview frame. You can offset one cut to protect a movement without shifting later cuts.

## Published films

```powershell
& $cut --json published --project $projectId --edit $editId --revision $rev --name 'Public title' --date 2026-01-31
& $cut --json published --project $projectId
```

Mark a revision once the editor says it is public. Later previews list the shots that reuse its source ranges and the share of new footage. Search results show `published_in`. This is information for the editor. Reuse stays allowed. Use `--remove` to undo a mark.

## Editorial memory

Record explicit decisions for the current project. Use either an exact shot in a saved revision, a source interval, or a tag. Examples are independent.

```powershell
& $cut --json feedback --project $projectId --edit $editId --revision $rev --shot s01 --action keep --note 'Keep the closing reaction'
& $cut --json feedback --project $projectId --edit $editId --revision $rev --at 0:32
& $cut --json feedback --project $projectId --edit $editId --revision $rev --at 0:32 --action reject --note 'Leave this out'
& $cut --json feedback --project $projectId --edit $editId --revision $rev --at 1:10-1:14 --action prefer
& $cut --json feedback --project $projectId --asset $assetId --start-ms 2000 --end-ms 4200 --action wider
& $cut --json feedback --project $projectId --tag cycling --action prefer
& $cut --json feedback --project $projectId --tag cycling --action clear
& $cut --json feedback --project $projectId --history
```

- Use `--at` for comments with a viewing time. One time selects the whole shot on screen. A range selects only the source parts inside it. Without `--action` the command only shows the shot. The edit can be any saved film in the project, so a comment such as "use the cloud at 1:12 in the other version" maps to its source.
- Prefer and avoid change future search and shortlist ranking. Tags accept these actions and clear. Reject removes matching peaks and blocks any overlap in a new plan.
- Keep boosts the source range. A keep recorded by shot also requires the entire range in later revisions of that edit.
- Wider expands automatic spherical film framing by 12% within limits. A tracked flat shot checks an extra margin. Reframe flags the shot for review. Manual keys and locked shots stay intact.
- Selection and camera decisions coexist. The latest in each group applies to that exact source interval. Clear removes both groups from the active set for that range. History remains in SQLite. Existing revisions retain their saved plan. Use a new selection or revision to apply changes.

## Music and review

Set credit to the actual on-screen music line, credit_detail to an optional second line, and license to the full metadata comment. Verify the required wording for the selected track. A missing second line stays blank.

Each QA pass recomputes technical measurements. A matching video hash preserves visual review, approval, delivery, notes and listening information. If the bytes change or an old report lacks a verifiable hash, the old report is saved under qa-history and the new review starts pending. Inspect the decoded file and listen before marking those tasks complete.

## Searching snow footage and moving camera views

A turn on firm snow, a steady climb or a panorama can be a highlight even when the skis throw up no snow. Use short English searches such as `wind ripples`, `skinning`, `edge turn` or `ridge reveal`. A camera may show surface texture, tracks and flying snow. Those clues alone cannot establish hardness, depth or snow stability. The search applies its spray and depth bonus only to explicit powder-related requests. Negated clauses such as “no fall is evident” are normally excluded from a positive search. Review candidates in context because wording can still be ambiguous.

For a new general pass, the framing prompt distinguishes a possible elevated pole from a view of uncertain origin. A skier may be visible only in the lower panel. Check that panel before selecting a static horizon. A full, unrestricted general run also checks cached X4 sheets for movement around stationary subjects on snow. To run just the local check on an existing adaptive project and refresh the gallery, use the following commands.

```powershell
& $cut --json recap --project $projectId --refresh-sweeps --query 'camera sweep'
& $cut --json recap --project $projectId --query 'orbit candidate'
```

The local check follows a compact dark foreground region in the downward projection. It looks for a sustained change in relative yaw or a large change in elevation angle across at least three samples. It saves candidate intervals in SQLite independently of the model labels. Search results include a `sweep_candidate` field. Its evidence rows give source milliseconds, world yaw and pitch in degrees. Inspect the actual movement before setting camera keys. A moving person, camera tilt or another object can produce similar geometry. A “height change” is a change in apparent angle. The detector cannot measure altitude, prove a drone was used or distinguish all mounts. A missing sheet, a similar background or a gap between samples can hide a move. This check uses existing images and makes no model calls.

## Film script options for exposed terrain

Use `"wind_filter": true` for a stronger high-pass filter on natural sound. Check that voices still sound clear. The setting preserves the original audio files. A shot with three or more manual `keys` moves in one continuous motion through the intermediate points. It holds still between equal keys and never swings past a key. Use `"linear_shots": ["s06"]` for a constant speed between keys, or `"stepped_shots": ["s06"]` to ease to a stop at each key. Choose the shortest intended path across the yaw boundary and inspect the whole move.

Set `"title_style": "ridge"` and supply three strings in `title` for a small heading, a main line and a subtitle. An optional three-line `end_card` replaces the on-screen music credit. Use it only when the music permits that choice. Keep the actual score information in `credit` and `license`. The title cards use Windows Segoe UI fonts. Without these options, the original title and credit behaviour remains available.


## X4 lens alignment

Ask the editor first, as soon as the import identifies new X4 recordings. Both `index` and pilot `scan` return one `x4_lens_question` with the affected `asset_ids`. The CLI returns JSON without waiting for input. The agent asks in the editor's language, skipping recordings already covered by an explicit answer.

> Did you use bare lenses, lens guards or ND filters on the Insta360 X4 for these recordings? You can also say if the setup varied or you are unsure.

Record the answer in the private project report against the listed IDs. For a mixed batch, ask which recordings used each setup. Leave uncertain recordings marked unknown. A previous shoot's setup and the camera's automatic selection do not confirm what was fitted. If the editor is unsure, use the comparison below before choosing a profile.

For new film scripts on the native video adapter, apply the confirmed `bare`, `guard` or `nd` profile to each matching asset in both formats. Keep unresolved cases on `auto` pending review. Leave earlier revisions intact.

If a horizon doubles or the snow bends in a narrow moving strip, check optics before making large camera moves. Compare the same frames, projection, field of view and direction on the original INSV with `reframe360 recording inspect` and the `--original` option. Try --lens-profile auto, bare and guard. Compare several moving frames per recording, especially where a ridge, pole or backpack crosses the seam. The red overlay in a full-sphere inspection marks the seam. A visible seam crossing alone does not establish a defect.

In a film script, set `"lens_profiles": {"x4-asset-id": "bare"}` using actual asset IDs from the project. Omitted recordings keep `auto`. The native video adapter accepts `auto`, `bare`, `guard` and `nd` for X4 sources. These profiles work with software and hardware encoding. Choose the profile for each recording from the physical setup and comparison frames. A profile applies to both the video preview and final projection, with independent cache entries. Existing analysis sheets and old masters remain unchanged. Review borderline frames in the decoded export. If nearby objects still split because of parallax, change the view, move the cut or use a different section of the recording.
