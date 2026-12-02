# Example: comparing Google ADK agent runs from BigQuery Agent Analytics

Google ADK's `BigQueryAgentAnalyticsPlugin` writes every agent event (model calls, tool calls,
agent and invocation start and end, errors) to a BigQuery table. This example turns that table
into JourneyGraph canonical events with one SQL query, so two versions of an ADK agent can be
compared with `journeygraph diff` from data that is already in BigQuery.

It reuses the agent from [examples/google-adk](../google-adk/README.md): a real ADK
`LlmAgent` with a seeded, scripted model (no LLM provider or API key) and an injected
regression in the `candidate` variant. **The data is synthetic** and says nothing about real
models or agents. Unlike the OTLP example, this one needs a Google Cloud project.

## Before you start

- A Google Cloud project with billing enabled. The BigQuery sandbox does not accept the
  Storage Write API that the plugin uses. At this example's volume the usage stays within the
  BigQuery free tier.
- A dataset, for example `bq --location=US mk --dataset PROJECT:journeygraph_example`.
- Application Default Credentials: `gcloud auth application-default login`.
- Python packages:

  ```bash
  pip install "google-adk[bigquery-analytics]" opentelemetry-sdk opentelemetry-exporter-otlp-proto-common "journeygraph>=0.4.0"
  ```

## Run it

From this directory, with `DATASET=PROJECT.journeygraph_example`:

```bash
mkdir -p out
python ../google-adk/run_adk_agent.py baseline  out/baseline.pb  --traces 60 --bigquery $DATASET
python ../google-adk/run_adk_agent.py candidate out/candidate.pb --traces 60 --bigquery $DATASET
python export_events.py $DATASET.agent_events out/baseline.jsonl  --user-id baseline
python export_events.py $DATASET.agent_events out/candidate.jsonl --user-id candidate
journeygraph diff out/baseline.jsonl out/candidate.jsonl --output-dir out/diff
```

`--bigquery` registers the plugin on the agent's `App` and uses the variant name as `user_id`,
which is how `export_events.py` selects a population. Each invocation waits for its rows to be
written (the plugin's default `flush_on_run_end=True`), so a run takes a few seconds per trace.
The script turns off the plugin's per-event views (`create_views=False`): recreating them adds
about a minute to the first invocation on every start
([google/adk-python#8470](https://github.com/google/adk-python/issues/8470)).

`export_events.py` scans the last 24 hours by default; set `--since` and `--until` (ISO 8601)
for another window. The query filters on `timestamp`, the table's partition column.

## What to expect

The agent script prints a summary per variant (BigQuery client spans are left out of the OTLP
file):

```text
baseline: 60 traces, 0 failed, 300 spans {'generate_content': 120, 'execute_tool': 60, 'invoke_agent': 60, 'invoke_workflow': 60}
candidate: 60 traces, 3 failed, 317 spans {'generate_content': 127, 'execute_tool': 70, 'invoke_agent': 60, 'invoke_workflow': 60}
```

The export writes 300 and 317 canonical events, which `journeygraph validate` accepts with no
warnings, and `journeygraph diff` reports:

```text
change: Success among known outcomes moved from 100% to 95% (-5 percentage points).
change: tool:lookup_order error-event rate moved from 0% to 15% (+15 percentage points).
change: Path variant request:invocation → agent:support_agent → (llm:generate_content → tool:search_policy)+ → llm:generate_content covers 17% of candidate traces versus 0% (+17 percentage points).
```

Unlike the OTLP example, outcomes are known here: the plugin writes `INVOCATION_COMPLETED` or
`INVOCATION_ERROR` for each turn, so the three timed-out turns count as failures. Durations come
from the plugin's own measurements and vary between machines. Checked on 1 December 2026 with
google-adk 2.15.1 and google-cloud-bigquery 3.47.0; the two queries scanned too little data to
be billed.

## How plugin events become canonical events

The plugin writes a start row and an end row for each operation, sharing one `span_id`, and
links operations through `parent_span_id`. The query keeps the end rows:

| Plugin rows | `operation_type` | `component` | Other fields |
| --- | --- | --- | --- |
| `INVOCATION_COMPLETED` / `INVOCATION_ERROR` | `request` | `invocation` | `outcome` `success` / `failure`; root of the trace |
| `AGENT_COMPLETED` / `AGENT_ERROR` | `agent` | `agent` column | |
| `LLM_RESPONSE` / `LLM_ERROR` | `llm` | `generate_content` | model from the matching `LLM_REQUEST` row as metadata `model`; tokens from `attributes.usage_metadata` |
| `TOOL_COMPLETED` / `TOOL_ERROR` | `tool` | `content.tool` | |

- `trace_id` is `invocation_id` (one user turn); `step_id` and `parent_step_id` are the plugin's
  `span_id` and `parent_span_id`.
- The step's `timestamp` is the start row's time (`INVOCATION_STARTING`, `AGENT_STARTING`,
  `LLM_REQUEST`, or `TOOL_STARTING` with the same `span_id`). The end row's `timestamp` minus
  `latency_ms.total_ms` is only a fallback: in our runs it placed some agents a few
  milliseconds after their first model call.
- `LLM_RESPONSE` rows carry no `attributes.model`; the query takes the model from the
  `LLM_REQUEST` row with the same `span_id` and keeps it in metadata, so the model step has the
  same name whichever model ran, as in the OTLP path.
- Output tokens are `candidates_token_count` plus `thoughts_token_count`, matching what ADK
  reports as `gen_ai.usage.output_tokens` for Gemini.
- `status` is `error` for `*_ERROR` rows and rows with status `ERROR`. Error messages,
  prompts, tool arguments, and results are not exported.

Other rows (`USER_MESSAGE_RECEIVED`, `AGENT_RESPONSE`, `STATE_DELTA`, `WORKFLOW_NODE_*`,
`HITL_*`, ...) are not exported. The mapping was written against the plugin source in ADK 2.15.1
and checked on a real table on 1 December 2026; the plugin's schema may change, so validate a
sample with `journeygraph validate` after upgrading ADK.

## Files

- `to_journeygraph.sql`: the query, with `{table}`, `@start`, `@end`, and `@user_id`.
- `export_events.py`: runs the query and writes JSON Lines.
