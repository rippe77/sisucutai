# Match recordings from different cameras

Index both cameras in the same project, using multiple source roots if necessary. For an older catalogue, [run the upgrade](DATABASE.md#update-an-existing-installation) with the originals connected. The default listing needs no media access. It returns camera counts, active clock corrections and up to 100 pairs ordered by overlap. Use [SQL](DATABASE.md) for more.

```powershell
$cut = '.\.venv\Scripts\sisucutai.exe'
& $cut --json multicam --project trip
```

## Identify the hardware

A `camera_id` represents one physical device across the local catalogue. The camera can move between people, mounts and positions. The wearer may look behind at the following skier, then turn to face the trail. Use time-specific observations for these details.

SisuCutAI reads the [Insta360 serial field](https://github.com/AdrianEddy/telemetry-parser/blob/master/src/insta360/extra_info.rs) in an X4 trailer or [GoPro CASN](https://github.com/gopro/gpmf-parser#dvid-1-global-settings) in the MP4 global GPMF header. The catalogue assigns an opaque ID and keeps a vendor-specific hash for subsequent imports. Keep these local. A model, filename or GoPro stream ID cannot distinguish two identical units. Other cameras and exports with stripped tags can have an unknown ID. This feature does not change which video formats the editor can decode.

Use the actual project and asset IDs in place of the examples below. Choose an existing ID or create one for an unrecognised camera. Manual assignments follow the original content across projects and survive re-indexing. Clearing one restores its detected ID, if any. Labels are optional and shared across the catalogue.

```sql
SELECT asset_id, camera_id, camera_label, camera_model, camera_source, camera_day
FROM archive_camera_clips WHERE project='trip' ORDER BY number;
```

```powershell
& $cut --json multicam --project trip --action assign --asset clipA --asset clipC --camera blue
& $cut --json multicam --project trip --action label --camera blue --label "Blue housing"
& $cut --json multicam --project trip --action assign --asset clipC --clear
```

## Check a pair

Any positive intersection of the permitted recording intervals counts, including partial overlaps. The same content and two recordings from one known device are excluded. Unknown cameras can appear as candidates. An explicit pair can be matched even if timestamps are missing or days apart.

```powershell
& $cut --json multicam --project trip --pair clipA clipB
& $cut --json multicam --project trip --action sync --pair clipA clipB
& $cut --json multicam --project trip --action confirm --pair clipA clipB
```

| Status | Meaning |
|---|---|
| `candidate` | Corrected clocks overlap. No decision has been recorded. |
| `proposed` | The soundtracks have a distinct match. Check that the event is the same. |
| `confirmed` | The editor recognises the same event. Check the alignment method separately. |
| `rejected` | The pair stays out of normal suggestions even when clocks change. |

Only `sync` reads audio. It compares original sound locally, normalises correlation over each possible overlap and checks agreement in separate windows. `score` measures signal correlation. A weak, ambiguous or very short match leaves the prior state unchanged. Allow more than three seconds of shared audio. For recordings over five minutes it searches a five-minute window around the estimated overlap midpoint. Supply approximate source times with `--at-ms A_MS B_MS` to centre that search yourself. For shorter recordings it searches the full permitted ranges.

Wind, different microphone positions, clock drift or shared music can obscure or imitate a match. Check real movement near the proposed cut. The model uses a constant time shift. It does not stretch media, remove drift or promise frame accuracy.

When a visible event occurs at 12.5 seconds in A and 3.2 seconds in B, enter both source times in milliseconds. This also works without sound or matching dates.

```powershell
& $cut --json multicam --project trip --action confirm --pair clipA clipB --at-ms 12500 3200
```

The pair now has `method=manual` and `lag_ms=-9300`. Add the lag to a source time in A to locate the same instant in B. Reversing the CLI pair reverses the sign. Use only the half-open ranges in the result. A plain confirmation keeps the current method. With `method=clock`, the timing is approximate and follows any clock corrections. Measured audio and manual alignments remain fixed. A saved pair with zero overlap is inactive.

To dismiss a false match, use `reject`. To forget a decision or alignment and allow fresh suggestions, use `reset`. Reset a rejection before relinking the pair and a manual alignment before replacing it with sound.

```powershell
& $cut --json multicam --project trip --action reject --pair clipA clipB
& $cut --json multicam --project trip --action reset --pair clipA clipB
```

## Correct a camera clock

A timestamp with a timezone is preferred. Otherwise local clocks are compared with other local clocks only. A container date may describe export time. No timezone is inferred from location. `camera_day` is the recorded date before correction, using the camera wall date when available.

When a confirmed audio or manual pair has comparable clocks and B has a known camera, the pair response includes `suggested_offset_b_ms`. This is the total correction to set on B if A is trusted. Review several matches when possible. Apply a correction only with the editor's agreement. A camera 4.2 seconds fast needs −4200 ms.

```powershell
& $cut --json multicam --project trip --action clock --camera blue --day 2026-02-01 --offset-ms -4200
& $cut --json multicam --project trip --action clock --camera blue --day 2026-02-01 --clear
```

Omit `--day` for the whole project. A day override replaces the project value. Clearing the override restores the project value. The original dates, source clocks and previous edits stay untouched.

## Find another view at a cut

This query looks up the matching time at 12.5 seconds in either column. SQL uses stable content order. Include the project filter and check both directions.

```sql
WITH target(id, t) AS (VALUES ('clipA',12500))
SELECT CASE WHEN asset_a=id THEN asset_b ELSE asset_a END AS other_asset,
       CASE WHEN asset_a=id THEN t+lag_ms ELSE t-lag_ms END AS other_ms,
       method, score
FROM archive_multicam, target
WHERE project='trip' AND status='confirmed' AND method IN ('manual','audio')
  AND ((asset_a=id AND t>=a_start_ms AND t<a_end_ms)
    OR (asset_b=id AND t>=b_start_ms AND t<b_end_ms));
```

Compare the two views, subject visibility and direction at that instant. Use a second shot only when it improves the sequence. Keep one continuous action unless a replay is intentional. Select the source and trim explicitly in the [film script](../TRIP-EDITS.md). No pair adds an angle, changes sound or inserts a cut automatically.
