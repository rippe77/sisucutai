-- Longest estimated jumps without a known publication overlap.
SELECT project, asset_id, start_ms, end_ms, air_s, landing_g
FROM archive_moments
WHERE kind = 'jump' AND published = 0
ORDER BY air_s DESC, landing_g DESC, asset_id, start_ms
LIMIT 10;
