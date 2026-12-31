-- Connection-local views over the original read-only catalogue. Times are half-open in ms.
CREATE TEMP VIEW archive_projects AS
SELECT r.id project, CASE WHEN roots.body IS NULL THEN 'pilot' ELSE 'library' END mode,
       m.body ->> 'id' manifest, (SELECT count(*) FROM json_each(m.body, '$.assets')) recordings
FROM records r
LEFT JOIN records m ON m.category='manifest' AND m.id=r.id
LEFT JOIN records roots ON roots.category='roots' AND roots.id=r.id
WHERE r.category='source';

CREATE TEMP VIEW archive_sources AS
SELECT m.id project, a.key asset_id, a.value ->> 'sha256' sha256,
       row_number() OVER (PARTITION BY m.id ORDER BY coalesce(a.value ->> 'creation_time',''), a.key) number,
       a.value ->> 'kind' kind, a.value ->> '$.range[0]' start_ms, a.value ->> '$.range[1]' end_ms,
       a.value ->> 'duration_ms' duration_ms, a.value ->> 'creation_time' creation_time,
       a.value ->> 'width' width, a.value ->> 'height' height, a.value ->> 'frame_rate' frame_rate,
       (a.value ->> 'audio') IS NOT NULL has_audio, m.body ->> 'id' manifest
FROM records m, json_each(m.body, '$.assets') a WHERE m.category='manifest';

-- Prefer a zoned recording date. Never compare a naive wall clock to an instant.
CREATE TEMP VIEW archive_camera_clips AS
WITH sources AS (
    SELECT s.*, c.camera_model, c.camera_time,
           CASE WHEN c.content IS NULL THEN s.creation_time ELSE c.creation_time END created,
           coalesce(a.manual_id,a.detected_id) camera_id, a.detected_id,
           CASE WHEN a.manual_id IS NOT NULL THEN 'manual' ELSE u.source END camera_source,
           u.label camera_label
    FROM archive_sources s
    LEFT JOIN recording_metadata c ON c.content=s.sha256
    LEFT JOIN camera_assignments a ON a.content=s.sha256
    LEFT JOIN camera_units u ON u.camera_id=coalesce(a.manual_id,a.detected_id)
), clocks AS (
    SELECT *, substr(coalesce(camera_time,created),1,10) camera_day,
           CASE WHEN substr(camera_time,-6,1) IN ('+','-') THEN camera_time
                WHEN substr(created,-6,1) IN ('+','-') OR substr(created,-1)='Z' THEN created
                ELSE coalesce(camera_time,created) END clock_time
    FROM sources
), corrected AS (
    SELECT s.*, coalesce(d.offset_ms,p.offset_ms,0) offset_ms
    FROM clocks s
    LEFT JOIN camera_clocks d ON d.project=s.project AND d.camera_id=s.camera_id AND d.day=s.camera_day
    LEFT JOIN camera_clocks p ON p.project=s.project AND p.camera_id=s.camera_id AND p.day=''
)
SELECT *, CASE WHEN julianday(clock_time) IS NULL THEN NULL
               WHEN substr(clock_time,-6,1) IN ('+','-') OR substr(clock_time,-1)='Z' THEN 'utc'
               ELSE 'local' END clock_basis,
       CAST(round((julianday(clock_time)-2440587.5)*86400000) AS INTEGER)+offset_ms origin_ms
FROM corrected;

-- A native fix in the requested interval takes priority. GPX time is absolute.
-- Re-evaluate matches after a clock correction or a change to the recording range.
CREATE TEMP VIEW archive_gps_clocks AS
WITH clocks AS (
    SELECT c.*, m.body -> 'gpx' gpx, m.body ->> 'gpx_utc_offset_ms' gpx_offset_ms,
           CASE WHEN c.clock_basis IS NULL THEN 'missing_time'
             -- Prefer a zoned QuickTime date. An MP4 integer clock may be local even when probed as Z.
             WHEN substr(c.camera_time,-6,1) IN ('+','-') THEN 'zoned'
             WHEN c.camera_time IS NULL AND substr(c.created,-6,1) IN ('+','-')
                  AND substr(c.created,-6) NOT IN ('+00:00','-00:00') THEN 'zoned'
             WHEN (m.body ->> 'gpx_utc_offset_ms') IS NOT NULL THEN 'project_offset'
             WHEN c.clock_basis='utc' THEN 'assumed_utc'
             ELSE 'needs_utc_offset' END gpx_clock
    FROM archive_camera_clips c JOIN records m ON m.category='manifest' AND m.id=c.project
    WHERE c.kind='gopro_max' OR json_array_length(m.body,'$.gpx')>0
)
SELECT *, CASE WHEN gpx_clock='project_offset' THEN
           CAST(round((julianday(coalesce(camera_time,created))-2440587.5)*86400000) AS INTEGER)
             +offset_ms-gpx_offset_ms
           WHEN clock_basis='utc' THEN origin_ms END utc_origin
