-- Model usage with token breakdown
-- Usage: siftd report model-usage --var limit=20
--
-- The rollup holds cache-inclusive input. Its token columns default to zero,
-- so consult the nullable response fields for per-direction coverage.
WITH measured AS (
    SELECT model_id, COUNT(input_tokens) AS inputs, COUNT(output_tokens) AS outputs
    FROM event_response
    GROUP BY model_id
)
SELECT
    m.raw_name AS model,
    SUM(u.response_count) AS responses,
    CASE WHEN measured.inputs > 0 OR SUM(u.input_tokens) > 0
         THEN ROUND(SUM(u.input_tokens) / 1000000.0, 2) END AS input_mtok,
    CASE WHEN measured.outputs > 0
         THEN ROUND(SUM(u.output_tokens) / 1000000.0, 2) END AS output_mtok,
    ROUND((SUM(u.input_tokens) + SUM(u.output_tokens)) / 1000000.0, 2) AS total_mtok
FROM usage_by_conv_model u
JOIN models m ON m.id = u.model_id
JOIN measured ON measured.model_id = m.id
GROUP BY m.id
ORDER BY total_mtok DESC
LIMIT $limit
