# Data and Analysis Schemas

JourneyGraph accepts existing local exports and normalizes them into one vendor-neutral event
model. The canonical event schema is `journeygraph.event/v1`; the current serialized
`schema_version` is the literal string `1.0`.

The packaged [`event-v1.schema.json`](../src/journeygraph/schemas/event-v1.schema.json)
describes the strict, privacy-filtered objects JourneyGraph emits in `normalized.jsonl`. It is
not a declaration that raw source objects must contain no other keys. Canonical JSONL, CSV,
and Parquet readers tolerate unknown top-level input fields so normalization can exclude each
one with an `unknown_field_excluded` warning. Excluded keys never appear in normalized output;
recognized fields still have to satisfy the canonical validation rules below.

## Canonical event fields

| Field | Required | Contract |
| --- | --- | --- |
| `schema_version` | yes | String or scalar representation equal to `1.0`; normalized output is the string `1.0`. |
| `trace_id` | yes | 1–128 ASCII letters, digits, `.`, `_`, `:`, or `-`; first character must be alphanumeric. |
| `step_id` | yes | Same identifier rule; unique within a trace after duplicate handling. |
| `parent_step_id` | no | Same identifier rule; null or empty means no known parent. |
| `timestamp` | yes | RFC 3339 date-time with `Z` or an explicit `±HH:MM` offset and up to nine fractional digits. |
| `operation_type` | yes | 1–64 ASCII letters, digits, `.`, `_`, or `-`; first character must be a letter. It is normalized to lowercase. |
| `component` | yes | Non-empty operational label after trimming, at most 256 Unicode scalar characters; XML-invalid controls and unpaired surrogates are rejected. |
| `duration_ms` | yes | Finite non-negative number no greater than `1000000000000000`. |
| `status` | yes | `unset`, `ok`, or `error`, normalized to lowercase. |
| `outcome` | no | `success`, `failure`, `handoff`, `dropoff`, or `unknown`, normalized to lowercase. |
| `input_tokens` | no | Non-negative whole number no greater than `1000000000000000`. |
| `output_tokens` | no | Non-negative whole number no greater than `1000000000000000`. |
| `cost_usd` | no | Finite non-negative decimal number no greater than `1000000000000000`. |
| `score` | no | Evaluation score of the trace, a finite number from `0` to `1` (for example a grader's reward). The last score in a trace applies, as with `outcome`. A value above `1` is rejected (`score_out_of_range`). Sources: this field, a mapped column (`journeygraph inspect` suggests columns named `score`, `reward`, or `grade` whose values all lie from 0 to 1), and Harbor ATIF rewards. OpenTelemetry GenAI `gen_ai.evaluation.result` events are log records rather than trace data and have no fixed scale, and Langfuse exports scores as a separate table; neither is imported. |
| `metadata` | no | Object whose retained values are string, number, boolean, or null; filtering rules are described in [Privacy](privacy.md). |

Boolean values are not accepted as numeric fields. NaN, positive or negative infinity,
negative values, fractional token counts, and values above the documented maximum are errors.
Non-integral duration and cost values may contain at most 15 significant decimal digits and
must round-trip through an ordinary finite JSON number without changing their decimal value.
This prevents silent precision loss and non-standard `Infinity` output.

Normalized timestamps use UTC with a trailing `Z`. Output normally uses six fractional
digits; it uses nine digits when an accepted timestamp contains exact sub-microsecond
precision that would otherwise be lost. The accepted RFC 3339 subset requires uppercase `T`
and `Z` and does not accept leap-second notation.

An unknown but syntactically valid `operation_type` is preserved with a warning. Currently
recognized types are:

```text
agent, chain, client, consumer, embedding, evaluator, guardrail, handoff,
internal, llm, model, outcome, producer, prompt, request, reranker, retrieval,
retriever, router, server, span, tool, unspecified, validation
```

These names are descriptive categories, not a promise of compatibility with a particular
framework.

### Minimal JSON Lines example

```json
{"schema_version":"1.0","trace_id":"trace-1","step_id":"step-1","timestamp":"2026-07-21T08:00:00Z","operation_type":"request","component":"user_request","duration_ms":4,"status":"ok"}
{"schema_version":"1.0","trace_id":"trace-1","step_id":"step-2","parent_step_id":"step-1","timestamp":"2026-07-21T08:00:00.125Z","operation_type":"outcome","component":"completed","duration_ms":1,"status":"ok","outcome":"success"}
```

JSON Lines input must be UTF-8 and contain one complete JSON object per non-blank line. A JSON
array is not accepted as canonical JSONL. Decoder-limit and invalid-UTF-8 failures are reported
as format errors rather than internal failures.

## CSV representation

CSV uses the same scalar field names as the canonical schema. The eight required fields must
be present in the header. Empty cells become null. Metadata uses columns named
`metadata.<key>`; an empty `metadata.<key>` cell leaves that key out of the row's metadata,
as in a JSON Lines record without the key. For example:

```csv
schema_version,trace_id,step_id,parent_step_id,timestamp,operation_type,component,duration_ms,status,outcome,metadata.environment
1.0,trace-1,step-1,,2026-07-21T08:00:00Z,request,user_request,4,ok,,test
1.0,trace-1,step-2,step-1,2026-07-21T08:00:00.125Z,outcome,completed,1,ok,success,test
```

CSV is a canonical scalar transport. It does not accept nested metadata documents, empty or
duplicate column names, or rows wider than their header. A row shorter than the header leaves
its last columns empty. Blank rows, including rows whose cells are all empty (spreadsheet
exports often end with such rows), are skipped. Quoting is strict: a quoted field must be
closed, and nothing may follow its closing quote except a comma or the end of the row; a
quote inside a quoted field is written as two quotes. Otherwise the file is a
`malformed_csv` error that names the row where the field starts. Row numbers in messages
count every row, blank ones included, with the header as row 1, as a spreadsheet numbers
them. The same rules apply to CSV read with `--mapping`.

## Parquet representation

Parquet uses the same logical columns and requires the same eight required fields. Metadata
may be an Arrow struct that PyArrow decodes to a Python mapping; Arrow `Map` values are not
accepted as canonical metadata. An Arrow struct has every field in every row, and writers
such as PyArrow, pandas, and Polars fill the keys a source object lacks with null, so a null
struct field, at any depth, is read as an absent key. Float32 values, including those inside
structs and lists, are read by their shortest decimal form, so a stored `0.1` is `0.1`, not
`0.10000000149011612`. Native Parquet timestamp values must carry a timezone.
Arrow timestamp units `s`, `ms`, `us`, and `ns` are converted to exact epoch nanoseconds;
sub-microsecond and pre-epoch values are preserved in canonical timestamp output.
Parquet decoding is optional and requires:

```bash
python -m pip install 'journeygraph[parquet]'
```

The default installation does not include PyArrow. Parquet support is an input adapter only;
the normalized output remains JSON Lines.

## Field mappings

Field mappings are experimental. `--mapping FILE` reads JSON Lines, CSV, or Parquet records of
any shape and builds one canonical event per source record from a TOML document before the
canonical validation in this page runs. Every canonical rule, error code, ordering, and
privacy filter then applies unchanged.

```toml
mapping_version = "1"

[fields]                      # canonical field = source path
trace_id = "session.id"
step_id = "span.id"
parent_step_id = "span.parent_id"
timestamp = "start_time_unix_ms"
operation_type = "span.kind"
component = 'attributes."tool.name"'
status = "status.code"
outcome = "result"
input_tokens = "usage.prompt_tokens"
output_tokens = "usage.completion_tokens"
cost_usd = "usage.cost"

[timestamp]
unit = "unix_ms"              # iso8601 (default), utc_naive, unix_s, unix_ms, unix_us, unix_ns

[duration]                    # a pair in the timestamp unit ...
start = "start_time_unix_ms"
end = "end_time_unix_ms"
# instant_types = ["EVENT"]   # source operation types with no end: duration 0
# ... or one field: field = "latency", unit = "s"   (ms default, s, us, ns)

[constants]                   # literal values for canonical fields with no source path
# operation_type = "tool"

[values.status]               # exact source value -> canonical value
STATUS_CODE_OK = "ok"
STATUS_CODE_ERROR = "error"

[metadata]                    # metadata key = source path
environment = "resource.deployment.environment"
```

| Rule | Contract |
| --- | --- |
| Version | `mapping_version = "1"` is required. `schema_version` is implied and cannot be mapped. |
| Paths | Dots separate nested object keys; a double-quoted segment may contain dots (`attributes."tool.name"`). A `[N]` suffix indexes an array, and `[-1]` is its last element (`parent_run_ids[-1]`); an index outside the array is a missing value. A top-level key equal to the whole path (for example a CSV column `metadata.env`) is matched first. Arrays are not traversed. |
| Coverage | `trace_id`, `step_id`, `timestamp`, `operation_type`, `component`, `duration_ms`, and `status` must each come from `[fields]`, `[constants]`, or (for the duration) `[duration]`. A field cannot be both mapped and constant; `timestamp` cannot be a constant. |
| Optional fields | `parent_step_id`, `outcome`, `input_tokens`, `output_tokens`, `cost_usd`, and `score`; a missing optional path leaves the field absent. |
| Missing values | A required field whose path is absent in a record is a `mapped_field_missing` error naming the record location and source path. |
| Timestamps | `iso8601` passes the value through unchanged (RFC 3339 strings or timezone-aware Parquet timestamps). `utc_naive` reads `YYYY-MM-DD HH:MM:SS[.fraction]` (or with `T`) with up to nine fractional digits and no offset as UTC, and rejects values that carry an offset. Epoch units accept integers, decimal strings, and floats (by their shortest representation), convert exactly to nanoseconds, and must not need sub-nanosecond precision. |
| Durations | `[duration] field` with `unit` other than `ms` must be numeric. `start`/`end` subtract two instants in the timestamp unit; a negative result is rejected by canonical validation. `instant_types` (with `start`/`end` and a mapped `fields.operation_type`) lists source operation type values that mark a point in time: a record of such a type whose end is absent or null gets duration `0`. The type is matched before `[values.operation_type]` applies, and a missing end on any other record is still a `mapped_value_invalid` error. `[duration]` and `fields.duration_ms` are mutually exclusive. |
| Value maps | `[values.status]`, `[values.outcome]`, and `[values.operation_type]` replace exact string or integer source values; other values pass through to canonical validation. |
| Metadata | `[metadata]` keys are subject to the same allowlist, `--allow-metadata-key`, and permanent denylist as canonical metadata. A missing or null source value leaves the key absent, as for optional fields. |
| Errors | Unknown tables or keys, wrong types, unsupported units, and incomplete coverage are usage errors (exit code `2`). Unconvertible values are `mapped_value_invalid` validation errors. Messages never echo source values. |

`journeygraph inspect INPUT --mapping-out FILE` writes a commented draft in this format; see
[CLI: Inspect](cli.md#inspect).

Only mapped paths are copied. The dataset gains one `unmapped_source_fields_ignored` warning
with the number of distinct source leaf paths that were not read; names and values of those
fields are not reported. Apart from that warning, analyzing a mapped export produces the
same `analysis.json` as analyzing the equivalent canonical file, and the payload contains no
mapping content. With a mapping, CSV and Parquet do not require canonical column names, and CSV
`metadata.*` columns are not split into metadata. With a mapping, every Parquet timestamp
column is presented as exact RFC 3339 text: timezone-aware columns in UTC with `Z` and full
nanosecond precision, naive columns without an offset (which canonical validation rejects).

## Vendor presets

Presets are packaged field mappings selected with `--preset NAME`; `journeygraph presets --show
NAME` prints each one. They are experimental: field names come from vendor documentation
checked on 2026-11-08, no real export was used, and no compatibility beyond the documented
record shapes is claimed. Validate a representative sanitized export before relying on one.

**`langfuse-observations`** reads the enriched `observations_v2/` export
([Langfuse docs](https://langfuse.com/docs/api-and-data-platform/features/export-to-blob-storage))
as JSON Lines. `id`, `trace_id`, and `parent_observation_id` become step, trace, and parent
identifiers (an empty parent means a root); `start_time` is read as `utc_naive`; the duration
is `end_time - start_time`; an `EVENT` observation, which has no end time in Langfuse, gets
duration `0`, any other observation without `end_time` is a validation error, and
`latency` is not used because its documented unit depends on the integration's creation date;
`type` maps to operation types (`GENERATION` → `llm`, `EVENT` → `internal`, other documented
types to the canonical type of the same name); `level` `ERROR` is `error` and every other
level `ok`; `usage_details.input`/`output` and `total_cost` become token and cost fields
(Langfuse writes `0` when it recorded no cost); `environment` and `provided_model_name` become
`environment` and `model` metadata. Sessions, users, inputs, outputs, and Langfuse metadata are
not read. No outcome is mapped. The deprecated legacy `observations/` file and the CSV and
Parquet layouts, whose object flattening is not documented, are not covered.

**`langsmith-runs`** reads LangSmith run objects as returned in `items` by `runs.query` /
`POST /api/v2/runs/query`
([LangSmith docs](https://docs.langchain.com/langsmith/smith-api/runs/query-runs)), one per
line; request at least the selects `ID`, `TRACE_ID`, `PARENT_RUN_IDS`, `NAME`, `RUN_TYPE`,
`STATUS`, `START_TIME`, and `END_TIME`, plus `PROMPT_TOKENS`, `COMPLETION_TOKENS`, and
`TOTAL_COST` for usage, since unselected fields are not returned. `id` and `trace_id` become step and trace identifiers,
the parent is the last element of `parent_run_ids` (absent for a root), the duration is
`end_time - start_time` (an unfinished run is a validation error), `run_type` maps to
operation types (`PARSER` is kept as `parser` with the unknown-type warning), `status`
`SUCCESS`/`ERROR`/`PENDING` (or lowercase) maps to `ok`/`error`/`unset`, `INTERRUPTED` to
`error`, and `CANCELLED`, a run stopped on purpose, to `unset`; `prompt_tokens`,
`completion_tokens`, and `total_cost` become token and cost fields. They cover only each
run's own usage unless the query sets `include_subtree_usage`, which adds children's usage to
parent runs and would count it twice, so leave it off. Inputs, outputs, metadata, extra, tags, threads, and error text
are not read. Bulk-export Parquet and the deprecated `list_runs` shape are not covered.

**`phoenix-spans`** reads Arize Phoenix span objects in the documented REST API shape
([Phoenix docs](https://arize.com/docs/phoenix/sdk-api-reference/rest-api/api-reference/spans/list-spans-with-simple-filters-no-dsl)),
one per line. `context.trace_id`, `context.span_id`, and `parent_id` become identifiers;
`start_time`/`end_time` give the timestamp and duration; `span_kind` maps to operation types
(`UNKNOWN` → `unspecified`; `DECISION` is kept as `decision` with the unknown-type warning);
`status_code` maps to `ok`, `error`, or `unset`; `attributes."llm.token_count.prompt"`/
`"completion"` become token counts and `attributes."llm.model_name"` the `model` metadata.
Span-level cost is not documented by Phoenix and is not mapped, nor is any outcome. Phoenix
documents no default DataFrame columns; for DataFrame exports, run `journeygraph inspect` and
adapt the preset.

## Experimental OTLP/JSON import

OTLP/JSON import is experimental and must be selected explicitly:

```bash
journeygraph validate export.json --format otlp-json
journeygraph validate collector-export.jsonl --format otlp-jsonl
journeygraph validate request.pb --format otlp-proto
journeygraph validate collector-export.binpb --format otlp-proto-file
```

`otlp-jsonl` reads OpenTelemetry Collector file-exporter output: each non-empty line is one
JSON-encoded `ExportTraceServiceRequest`, decoded exactly like an `otlp-json` body, and spans
of one trace may be spread across lines. Locations in errors are prefixed with the line
number. Compressed files are not supported. The equivalence is tested by re-encoding the
committed instrumented requests one span per line; raw Collector captures themselves are not
committed.

`otlp-proto` reads one uncompressed binary Protobuf-encoded `ExportTraceServiceRequest`, the
body of an OTLP/HTTP `application/x-protobuf` request. `otlp-proto-file` reads Collector
file-exporter output written with `format: proto` and no compression: each message is preceded
by a 4-byte big-endian unsigned length
([file exporter README](https://github.com/open-telemetry/opentelemetry-collector-contrib/blob/a07387b98e8c/exporter/fileexporter/README.md)).
Both are decoded by a standard-library protobuf wire decoder that reads the same fields as the
JSON importer, using field numbers from opentelemetry-proto v1.10.0, and then follow the same
mapping; no extra dependency is needed. Unknown fields are skipped. Truncated or malformed
input is a `malformed_otlp_proto` format error with a byte offset (prefixed with the message
number for files), and zstd or gzip input is a `compressed_otlp_proto` error. Equivalence is
tested by encoding every committed OTLP/JSON corpus with the official `opentelemetry-proto`
library, as one request and as a length-prefixed file, and comparing the results with
`otlp-json`.

The importer accepts one uncompressed JSON-encoded OTLP/HTTP
`ExportTraceServiceRequest` body with this hierarchy:

```text
resourceSpans[].scopeSpans[].spans[]
```

It follows the official lowerCamelCase JSON field names, hexadecimal trace/span identifiers,
integer enum encoding, protobuf `AnyValue` wrappers, and Unix-nanosecond timestamps. It is
not a receiver, collector, live exporter, gRPC decoder, protobuf-binary decoder, gzip decoder,
or generic JSON trace importer.

The OpenTelemetry Collector file exporter with `format: json` writes a sequence of those
requests as JSONL, one request object per line. That file is neither the one-request OTLP/JSON
input above nor canonical JourneyGraph event JSONL, and is rejected by both readers. The
repository's [instrumented test-data harness](../test-data/README.md) performs an explicit,
offline Collector-JSONL-to-one-request preparation step for test fixtures; this does not widen
the product input boundary.

Each imported span must have a non-empty name, start and end timestamps, and valid trace and
span identifiers. Resource and span attribute keys must be unique within their respective
entity. A resource without scope spans or a scope without spans adds no events: protobuf has
no encoding for an empty list, and the JSON mapping may omit one. An envelope containing no
spans is rejected later as empty input. The importer ignores
scope details, schema URLs, trace state, flags, status messages, events, links, dropped-count
fields, and unknown fields rather than preserving them in the canonical model.

### OTLP field mapping

| OTLP source | Canonical field |
| --- | --- |
| `span.traceId` | `trace_id`, lowercased; exactly 32 non-zero hexadecimal characters. |
| `span.spanId` | `step_id`, lowercased; exactly 16 non-zero hexadecimal characters. |
| `span.parentSpanId` | `parent_step_id` when present; same span-ID rule. |
| `span.startTimeUnixNano` | `timestamp`, rendered in UTC; nine fractional digits are retained when required for exact sub-microsecond precision. |
| `endTimeUnixNano - startTimeUnixNano` | `duration_ms`; negative duration is an error. |
| `span.kind` | Base `operation_type`: `unspecified`, `internal`, `server`, `client`, `producer`, or `consumer`. |
| `span.status.code` | `status`: integer `0` → `unset`, `1` → `ok`, `2` → `error`. |
| `span.name` | Fallback `component`. |

The following selected attributes refine the mapping:

| Attribute | Use |
| --- | --- |
| `openinference.span.kind` | Overrides `operation_type` only for `LLM`, `EMBEDDING`, `CHAIN`, `RETRIEVER`, `RERANKER`, `TOOL`, `AGENT`, `GUARDRAIL`, `EVALUATOR`, or `PROMPT`. |
| `gen_ai.operation.name` | Sets `operation_type` for the OpenTelemetry GenAI values `chat`, `generate_content`, and `text_completion` (`llm`), `embeddings` (`embedding`), `execute_tool` (`tool`), `create_agent` and `invoke_agent` (`agent`), `invoke_workflow` (`chain`), and `retrieval` (`retriever`). Other values keep the span kind. `openinference.span.kind` takes precedence when both are present. |
| `tool.name`, `agent.name`, `llm.model_name` | First available value becomes `component`. |
| `gen_ai.tool.name`, `gen_ai.agent.name` | `component` fallback when the attributes above are absent; `gen_ai.agent.name` is used only on agent operations, so model and tool spans that carry it keep their own label. |
| `gen_ai.operation.name` on inference and embedding spans | When no attribute above names the step, a span whose operation maps to `llm` or `embedding` uses the lowercased operation name (`chat`, `generate_content`, `text_completion`, `embeddings`) as `component`, not the span name. The GenAI conventions name these spans `{operation} {model}`; keeping the model out of `component` lets a model swap compare the same step, and the model stays in metadata `model`. Otherwise the span name is used. |
| `journeygraph.outcome` | Explicit canonical outcome after lowercase normalization and validation. |
| `llm.token_count.prompt`, `llm.token_count.completion` | Input and output tokens when non-negative integers. |
| `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens` | Token fallback when the corresponding `llm.token_count.*` value is absent. |
| `llm.cost.total` | Total cost when finite and non-negative. |
| `llm.cost.prompt`, `llm.cost.completion` | Summed fallback when total cost is absent. |
| resource `service.name` | Metadata `service`. |
| resource `deployment.environment.name` | Metadata `environment`. |
| `gen_ai.request.model` or `llm.model_name` | Metadata `model`. |
| `agent.name` or `gen_ai.agent.name` | Metadata `agent`. |
| `journeygraph.cohort` | Metadata `cohort`. |

Only scalar string, boolean, integer, and double `AnyValue` variants participate in these
mappings. As the protobuf JSON mapping allows, `doubleValue` may be a JSON number, a decimal
string, or the string `"NaN"`, `"Infinity"`, or `"-Infinity"` (the Collector writes non-finite
doubles this way); a non-finite cost is ignored like any other invalid cost. Array, key-value-list, and bytes variants are not imported. An empty `AnyValue` (no variant
set, which OTLP allows, including a protobuf `KeyValue` without a value) and variants this
importer does not know, such as the Profiling-only `string_value_strindex`, count as an absent
value; only an `AnyValue` with two variants is rejected. Scope data, span events,
links, dropped-count fields, and unknown attributes are ignored.

Recognizing `openinference.span.kind` and selected legacy `llm.*` attributes is not a claim of
OpenInference, Langfuse, Phoenix, or collector-wide compatibility. Users should validate a
representative sanitized export before relying on this experimental path.

### Upstream OTLP references

The importer boundary was checked against these primary sources:

- [OTLP specification and JSON protobuf encoding](https://opentelemetry.io/docs/specs/otlp/#json-protobuf-encoding)
- [`ExportTraceServiceRequest` protobuf definition, OTLP v1.10.0](https://github.com/open-telemetry/opentelemetry-proto/blob/v1.10.0/opentelemetry/proto/collector/trace/v1/trace_service.proto)
- [`Span`, `SpanKind`, and `Status` protobuf definitions, OTLP v1.10.0](https://github.com/open-telemetry/opentelemetry-proto/blob/v1.10.0/opentelemetry/proto/trace/v1/trace.proto)
- [OpenTelemetry GenAI semantic conventions repository](https://github.com/open-telemetry/semantic-conventions-genai)
- [OpenInference semantic conventions](https://arize-ai.github.io/openinference/spec/semantic_conventions.html)
- [OpenInference semantic-conventions 0.1.31 package provenance](https://pypi.org/project/openinference-semantic-conventions/0.1.31/)

Actual committed-shape evidence is pinned separately in the
[instrumented test-data harness](../test-data/README.md). A fixture proves only the exact
emitted and tested shape recorded in its provenance sidecar.

Upstream semantic conventions evolve independently. JourneyGraph supports only the mappings
listed above; a linked upstream field is not automatically supported.

## Experimental ATIF import

`--format atif` reads the Agent Trajectory Interchange Format (ATIF) that the Harbor
evaluation framework writes for each agent run, versions `ATIF-v1.0` through `ATIF-v1.8`
([RFC 0001](https://github.com/harbor-framework/harbor/blob/main/rfcs/0001-trajectory-format.md)).
The input is one trajectory file or a directory; a directory contributes every
`trajectory.json` below it, in sorted path order. Each root trajectory is one trace.

| ATIF | Canonical event |
| --- | --- |
| Root trajectory | `agent` step, root of the trace; `component` = `agent.name`; metadata `model` = `agent.model_name`, `version` = `agent.version` |
| `source: "agent"` step with a model inference | `llm` step, child of the root; `component` = `chat` (model-neutral); metadata `model` = the step's `model_name`, else the agent's; `input_tokens` = `metrics.prompt_tokens` (cached tokens included, as ATIF counts them), `output_tokens` = `metrics.completion_tokens`, `cost_usd` = `metrics.cost_usd` |
| Each `tool_calls[]` entry | `tool` step, child of its agent step; `component` = `function_name` |
| Embedded `subagent_trajectories[]` | an `agent` subtree under the tool call whose observation references it (step ids prefixed `sub.<trajectory_id>.`); under the root when a system step references it, or when nothing does |

- `trace_id` is the trajectory's `session_id`, else `trajectory_id`, else the file path below the
  input directory, with characters outside the identifier rule replaced by `-`. Two files with
  the same `session_id` are a `duplicate_atif_trace` format error, with one exception:
  byte-identical files, such as the exported copy that the PLE competition kit writes under
  a run's `artifacts/`, are imported once with an `atif_identical_copy` warning for each
  skipped copy. The copy in a Harbor trial directory is kept, because only it has the trial
  result; identical files in two trial directories remain a `duplicate_atif_trace` error.
- Steps with `source` `user` or `system`, steps with `is_copied_context: true`, and the inference
  of a step with `llm_call_count: 0` (a deterministic dispatch) are not exported; the tool calls
  of a dispatch step become children of the root. A step that is not exported is still read for
  the subagents its observation references, such as the context-summarization subagents that
  Harbor's Terminus-2 agent records in a system step.
- An agent step with `llm_call_count` above 1 stands for several model calls with aggregated
  `metrics`. It is still one `llm` step: tokens and cost are complete, but `llm` step counts are
  lower than the number of model calls.
- When no agent step carries `metrics`, the root carries the `final_metrics` totals
  (`total_prompt_tokens`, `total_completion_tokens`, `total_cost_usd`) instead, so token and cost
  totals stay available without double counting.
- `status` is `unset`. ATIF has no error field; as a JourneyGraph convention, a tool step is `ok`
  or `error` when the tool call or its observation result has `extra.status` set to that value.
- Never read: `message`, `reasoning_content`, `arguments`, observation `content`, token ids,
  logprobs, images, and audio. `notes` is only tested for the PLE competition kit's prefix
  (below) and never exported. Only structure, names, counts, and times are imported.
- A subagent stored in another file (`trajectory_path`) is not followed; each such reference adds
  an `atif_external_subagent` warning.
- **Continued trajectories.** A trajectory whose `continued_trajectory_ref` names another file
  continues in it, as Harbor's Terminus-2 agent does with `linear_history`: after each context
  summarization it starts `trajectory.cont-1.json`, then `trajectory.cont-2.json`, and so on.
  The chain is followed, and the agent steps of every segment go under the one root, so the run
  is one trace with the first file's `trace_id`; step ids of later segments are prefixed
  `cont-<n>.`. Copied context in a later segment is skipped, as above. Only a file name next to
  the referencing file is followed. A reference to a missing file, to a path, or back to a file
  already read stops the chain with an `atif_continuation_not_followed` warning, because the
  later steps of the run are missing. When no agent step in the chain carries `metrics`, the
  `final_metrics` totals are not used, because a segment's totals may count that segment (as
  the RFC defines them) or the run so far; an `atif_continuation_totals` warning says so.
- **One tool call per step** (`--atif-steps tool-call`). In ATIF an agent step is one model
  response, which may call several tools. Some writers record one tool call per agent step
  instead, such as the PLE competition kit (Google's Kaggle agent-harness competition); read
  as inferences, every tool call would count as a model call. With `--atif-steps tool-call`,
  an agent step with tool calls becomes its `tool` steps under the root, and an agent step
  without one (the final reply) becomes the `llm` step. In the default mode, a trajectory whose
  `notes` start with the kit's `serve stop condition:` gets an `atif_tool_call_steps` warning
  that suggests the option.

**Time.** ATIF step timestamps are optional and mark when a step happened. When every agent step
has one, a step lasts until the next timed step, and the last one until the Harbor trial
finished (else `0`); this is an approximation, because ATIF records no end times. When any agent
step has no timestamp, the trace uses ordering-only times: steps get strictly increasing
synthetic timestamps in `step_id` order (1 ms apart, anchored at the trial's `started_at`, else at
the Unix epoch), every duration is `0`, and an `atif_synthetic_time` warning says that latency
figures are unavailable. Paths, sequences, loops, and outcome associations remain valid.

**Harbor outcomes.** When a trajectory is at `<trial>/agent/trajectory.json` and
`<trial>/result.json` exists, the root gets the outcome `success` when
`verifier_result.rewards.reward` is at or above `--success-threshold` (default `1.0`) and
`failure` below it. A trial without a numeric reward has no explicit outcome and is reconciled as
`unknown`. For a trial with an exception the import follows Harbor: its `reward_valid` when the
file has it, else the exception type. The reward counts after an exception that belongs to the
agent's own run, such as `AgentTimeoutError`, or one that Harbor does not classify; after an
environment, provider, or verifier failure, or a cancelled trial, the outcome is `unknown` (Harbor
v0.31.0 classification). Trials that have a `result.json` but no trajectory are not imported; one
`atif_missing_trajectory` warning counts them, and `diff` prints it for each side. The trial's `task_name` (else the trial directory name
before `__`) becomes metadata `workflow`, so `--cohort-key workflow` compares per task. A
reward from 0 to 1 is also kept as the root's evaluation `score`, rounded to 12 decimals, so
`diff` compares mean scores without a threshold.

## Ordering and duplicates

Events are grouped by `trace_id` and sorted by:

1. exact normalized UTC timestamp;
2. `step_id` as a deterministic tie-breaker.

Original parent relationships are diagnostic. A parent timestamp later than its child emits
a warning; it does not reorder the trace. Missing and cross-trace parents, multiple roots,
and disconnected structures produce warnings. Parent cycles are errors.

For OTLP/JSON, the resulting paths and transitions are chronological adjacency, not reconstructed
parent-aware control flow. Sibling or concurrent spans can be adjacent after timestamp sorting
without representing a sequential transition. The importer emits an
`otlp_chronological_adjacency` warning on every accepted OTLP dataset.

An exact duplicate `(trace_id, step_id)` event is removed with a warning. Two different events
with the same identity are a blocking validation error.

## Outcome reconciliation

Each trace has one outcome bucket:

1. The latest chronological explicit event outcome wins.
2. Without an explicit business outcome, the trace becomes `unknown` regardless of terminal
   event or span status.

The missing case emits a `missing_outcome` warning. `status: error` remains available as a
technical error event and failure-point signal, but it does not establish a business failure.
An earlier error does not override a later explicit success, so retry-then-success remains
successful. `failure`, `dropoff`, and `handoff` require an explicit outcome value.

## Analysis schema

`analysis.json` is a UTF-8 JSON object with `schema_version: "1.5"`. The packaged
[`analysis-v1.schema.json`](../src/journeygraph/schemas/analysis-v1.schema.json) describes the
complete record shapes and required fields. Its public top-level sections are:

| Section | Meaning |
| --- | --- |
| `tool_version` | JourneyGraph package version that produced the payload. |
| `config` | Meaning-changing options, currently the cohort key. |
| `totals` | Input records, accepted events, traces, nodes, transitions, unique transitions, paths, and warnings. |
| `outcomes` | Reconciled outcome `counts` and trace-level `rates`. |
| `scores` | Summary of per-trace evaluation scores (`count`, `missing_count`, `sum`, `min`, `max`, `mean`, `p50`, `p95`): one value per trace that has a `score`; traces without one are counted as missing. `std` is the sample standard deviation of the scores (`null` below two scores). Added in schema 1.3; `std` in 1.4. |
| `trace_metrics` | One value per trace (`scope: "traces"`), overall and per cohort, each summarized like `scores` (with `std`): `wall_ms` is the latest event end minus the earliest event start, so overlapping events count once; `work_ms` is the summed self time of its events (each event's duration minus the time its child events run inside it), so a span that wraps its tool spans counts once and parallel events each count; `cost_usd` is the summed supplied cost, missing for a trace without one. Added in schema 1.5. |
| `nodes` | Stable node IDs, labels, categories, event counts, trace counts, `error_event_count`, per-category `metrics` (`duration_ms`, `total_tokens`, `cost_usd`), and `trace_outcomes` of the traces that visit the category. |
| `transitions` | Source/target IDs and labels, chronological-adjacency `weight`, distinct `trace_count`, and `trace_outcomes` of the traces that contain the transition. |
| `entries`, `terminals` | First and last node counts across traces. |
| `paths` | Exact chronological node-ID and label sequences, frequency, outcomes, and success comparison; path records do not contain latency, token, or cost metrics. |
| `retries` | Adjacent exact-category repetitions, occurrence count, and trace count. |
| `loops` | Exact non-adjacent return sequences, occurrence count, and trace count. |
| `failure_points` | Technical error-event and explicit terminal-failure locations. |
| `dropoff_points` | Terminal traces with an explicit `dropoff` outcome; historical source fields remain schema-compatible. |
| `path_comparison` | Successful versus non-successful trace and path counts. |
| `cohorts` | Configured metadata key, missing/conflicting counts, per-value outcomes, per-value event-level metrics, per-value `scores`, and per-value `trace_metrics`. |
| `metrics` | Global event-level duration, token, and cost summaries. |
| `warnings` | Stable structured data-quality and privacy issues. |
| `findings` | `config` (`min_support`, `max_items`) and up to ten ranked association-only `items`. |
| `path_variants` | Traces grouped after collapsing consecutive repeated blocks: `variant_id`, `steps` (`node_ids`, `labels`, `repeated`), `trace_count`, `rate`, `path_count`, merged `path_ids`, and `trace_outcomes`. |
| `sequence_patterns` | Up to 50 contiguous two- and three-category sequences over retry-collapsed paths present in at least `min_support` traces: `pattern_id`, `node_ids`, `labels`, `length`, `trace_count`, `trace_outcomes`. |
| `filters` | Applied `outcomes`, `since`, `until` (UTC strings or `null`), `input_trace_count`, and `retained_trace_count`. |

Metric summaries contain `count`, `missing_count`, `sum`, `min`, `max`, `mean`, `p50`, `p95`,
and `percentile_method`. Missing values are not interpreted as zero, except that combined
tokens add the present input/output side when only one side exists. A combined token value is
missing only when both sides are missing.

### Findings

Each finding item has `kind`, `node_id`, `pattern_id`, `label`, `labels`, `support`, `baseline_support`, `value`,
`baseline`, `effect`, `interval`, `support_level`, and a fixed-template English `statement`.
`interval` is a two-sided 95% Wilson score interval for `value` or `null`. `support_level` is
`low` when `support` or `baseline_support` is below 10.

| Kind | Eligibility (with `min_support`, default 3) | Emitted when |
| --- | --- | --- |
| `outcome_association` | At least `min_support` known-outcome traces visit the category and at least `min_support` do not. | The success rates differ by at least 0.20. `value` is the visiting rate, `baseline` the non-visiting rate. |
| `sequence_association` | Same as `outcome_association`, for a published sequence pattern. `node_id` is `null`, `pattern_id` and `labels` identify the sequence. Skipped when one of its categories already has an `outcome_association` with the same support; sequences with identical counts and rates are reported once (shortest first). | The success rates differ by at least 0.20. |
| `error_hotspot` | At least `min_support` events. | At least 20% of the category's events have status `error`; `baseline` is the dataset-wide rate. |
| `duration_concentration` | At least two categories, at least `min_support` present durations. | The category holds at least 25% of summed `duration_ms`. For OTLP input this is a share of summed span durations, not wall-clock time. |
| `cost_concentration` | At least two categories, at least `min_support` present costs. | The category holds at least 25% of supplied `cost_usd`; missing cost values are stated. |
| `retry_prevalence` | Adjacent repetitions in at least `min_support` traces. | Repetitions occur in at least 10% of traces. |

Success rates use only traces with a known outcome; `unknown` traces are excluded and the
statement says how many were excluded. Items are ranked by kind in the order above, then by
`effect` descending, `support` descending, and `node_id`; only the first ten are published.

Variant rule: scanning left to right, the shortest block of one to four categories that is
immediately repeated is collapsed into one step with `repeated: true`; otherwise one category
becomes a step with `repeated: false`. Variant and sequence IDs hash
`["journeygraph.variant/v1", [repeated, node_id, ...], ...]` and
`["journeygraph.sequence/v1", node_id, ...]` with the same compact JSON encoding as other IDs.

Migration from 1.1: `path_variants`, `sequence_patterns`, and `filters` are new required
sections; finding items gained `pattern_id` and `labels`, and `node_id` may be `null` for
sequence findings. All other 1.1 keys, identities, and orderings are unchanged.

Migration from 1.0: all 1.0 keys, identities, and orderings are unchanged. Strict validators
pinned to the 1.0 schema must update, because nodes, transitions, and the top level gained
required fields. Readers that ignore unknown fields need no change.

The schema contains no generation timestamp, random identifier, absolute input path, or raw
input content. Labels and allowlisted metadata remain user data and may still be sensitive.
