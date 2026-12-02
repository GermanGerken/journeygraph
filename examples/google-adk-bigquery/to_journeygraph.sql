-- ADK BigQuery Agent Analytics events -> JourneyGraph canonical events (schema 1.0).
-- {table} is filled in by export_events.py; @start/@end bound the daily timestamp
-- partitions that are scanned, and @user_id selects one population.
WITH ev AS (
  SELECT * FROM `{table}`
  WHERE timestamp >= @start AND timestamp < @end AND user_id = @user_id
),
starts AS (
  -- Each operation's start row shares its span_id with the end row.
  SELECT span_id, MIN(timestamp) AS started_at
  FROM ev
  WHERE event_type IN ('INVOCATION_STARTING', 'AGENT_STARTING', 'LLM_REQUEST', 'TOOL_STARTING')
  GROUP BY span_id
),
models AS (
  SELECT span_id, ANY_VALUE(JSON_VALUE(attributes, '$.model')) AS model
  FROM ev WHERE event_type = 'LLM_REQUEST' GROUP BY span_id
),
steps AS (
  SELECT ev.*, CAST(JSON_VALUE(latency_ms, '$.total_ms') AS INT64) AS total_ms,
         SPLIT(event_type, '_')[OFFSET(0)] AS kind
  FROM ev
  WHERE event_type IN ('INVOCATION_COMPLETED', 'INVOCATION_ERROR', 'AGENT_COMPLETED', 'AGENT_ERROR',
                       'LLM_RESPONSE', 'LLM_ERROR', 'TOOL_COMPLETED', 'TOOL_ERROR')
)
SELECT
  '1.0' AS schema_version,
  s.invocation_id AS trace_id,
  s.span_id AS step_id,
  s.parent_span_id AS parent_step_id,
  FORMAT_TIMESTAMP('%Y-%m-%dT%H:%M:%E6SZ', IFNULL(st.started_at,
    TIMESTAMP_SUB(s.timestamp, INTERVAL IFNULL(s.total_ms, 0) MILLISECOND))) AS timestamp,
  CASE s.kind WHEN 'INVOCATION' THEN 'request' WHEN 'AGENT' THEN 'agent'
              WHEN 'LLM' THEN 'llm' WHEN 'TOOL' THEN 'tool' END AS operation_type,
  CASE s.kind WHEN 'INVOCATION' THEN 'invocation'
              WHEN 'TOOL' THEN JSON_VALUE(s.content, '$.tool')
              WHEN 'LLM' THEN 'generate_content'  -- model-neutral; the model is in metadata
              ELSE s.agent END AS component,
  IFNULL(s.total_ms, 0) AS duration_ms,
  IF(s.status = 'ERROR' OR ENDS_WITH(s.event_type, '_ERROR'), 'error', 'ok') AS status,
  CASE s.event_type WHEN 'INVOCATION_COMPLETED' THEN 'success'
                    WHEN 'INVOCATION_ERROR' THEN 'failure' END AS outcome,
  CAST(JSON_VALUE(s.attributes, '$.usage_metadata.prompt_token_count') AS INT64) AS input_tokens,
  CAST(JSON_VALUE(s.attributes, '$.usage_metadata.candidates_token_count') AS INT64)
    + IFNULL(CAST(JSON_VALUE(s.attributes, '$.usage_metadata.thoughts_token_count') AS INT64), 0)
    AS output_tokens,
  STRUCT(s.agent AS agent, m.model AS model) AS metadata
FROM steps s
LEFT JOIN models m USING (span_id)
LEFT JOIN starts st USING (span_id)
ORDER BY trace_id, timestamp