FROM clocks;

CREATE TEMP VIEW archive_gps_matches AS
WITH sources AS (
    SELECT project,asset_id,sha256,start_ms,end_ms,'gopro_max' source,sha256 content,0 shift_ms
    FROM archive_gps_clocks WHERE kind='gopro_max'
    UNION ALL
    SELECT c.project,c.asset_id,c.sha256,c.start_ms,c.end_ms,'gpx',g.value,c.utc_origin
    FROM archive_gps_clocks c,json_each(c.gpx) g WHERE c.utc_origin IS NOT NULL
), matched AS (
    SELECT s.*,p.track,count(*) points,min(p.at_ms)-s.shift_ms first_ms,max(p.at_ms)-s.shift_ms last_ms
    FROM sources s JOIN gps_points p ON p.content=s.content
      AND p.at_ms>=s.start_ms+s.shift_ms AND p.at_ms<s.end_ms+s.shift_ms
    GROUP BY s.project,s.asset_id,s.source,s.content,p.track
), preferred AS (
    SELECT * FROM matched m WHERE source='gopro_max' OR NOT EXISTS (
        SELECT 1 FROM matched n WHERE n.project=m.project AND n.asset_id=m.asset_id AND n.source='gopro_max')
)
SELECT *,count(*) OVER (PARTITION BY project,asset_id) candidates FROM preferred;

CREATE TEMP VIEW archive_gps AS
SELECT m.project,m.asset_id,m.sha256,m.source,m.content track_hash,p.track,p.segment,
       p.at_ms-m.shift_ms t_ms,p.utc_ms,p.latitude,p.longitude,p.altitude_m,
       p.speed_m_s,p.speed_m_s*3.6 speed_kmh,p.speed_3d_m_s,p.fix,p.dop
FROM archive_gps_matches m JOIN gps_points p ON p.content=m.content AND p.track=m.track
 AND p.at_ms>=m.start_ms+m.shift_ms AND p.at_ms<m.end_ms+m.shift_ms
WHERE m.candidates=1;

-- A and B have stable content order. At the same instant, t_B = t_A + lag_ms.
CREATE TEMP VIEW archive_multicam AS
WITH clips AS MATERIALIZED (SELECT * FROM archive_camera_clips),
pairs AS (
    SELECT a.project, a.asset_id asset_a, b.asset_id asset_b, a.camera_id camera_a, b.camera_id camera_b,
           a.start_ms a0, a.end_ms a1, b.start_ms b0, b.end_ms b1,
           CASE WHEN a.clock_basis=b.clock_basis THEN a.origin_ms-b.origin_ms END clock_lag_ms,
           a.offset_ms offset_a_ms, b.offset_ms offset_b_ms,
           coalesce(p.status,'candidate') status, p.method, p.lag_ms measured_ms, p.score
    FROM clips a JOIN clips b ON a.project=b.project AND a.sha256<b.sha256
    LEFT JOIN multicam_pairs p ON p.project=a.project AND p.content_a=a.sha256 AND p.content_b=b.sha256
    WHERE (a.camera_id IS NULL OR b.camera_id IS NULL OR a.camera_id<>b.camera_id)
      AND (p.status IS NOT NULL OR (a.clock_basis=b.clock_basis
           AND a.origin_ms+a.start_ms < b.origin_ms+b.end_ms
           AND b.origin_ms+b.start_ms < a.origin_ms+a.end_ms))
), aligned AS (
    SELECT *, coalesce(measured_ms,clock_lag_ms) lag_ms FROM pairs
), spans AS (
    SELECT *, max(a0,b0-lag_ms) lo, min(a1,b1-lag_ms) hi FROM aligned
)
SELECT project, asset_a, asset_b, camera_a, camera_b, status, coalesce(method,'clock') method, score,
       clock_lag_ms, lag_ms, offset_a_ms, offset_b_ms,
       CASE WHEN hi>lo THEN lo END a_start_ms, CASE WHEN hi>lo THEN hi END a_end_ms,
       CASE WHEN hi>lo THEN lo+lag_ms END b_start_ms, CASE WHEN hi>lo THEN hi+lag_ms END b_end_ms,
       CASE WHEN hi>lo THEN hi-lo ELSE 0 END overlap_ms
FROM spans;

CREATE TEMP VIEW archive_recordings AS
SELECT a.sha256, a.project, a.asset_id, a.kind, a.duration_ms,
       coalesce(c.creation_time,a.creation_time) creation_time, c.camera_time, c.time_source, c.camera_model,
       a.width, a.height, a.frame_rate, a.has_audio, c.latitude IS NOT NULL has_gps,
       c.latitude, c.longitude, c.altitude_m, c.location_source
