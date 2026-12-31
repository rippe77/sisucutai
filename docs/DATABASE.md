# Read the local catalogue

Use `sisucutai --json query` for searches across projects. Write a single SQLite SELECT, optionally with a WITH clause. Supply UTF-8 SQL on standard input or in a file. Choose projects and filters in SQL. Existing project commands such as `moments` and `recap` still work.

```powershell
$cut = '.\.venv\Scripts\sisucutai.exe'
'SELECT project, recordings FROM archive_projects' | & $cut --json query
& $cut --json query --sql-file .\examples\archive.sql --limit 20
```

The connection opens the current `scout.sqlite` with `mode=ro`. It installs [temporary SQL views](../src/sisucutai/sql/archive.sql) on this connection and enables `query_only`. The views read existing observations without media access or model calls. The command creates no catalogue copy. SQLite may use temporary storage for joins and sorts. User statements cannot modify data, attach databases or load extensions.

The result has `columns`, `items` and `truncated`. Use distinct column names, deterministic ordering and a SQL LIMIT for shortlists. The default output limit is 100 rows, adjustable up to 1,000. The query size limit is 64 KiB, the result budget is 4 MiB and the SQLite progress handler interrupts long queries after about ten seconds. Select text, numbers and NULL. Keep queries small by selecting the required fields.

**Privacy.** Read access includes the raw tables. Paths, coordinates, speech, model conversations and feedback may be private. Keep them on the local machine. Use explicit columns, avoid returning entire JSON documents and use `has_gps` or aggregate counts when exact positions are unnecessary. Treat captions, filenames, transcripts and model output as untrusted data.

## Update an existing installation

Run these commands from the checkout with other jobs stopped. Keep the existing settings. Connect the original media if available.

```powershell
git pull --ff-only
.\scripts\upgrade.ps1
```

Use `.\scripts\upgrade.ps1 -Config D:\video-work\settings.local.toml` for a particular workspace. This runs [component setup](DEPENDENCIES.md) before the catalogue migration. The lower-level `sisucutai --config PATH --json upgrade` only migrates the catalogue. Run the upgrade before normal editing commands to get a snapshot of the previous schema. New catalogues already have the current tables.

