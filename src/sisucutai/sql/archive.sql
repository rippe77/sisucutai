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
WITH candidates AS (
    SELECT s.project,s.asset_id,s.sha256,m.kind,m.start_ms,m.end_ms,m.score,m.details,
           d.detector,d.version,d.id run_id,
           row_number() OVER (PARTITION BY s.sha256,m.kind,m.start_ms,m.end_ms
                              ORDER BY s.end_ms-s.start_ms DESC, s.project) rn
    FROM archive_sources s
    JOIN detections d ON d.content=s.sha256 AND d.id=(
        SELECT max(v.id) FROM detections v
        WHERE v.content=s.sha256 AND v.detector=d.detector AND v.start_ms<=s.start_ms AND v.end_ms>=s.end_ms)
    JOIN moments m ON m.detection=d.id AND m.start_ms<s.end_ms AND m.end_ms>s.start_ms
)
SELECT project,asset_id,sha256,kind,start_ms,end_ms,score,
       details ->> 'air_s' air_s, details ->> 'landing_g' landing_g, details ->> 'peak_g' peak_g,
       details ->> 'tumble' tumble, details ->> 'pitch_hz' pitch_hz, details ->> 'model_score' model_score,
       details,detector,version,run_id, was_published(sha256,asset_id,start_ms,end_ms) published
FROM candidates WHERE rn=1;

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
       item ->> 'spray' spray,item ->> 'depth' depth,analysis,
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
