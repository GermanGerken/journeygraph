# Example: comparing Google ADK agent runs from their traces

[Google ADK](https://github.com/google/adk-python) emits OpenTelemetry spans for every
invocation: `invoke_workflow`, `invoke_agent`, `generate_content` for each model call, and
`execute_tool` for each tool call, with OpenTelemetry GenAI attributes such as
`gen_ai.operation.name` and `gen_ai.tool.name`. JourneyGraph reads those spans directly from an
OTLP export, so two versions of an ADK agent can be compared with `journeygraph diff`.

**The data below is synthetic.** `run_adk_agent.py` runs a real ADK `LlmAgent`, `Runner`, and
tools, but the model is a seeded, scripted `BaseLlm`: no provider, no API key, and the same tool
calls on every run. The candidate variant has an injected regression: its `lookup_order` tool
times out far more often, and on refund questions it searches the policy a second time. The
numbers say nothing about real models or real ADK agents.

## Run it

From this directory. The script needs ADK and the OpenTelemetry SDK, and JourneyGraph 0.5.0 or
later (the expected output below uses its model-neutral `llm:generate_content` step):

```bash
pip install google-adk opentelemetry-sdk opentelemetry-exporter-otlp-proto-common
pip install "journeygraph>=0.5.0"
mkdir -p out
python run_adk_agent.py baseline  out/baseline.pb
python run_adk_agent.py candidate out/candidate.pb
journeygraph diff out/baseline.pb out/candidate.pb --format otlp-proto --output-dir out/diff
```

Each variant runs 300 customer questions, one ADK session and one trace each. ADK logs a
traceback for every tool timeout; that is expected. Checked with google-adk 2.15.1 and
opentelemetry-sdk 1.45.2 on 1 December 2026.

## What to expect

The script prints a summary for each variant:

```text
baseline: 300 traces, 4 failed, 1496 spans {'generate_content': 596, 'execute_tool': 300, 'invoke_agent': 300, 'invoke_workflow': 300}
candidate: 300 traces, 35 failed, 1543 spans {'generate_content': 604, 'execute_tool': 339, 'invoke_agent': 300, 'invoke_workflow': 300}
```

`journeygraph diff` then reports, among other changes:

```text
change: tool:lookup_order error-event rate moved from 4% to 35% (+31 percentage points).
change: agent:support_agent error-event rate moved from 1% to 12% (+10 percentage points).
change: Path variant chain:invoke_workflow support_agent → agent:support_agent → (llm:generate_content → tool:search_policy)+ → llm:generate_content covers 13% of candidate traces versus 0% (+13 percentage points).
```

The first two lines are the timeouts: a tool that raises ends the ADK invocation, and ADK marks
the tool, agent, and workflow spans as errors. The path line is the repeated policy search,
shown as a loop. Duration changes in the report come from wall-clock span times and differ
between machines. Open `out/diff/diff.html` for the full report.

## How ADK spans become events

| ADK span | `gen_ai.operation.name` | `operation_type` | `component` |
| --- | --- | --- | --- |
| `invoke_workflow <agent>` | `invoke_workflow` | `chain` | span name |
| `invoke_agent <agent>` | `invoke_agent` | `agent` | `gen_ai.agent.name` |
| `generate_content <model>` | `generate_content` | `llm` | `generate_content` (the model is metadata `model`) |
| `execute_tool <tool>` | `execute_tool` | `tool` | `gen_ai.tool.name` |

Model and token counts come from `gen_ai.request.model` and `gen_ai.usage.*`. ADK writes no
outcome attribute, so every trace has outcome `unknown`; to record one, set
`journeygraph.outcome` on a span, as described in [the schema](../../docs/schema.md).

## Using your own ADK agent

If your agent logs to BigQuery with ADK's `BigQueryAgentAnalyticsPlugin`, see
[examples/google-adk-bigquery](../google-adk-bigquery/README.md): the same comparison from the
events table, with `--bigquery` on this script.

Any OpenTelemetry exporter works. To save spans to a file as this example does, add an
`InMemorySpanExporter` to the tracer provider before running the agent and write
`encode_spans(exporter.get_finished_spans()).SerializeToString()` to a `.pb` file. Spans sent to
an OpenTelemetry Collector can be saved with its file exporter as OTLP JSON Lines and read with
`--format otlp-jsonl`. Check that tool and agent names are not sensitive before sharing reports:
they are copied into `component`.