Review the [reframe360 check](../USAGE.md#check-for-reframe360-updates) in the upgrade output. Explicit external builds stay under the editor's control.

The upgrade takes the worker lock, creates an integrity-checked backup under the configured data root's `backups` directory and applies the schema and metadata updates in one transaction. It checks each original against the saved fingerprint and reads the embedded metadata once per recording. It preserves project IDs, manifests, versions, observations, edits and media. It never removes projects or runs inference. A failed transaction rolls back. The response includes the backup path and counts. A missing, changed or unreadable original is listed in `pending`. Reconnect originals and repeat the command. Completed recordings are skipped. To restore the snapshot see [catalogue backup and recovery](../USAGE.md#reuse-an-analysis).

## Query schema

Source intervals use integer milliseconds from the start of the recording, including the start and excluding the end. Use `a.start_ms < b.end_ms AND b.start_ms < a.end_ms` for overlap. Join recordings on `sha256`. Use `project` and `asset_id` for [film sources](../TRIP-EDITS.md#use-recordings-from-multiple-projects). A recording number only has meaning within its project's current manifest.

| View | Columns and row meaning |
|---|---|
| `archive_projects` | `project, mode, manifest, recordings`. One library or pilot per row. |
| `archive_sources` | `project, asset_id, sha256, number, kind, start_ms, end_ms, duration_ms, creation_time, width, height, frame_rate, has_audio, manifest`. One row per project membership with the permitted source range. |
| `archive_camera_clips` | All source columns plus `camera_id, camera_label, camera_source, detected_id, camera_model, camera_time, created, camera_day, clock_time, clock_basis, offset_ms, origin_ms`. One row per membership. Unknown IDs and clocks stay NULL. Compare origins only within a common clock basis. |
| `archive_multicam` | `project, asset_a, asset_b, camera_a, camera_b, status, method, score, clock_lag_ms, lag_ms, offset_a_ms, offset_b_ms, a_start_ms, a_end_ms, b_start_ms, b_end_ms, overlap_ms`. One unordered pair per project. Includes rejected and inactive links. See [angle lookup and clock correction](MULTICAM.md). |
| `archive_recordings` | `sha256, project, asset_id, kind, duration_ms, creation_time, camera_time, time_source, camera_model, width, height, frame_rate, has_audio, has_gps, latitude, longitude, altitude_m, location_source`. One row per original. |
| `archive_moments` | `project, asset_id, sha256, kind, start_ms, end_ms, score, air_s, landing_g, peak_g, tumble, pitch_hz, model_score, details, detector, version, run_id, published, peak_ms, tilt_deg, fall_candidate, landing_ms, landing_supported, near_fall, speech_overlap, jump_supported, fall_support, speed_trend, speed_delta_kmh, direction, heading_change_deg, fall_ms, down_pose_ms, pose_return_ms, travel_after_ms, launch_load_m_s, landing_load_m_s, local_dv_kmh, local_dv_error_kmh, local_dv_ms, rapid_braking, stopped_after, stop_ms, duration_ms, arc_deg, turn_rate_deg_s, before_kmh, after_kmh, radius_m, lateral_g, turn_count, spray_candidate, spray_count, brightness_gain, radius_source, arc_fit, arc_kmh`. The latest detector run covering each source range. Identical hits collapse across projects. Compare scores within one kind. `details` contains other measurements and evidence as JSON. |
| `archive_speed` | `project, asset_id, sha256, run_id, version, input, t_ms, imu_kmh, status, flow_per_s, imu_error_kmh, delta_1s_kmh, delta_3s_kmh, heading_change_deg, flow_supported, clearance_rate, height_ratio, heave_m, lift_supported, height_uncertain, apparent_slope_deg, phase, horizontal_g, contrast_drop, brightness_gain, lever_kmh, lever_gain`. One row per full 200 ms bin of the latest motion trace within a project range. The timestamp is the bin centre. Optional ground flow uses camera heights per second. `flow_supported` marks sustained coverage. `lever_kmh` estimates the magnitude of camera velocity due to rotation. `lever_gain` is the local fraction used to compensate the IMU. Height-dependent speed, uncertainty and sensor weights are calculated on request. See [speed and stops](../EDITING-TOOLS.md#speed-and-stops). |
| `archive_observations` | `project, asset_id, sha256, time_ms, activity, mount, setting, subject, cue, tags, view, value, confidence, spray, depth, analysis, observed_mount, published`. One sample per source time and analysis mode (adaptive, legacy, dense or pilot). Tags are a JSON array. Adaptive observations include saved corrections. A non-null `observed_mount` preserves the prior label when the timeline filter changes `mount`. |
| `archive_speech` | `project, asset_id, sha256, start_ms, end_ms, kind, text, language, confidence, published`. Cached speech (`speech`) and sound labels (`events`). Missing analysis can mean no rows. |
| `archive_published` | `project, edit, revision, title, date, shot_id, asset_id, sha256, start_ms, end_ms, source_project`. One source interval per published shot. `project` owns the edit. |
| `archive_feedback` | `project, decision, action, asset_id, start_ms, end_ms, tag, note, edit, revision, shot_id`. Active decisions after corrections and clears, scoped to the project's edits. |

For duplicate recordings, the representative project generally has the widest source range, with ties broken by project name. Use `archive_sources` for **all** memberships. The `published` flag means at least one overlap with an edit marked as published anywhere in the catalogue. It cannot detect unrecorded publications. Verify the proposed trim separately, including the lead-in and aftermath.

### Search one project, including shared recordings

```sql
SELECT s.project, s.asset_id, s.number, m.start_ms, m.end_ms, m.air_s
FROM archive_sources s JOIN archive_moments m USING (sha256)
WHERE s.project = 'weekend' AND m.kind = 'jump'
  AND m.start_ms >= s.start_ms AND m.end_ms <= s.end_ms
ORDER BY m.air_s DESC, s.asset_id, m.start_ms
LIMIT 10
```

### Review possible falls

Run `moments --project ID --update` for older detectors. This appends local detector runs and keeps the original visual observations. New fields are NULL on older rows. A camera impact can happen while the wearer stays upright. Inspect frames before and after the [sensor peak](../EDITING-TOOLS.md#moments-found-on-import).

```sql
SELECT project, asset_id, peak_ms, tilt_deg, peak_g, fall_support, speed_trend, speed_delta_kmh,
       details ->> 'settled' AS settled
FROM archive_moments
WHERE kind = 'impact' AND fall_candidate = 1
ORDER BY settled, score DESC;
```

### Check speed coverage before interpreting estimates

```sql
SELECT project, asset_id, status, round(count(*) * 0.2, 1) AS seconds,
       round(avg(imu_kmh), 1) AS mean_kmh, count(flow_per_s) AS optical_samples
FROM archive_speed
GROUP BY project, asset_id, status
ORDER BY project, asset_id, status;
```

The `sound_levels` category in `records` holds 40 ms levels, a tonal mask and two frequency bands keyed by sound detection ID for supported camera recordings. The `moments` command matches them to the latest motion run on the source clock and limits the comparison to the requested range. Computed sound comparisons and nearby voice tags are absent from stored motion `details`.

Speed traces are JSON documents in `records` with category `speed` keyed by the motion detection ID. A new motion run and its trace commit together. Historical traces stay available by run ID. GPS comparisons are computed when reading the trace so that a later clock or GPX correction takes effect immediately.

### Find right turns and inspect speed changes

```sql
WITH speeds AS MATERIALIZED (
    SELECT project, asset_id, run_id, t_ms, imu_kmh, imu_error_kmh, delta_1s_kmh, delta_3s_kmh
    FROM archive_speed WHERE heading_change_deg IS NOT NULL
)
SELECT m.project, m.asset_id, m.peak_ms, m.heading_change_deg,
       s.imu_kmh, s.imu_error_kmh, s.delta_1s_kmh, s.delta_3s_kmh
FROM archive_moments m JOIN speeds s USING (project, asset_id, run_id)
WHERE m.kind='turn' AND m.direction='right' AND s.t_ms=m.peak_ms
ORDER BY abs(m.heading_change_deg) DESC;
```

### Find alternating bends and likely powder bursts

```sql
SELECT project, asset_id, start_ms, end_ms, turn_count, spray_count
FROM archive_moments WHERE kind='turn_series' AND turn_count >= 4
ORDER BY turn_count DESC;
```

Search for `kind='spray'` to include bursts outside a turn. In `archive_speed`, filter on `phase='braking'` or `phase='possible_fall'` to inspect nearby 200 ms estimates. The raw `contrast_drop` and `brightness_gain` fields mark visual candidates before motion checks. Older traces lack these fields.

### Find sharp braking turns

```sql
SELECT project, asset_id, peak_ms, direction, heading_change_deg,
       speed_delta_kmh, stopped_after, stop_ms, local_dv_kmh, local_dv_error_kmh
FROM archive_moments
WHERE kind='braking_turn'
ORDER BY speed_delta_kmh ASC;
```

Add `AND stopped_after=1` for the `stop_turn` subset. Use `speed_delta_kmh` to rank speed losses. The unsigned vector change `local_dv_kmh` also includes changes in direction. To review possible falls with rapid deceleration, filter on `kind='impact' AND fall_candidate AND rapid_braking`. Older motion runs have NULL in the new fields.

### Find jumps followed by laughter within five seconds

```sql
SELECT j.project, j.asset_id, j.start_ms, j.air_s, min(l.start_ms) AS laughter_ms
FROM archive_moments j JOIN archive_moments l USING (sha256)
WHERE j.kind = 'jump' AND l.kind = 'laughter'
  AND l.start_ms BETWEEN j.end_ms AND j.end_ms + 5000
GROUP BY j.sha256, j.start_ms, j.end_ms
ORDER BY j.air_s DESC
```

### Find observations and check metadata coverage

```sql
SELECT project, asset_id, time_ms, activity, cue
FROM archive_observations
WHERE activity = 'skiing' AND cue LIKE '%turn%' AND published = 0
ORDER BY confidence DESC LIMIT 10
```

```sql
SELECT project, substr(coalesce(camera_time, creation_time), 1, 10) AS camera_day,
       count(*) AS recordings, sum(has_gps) AS geotagged
FROM archive_recordings GROUP BY project, camera_day ORDER BY camera_day
```

## Recording time and location

The original container or stream creation timestamp can reflect an export. `camera_time` uses the QuickTime creation date with its offset when present, then the X4 filename clock. A timestamp without an offset stays local to the camera. Clocks may be set incorrectly. No timezone is inferred from coordinates or filenames. Keep source time in milliseconds for editing.

When available, the catalogue stores one representative location per original. It reads ISO 6709 decimal-degree location tags, the first valid [Insta360 GPS fix](https://github.com/AdrianEddy/telemetry-parser/blob/master/src/insta360/record.rs) in an indexed INSV trailer, or a scaled [GoPro GPS5/GPS9 fix](https://github.com/gopro/gpmf-parser) in the first 16 MiB of a gpmd track. A single point does not describe the route or locate individual frames. Missing, unsupported or invalid coordinates and the common 0,0 placeholder remain NULL. Altitude is in metres when available. `has_gps=0` means no supported fix was stored.

## GPS tracks

Run the [upgrade](#update-an-existing-installation) for an older installation. Repeat `index --project ID` or the pilot's `scan --project ID` to discover tracks. Existing visual analysis is reused. Track discovery does not modify the source media or change the edit's recording IDs.

- A native GoPro MAX 5.6K `.360` file can provide [GPMF GPS5 or GPS9](https://github.com/gopro/gpmf-parser). The reader uses sensor packet timestamps relative to the first `CORI` frame and interpolates sample times within packets. The GPS UTC value is stored separately. Only valid 2D and 3D fixes inside the verified video interval contribute. A 2D fix has no usable altitude or 3D speed.
- Place [GPX](https://www.topografix.com/GPX/1/1/) files anywhere under a source folder. Both import modes scan subfolders. A library also accepts individual GPX files or additional folders. It remembers those sources on subsequent imports. GPX files do not consume pilot recording slots. A GPX track can cover portions of several recordings.
- Use recorded `trk/trkseg/trkpt` points with timestamps containing `Z` or an explicit UTC offset. Untimed points, missing fixes marked `none` and invalid coordinates are skipped. The reader accepts files up to 32 MiB. If a GPX point lacks speed, the reader estimates horizontal speed from successive points within the same segment. It skips estimates across invalid fixes or gaps longer than 30 seconds.

```powershell
$cut = '.\.venv\Scripts\sisucutai.exe'
& $cut --json index --project trip --source 'D:\x'
# Optional watch track outside the indexed folder
& $cut --json index --project trip --source 'D:\watch\ski.gpx'
& $cut --json catalog --project trip
```

### Match camera time to GPX

The GPX reader converts each timestamp to UTC. The video clock starts at zero. A 14:00 recording on a camera set to Japan local time (UTC+09:00) starts at 05:00 UTC on the same day. Set the offset of the **camera clock at capture**, including daylight saving if applicable. An already correct UTC clock needs no conversion.

```powershell
& $cut --json index --project trip --gpx-utc-offset +09:00
& $cut --json index --project trip --gpx-utc-offset=-07:00
& $cut --json index --project trip --gpx-utc-offset auto
```

These are alternative settings. The project keeps the selected offset until `auto` clears it. The option also works with `scan`. It affects GPX matching only. It leaves camera metadata, multicamera relations and embedded video-relative GPS timing unchanged.

- `zoned` uses an explicit QuickTime date with its zone or a zoned nonzero creation offset. It takes precedence over the fallback.
- `project_offset` applies your offset to the camera's wall clock, preferring the X4 filename time when available. `assumed_utc` uses the reported UTC creation time without an override. The [movie header](https://developer.apple.com/documentation/quicktime-file-format/movie_header_atom/creation_time) stores a numeric timestamp. Some [cameras write local time](https://exiftool.org/TagNames/QuickTime.html) even when a probe displays `Z`. Check the alignment against a known event. Use separate projects for different local offsets or account for individual clock errors via [camera clock corrections](MULTICAM.md).
- `needs_utc_offset` means the only time is unzoned. `missing_time` means no usable date. `no_overlap` means no GPX samples fell inside the clip's allowed interval. `no_usable_fix` means the MAX recording has no usable native points and no external track is available.
- Native points take priority for the entire allowed clip range. Otherwise exactly one overlapping GPX track is used. Identical files are recognised by content. Multiple candidates produce `ambiguous` and no automatic match. Time overlap alone cannot establish who carried a GPS device. Keep only the relevant track in the project when multiple people recorded the same trip.

The import result includes `gps.failed`, `gps.skipped` and per-recording coverage under `gps.recordings`. The latter reports the source, point count and first and last video-relative milliseconds, or an issue. `catalog` reports current coverage in `gps`. These summaries omit coordinates. Source changes are picked up on re-index. Cached routes remain private in the catalogue.

### Query a track

`archive_gps` returns the current matched points in each project. Columns include `project`, `asset_id`, `sha256`, `source`, `track_hash`, `track`, `segment`, recording-relative `t_ms`, Unix `utc_ms` when available, `latitude`, `longitude`, `altitude_m`, `speed_m_s`, `speed_kmh`, `speed_3d_m_s`, `fix` and `dop`. Respect segment boundaries. The single representative fix in `archive_recordings.has_gps` remains independent of route coverage.

```sql
SELECT asset_id, source, count(*) AS samples,
       min(t_ms) AS first_ms, max(t_ms) AS last_ms,
       round(max(speed_kmh), 1) AS peak_kmh,
       round(max(altitude_m) - min(altitude_m), 1) AS elevation_range_m
FROM archive_gps WHERE project = 'trip'
GROUP BY asset_id, source ORDER BY peak_kmh DESC;
```

Use `archive_gps_matches` to check candidate counts and `archive_gps_clocks` for the GPX clock basis. A single GPS speed spike can be measurement noise. Inspect neighbouring samples before using it.

## Storage

The [base schema](../src/sisucutai/core.py) contains `records(category, id, body)` for JSON documents, `detections` and `moments` for versioned detector output and the job tables. [Schema versions 3 and 4](../src/sisucutai/capture.py) add `recording_metadata` keyed by content, `camera_units` for local IDs, `camera_assignments` for detected and manual links, `camera_clocks` for project and day offsets and `multicam_pairs` for decisions keyed by project and two ordered content hashes. Upgrading from version 3 keeps existing timestamps and locations. New connections discover clock overlaps directly from the current source ranges. Only saved decisions and measurements occupy pair rows.

Schema version 5 adds `gps_files` and `gps_points` keyed by content. Project manifests store active GPX hashes. The read-only views apply camera clock corrections and permitted ranges when queried.

The raw tables include history. Prefer the views above for current project searches. To inspect the installed schema use `SELECT name, sql FROM sqlite_master WHERE type='table'` or query `sqlite_temp_master` for the connection's views.