FROM (SELECT s.*, row_number() OVER (PARTITION BY sha256 ORDER BY end_ms-start_ms DESC, project) rn
      FROM archive_sources s) a
LEFT JOIN recording_metadata c ON c.content=a.sha256 WHERE a.rn=1;

CREATE TEMP VIEW archive_published AS
SELECT r.id project, f.value ->> 'edit' edit, f.value ->> 'revision' revision, f.value ->> 'name' title,
       f.value ->> 'date' date, s.value ->> 'shot_id' shot_id, s.value ->> 'asset_id' asset_id,
       s.value ->> 'sha256' sha256, s.value ->> 'start_ms' start_ms, s.value ->> 'end_ms' end_ms,
       coalesce(s.value ->> 'source_project', r.id) source_project
FROM records r, json_each(r.body) f, json_each(f.value, '$.shots') s
WHERE r.category='published';

CREATE TEMP VIEW archive_moments AS
-- Resolve the latest runs once per recording before filtering by kind.
-- Starting from a common kind can repeatedly expand the whole manifest.
WITH current_runs AS MATERIALIZED (
    SELECT s.project,s.asset_id,s.sha256,s.start_ms,s.end_ms,d.id,d.detector,d.version
    FROM archive_sources s JOIN detections d ON d.content=s.sha256 AND d.id=(
        SELECT max(v.id) FROM detections v
        WHERE v.content=s.sha256 AND v.detector=d.detector AND v.start_ms<=s.start_ms AND v.end_ms>=s.end_ms)
), candidates AS (
    SELECT s.project,s.asset_id,s.sha256,m.kind,m.start_ms,m.end_ms,m.score,m.details,
           s.detector,s.version,s.id run_id,
           row_number() OVER (PARTITION BY s.sha256,m.kind,m.start_ms,m.end_ms
                              ORDER BY s.end_ms-s.start_ms DESC, s.project) rn
    FROM current_runs s JOIN moments m ON m.detection=s.id AND m.start_ms<s.end_ms AND m.end_ms>s.start_ms
)
SELECT project,asset_id,sha256,kind,start_ms,end_ms,score,
       details ->> 'air_s' air_s, details ->> 'landing_g' landing_g, details ->> 'peak_g' peak_g,
       details ->> 'tumble' tumble, details ->> 'pitch_hz' pitch_hz, details ->> 'model_score' model_score,
       details,detector,version,run_id, was_published(sha256,asset_id,start_ms,end_ms) published,
       details ->> 'peak_ms' peak_ms, details ->> 'tilt_deg' tilt_deg, details ->> 'fall_candidate' fall_candidate,
       details ->> 'landing_ms' landing_ms, details ->> 'landing_supported' landing_supported,
       details ->> 'near_fall' near_fall, details ->> 'speech_overlap' speech_overlap,
       details ->> 'jump_supported' jump_supported, details ->> 'fall_support' fall_support,
       details ->> 'speed_trend' speed_trend, details ->> 'speed_delta_kmh' speed_delta_kmh,
       details ->> 'direction' direction, details ->> 'heading_change_deg' heading_change_deg,
       details ->> 'fall_ms' fall_ms, details ->> 'down_pose_ms' down_pose_ms,
       details ->> 'pose_return_ms' pose_return_ms, details ->> 'travel_after_ms' travel_after_ms,
       details ->> 'launch_load_m_s' launch_load_m_s, details ->> 'landing_load_m_s' landing_load_m_s,
       details ->> 'local_dv_kmh' local_dv_kmh, details ->> 'local_dv_error_kmh' local_dv_error_kmh,
       details ->> 'local_dv_ms' local_dv_ms, details ->> 'rapid_braking' rapid_braking,
       details ->> 'stopped_after' stopped_after, details ->> 'stop_ms' stop_ms,
       details ->> 'duration_ms' duration_ms, details ->> 'arc_deg' arc_deg,
       details ->> 'turn_rate_deg_s' turn_rate_deg_s, details ->> 'before_kmh' before_kmh,
       details ->> 'after_kmh' after_kmh, details ->> 'radius_m' radius_m,
       details ->> 'lateral_g' lateral_g, details ->> 'turn_count' turn_count,
       details ->> 'spray_candidate' spray_candidate, details ->> 'spray_count' spray_count,
       details ->> 'brightness_gain' brightness_gain, details ->> 'radius_source' radius_source,
       details ->> 'arc_fit' arc_fit, details ->> 'arc_kmh' arc_kmh
FROM candidates WHERE rn=1;

