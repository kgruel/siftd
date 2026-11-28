-- Model usage with token breakdown
-- Usage: siftd report model-usage --var limit=20
--
-- Ingest commits each source before rebuilding usage_by_conv_model. Read the
-- live events so an interrupted batch still appears. The input calculation
-- follows storage/sql_helpers.py's true_input_sql and keeps missing counts NULL.
-- Model attribution follows usage_model_id_sql. A mixed aggregate has no single billed model.
WITH cache AS (
    SELECT target_id,
           MAX(CASE WHEN key = 'cache_read_input_tokens' THEN CAST(value AS INTEGER) END) AS reads,
           MAX(CASE WHEN key = 'cache_creation_input_tokens' THEN CAST(value AS INTEGER) END) AS writes
    FROM attributes
    WHERE target_kind = 'response' AND key IN ('cache_read_input_tokens', 'cache_creation_input_tokens')
    GROUP BY target_id
), responses AS (
    SELECT e.conversation_id, CASE WHEN billing.target_id IS NULL THEN er.model_id ELSE billed.id END AS model_id,
           er.output_tokens, cache.reads, cache.writes,
           CASE WHEN cache.reads > 0 OR cache.writes > 0 THEN
               COALESCE(er.input_tokens, 0) + COALESCE(cache.writes, 0)
               + CASE WHEN h.source = 'anthropic' OR h.name = 'opencode'
                           OR COALESCE(er.input_tokens, 0) < cache.reads
                      THEN COALESCE(cache.reads, 0) ELSE 0 END
           ELSE er.input_tokens END AS input_tokens
    FROM events e
    JOIN event_response er ON er.event_id = e.id
    JOIN conversations c ON c.id = e.conversation_id
    JOIN harnesses h ON h.id = c.harness_id
    LEFT JOIN cache ON cache.target_id = e.id
    LEFT JOIN attributes billing ON billing.target_kind = 'response' AND billing.target_id = e.id
                                AND billing.key = 'usage.billed_model' AND billing.scope = 'provider'
    LEFT JOIN models billed ON billed.raw_name = billing.value
    WHERE e.kind = 'response' AND e.id NOT IN (
        SELECT target_id FROM attributes
        WHERE key IN ('usage.unallocated_model_totals', 'usage.covered_by_session') AND target_kind = 'response' AND scope = 'provider'
    )
), facts AS (
    SELECT conversation_id, model_id, input_tokens, output_tokens, reads, writes, 1 AS response_count FROM responses
    UNION ALL
    SELECT conversation_id, model_id, NULL, NULL, NULL, NULL, 0 FROM conversation_model_usage
), usage AS (
    SELECT f.conversation_id, f.model_id, SUM(f.response_count) AS responses,
           CASE WHEN s.input_tokens IS NOT NULL THEN s.input_tokens
                WHEN s.cache_read_tokens > 0 OR s.cache_creation_tokens > 0 THEN
                    MAX(COALESCE(SUM(f.input_tokens), 0), COALESCE(s.cache_read_tokens, SUM(f.reads), 0)
                                                        + COALESCE(s.cache_creation_tokens, SUM(f.writes), 0))
                ELSE SUM(f.input_tokens) END AS input_tokens,
           COALESCE(s.output_tokens, SUM(f.output_tokens)) AS output_tokens
    FROM facts f LEFT JOIN conversation_model_usage s
      ON s.conversation_id = f.conversation_id AND s.model_id = f.model_id
    GROUP BY f.conversation_id, f.model_id
)
SELECT
    m.raw_name AS model,
    SUM(r.responses) AS responses,
    ROUND(SUM(r.input_tokens) / 1000000.0, 2) AS input_mtok,
    ROUND(SUM(r.output_tokens) / 1000000.0, 2) AS output_mtok,
    ROUND(SUM(COALESCE(r.input_tokens, 0) + COALESCE(r.output_tokens, 0)) / 1000000.0, 2) AS total_mtok
FROM usage r
JOIN models m ON m.id = r.model_id
GROUP BY m.raw_name
ORDER BY total_mtok DESC
LIMIT $limit
