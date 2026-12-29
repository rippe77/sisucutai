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
.\scripts\setup.ps1
.\scripts\upgrade.ps1
```

Use `.\scripts\upgrade.ps1 -Config D:\video-work\settings.local.toml` for a particular workspace, or run `sisucutai --config PATH --json upgrade`. Run the upgrade before normal editing commands to get a snapshot of the previous schema. New catalogues already have the current tables.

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
| `archive_moments` | `project, asset_id, sha256, kind, start_ms, end_ms, score, air_s, landing_g, peak_g, tumble, pitch_hz, model_score, details, detector, version, run_id, published`. The latest detector run covering each source range. Identical hits collapse across projects. Compare scores within one kind. `details` contains other measurements and evidence as JSON. |
| `archive_observations` | `project, asset_id, sha256, time_ms, activity, mount, setting, subject, cue, tags, view, value, confidence, spray, depth, analysis, published`. One sample per source time and analysis mode (adaptive, legacy, dense or pilot). Tags are a JSON array. Adaptive observations include saved corrections. |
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

## Storage

The [base schema](../src/sisucutai/core.py) contains `records(category, id, body)` for JSON documents, `detections` and `moments` for versioned detector output and the job tables. [Schema versions 3 and 4](../src/sisucutai/capture.py) add `recording_metadata` keyed by content, `camera_units` for local IDs, `camera_assignments` for detected and manual links, `camera_clocks` for project and day offsets and `multicam_pairs` for decisions keyed by project and two ordered content hashes. Upgrading from version 3 keeps existing timestamps and locations. New connections discover clock overlaps directly from the current source ranges. Only saved decisions and measurements occupy pair rows.

The raw tables include history. Prefer the views above for current project searches. To inspect the installed schema use `SELECT name, sql FROM sqlite_master WHERE type='table'` or query `sqlite_temp_master` for the connection's views.