-- Each trace belongs to one motion run. Project ranges share the original clock.
CREATE TEMP VIEW archive_speed AS
SELECT s.project,s.asset_id,s.sha256,d.id run_id,d.version,d.input,
       v.value ->> 't_ms' t_ms,v.value ->> 'imu_kmh' imu_kmh,
       v.value ->> 'status' status,v.value ->> 'flow_per_s' flow_per_s,
       v.value ->> 'imu_error_kmh' imu_error_kmh,v.value ->> 'delta_1s_kmh' delta_1s_kmh,
       v.value ->> 'delta_3s_kmh' delta_3s_kmh,v.value ->> 'heading_change_deg' heading_change_deg,
       v.value ->> 'flow_supported' flow_supported, v.value ->> 'clearance_rate' clearance_rate,
       v.value ->> 'height_ratio' height_ratio, v.value ->> 'heave_m' heave_m,
       v.value ->> 'lift_supported' lift_supported, v.value ->> 'height_uncertain' height_uncertain,
       v.value ->> 'apparent_slope_deg' apparent_slope_deg,
       v.value ->> 'phase' phase, v.value ->> 'horizontal_g' horizontal_g,
       v.value ->> 'contrast_drop' contrast_drop, v.value ->> 'brightness_gain' brightness_gain,
       v.value ->> 'lever_kmh' lever_kmh, v.value ->> 'lever_gain' lever_gain,
       v.value ->> 'partial_contrast_drop' partial_contrast_drop
FROM archive_sources s JOIN detections d ON d.id=(
    SELECT max(r.id) FROM detections r WHERE r.content=s.sha256 AND r.detector='motion'
    AND r.start_ms<=s.start_ms AND r.end_ms>=s.end_ms)
JOIN records t ON t.category='speed' AND t.id=CAST(d.id AS TEXT),json_each(t.body) v
WHERE v.value ->> 't_ms' >= s.start_ms AND v.value ->> 't_ms' < s.end_ms;

CREATE TEMP VIEW archive_speech AS
WITH segments AS (
    SELECT a.project,a.asset_id,a.sha256,j.value ->> 'start_ms' start_ms,j.value ->> 'end_ms' end_ms,
           k.kind,coalesce(j.value ->> 'text', j.value ->> 'label') text,
           j.value ->> 'language' language, j.value ->> 'confidence' confidence,
           a.end_ms-a.start_ms span
    FROM archive_sources a
    JOIN records r ON r.category='audio_result' AND r.id=sound_key(a.sha256,a.start_ms,a.end_ms)
    CROSS JOIN (SELECT 'speech' kind UNION ALL SELECT 'events') k
    CROSS JOIN json_each(r.body,'$.'||k.kind) j
)
SELECT project,asset_id,sha256,start_ms,end_ms,kind,text,language,confidence,
       was_published(sha256,asset_id,start_ms,end_ms) published
FROM (SELECT *, row_number() OVER (PARTITION BY sha256,start_ms,end_ms,kind,text ORDER BY span DESC,project) rn
      FROM segments) WHERE rn=1;

CREATE TEMP VIEW archive_observations AS
SELECT project,asset_id,sha256,time_ms, item ->> 'activity' activity, item ->> 'mount' mount,
       item ->> 'setting' setting,item ->> 'subject' subject,coalesce(item ->> 'cue',item ->> 'evidence') cue,
       coalesce(item ->> 'tags','[]') tags,coalesce(item ->> 'view',item ->> 'best_view') view,
       coalesce(item ->> 'value',item ->> 'interest') value,item ->> 'confidence' confidence,
       item ->> 'spray' spray,item ->> 'depth' depth,analysis, item ->> 'observed_mount' observed_mount,
       was_published(sha256,asset_id,time_ms,time_ms+1) published
FROM (
    SELECT a.project,a.asset_id,a.sha256,j.value ->> 't' time_ms,j.value ->> 'analysis' analysis,j.value item,
           row_number() OVER (PARTITION BY a.sha256,j.value ->> 't',j.value ->> 'analysis'
                              ORDER BY a.end_ms-a.start_ms DESC,a.project,j.key) rn
    FROM archive_sources a CROSS JOIN json_each(visual_samples(a.project,a.asset_id)) j
    WHERE j.value ->> 't' >= a.start_ms AND j.value ->> 't' < a.end_ms
) WHERE rn=1;

CREATE TEMP VIEW archive_feedback AS
SELECT r.id project,j.value ->> 'id' decision,j.value ->> 'action' action,j.value ->> 'asset_id' asset_id,
       j.value ->> 'start_ms' start_ms,j.value ->> 'end_ms' end_ms,j.value ->> 'tag' tag,
       j.value ->> 'note' note,j.value ->> 'edit' edit,j.value ->> 'revision' revision,j.value ->> 'shot' shot_id
FROM records r CROSS JOIN json_each(active_feedback(r.id)) j WHERE r.category='feedback';
