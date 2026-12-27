# Changelog

All notable user-visible changes to JourneyGraph will be documented in this file.

The project intends to follow [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). During the alpha period, breaking
changes may occur in minor versions, but they must be called out with migration guidance.

## Unreleased

## [0.9.1] - 2026-12-27

### Fixed

- `compare` finds the common tasks of two jobs that name the same dataset differently. Harbor names
  a dataset after its folder or its registry entry, and records none for a task that was run on its
  own, so a local run and a registry run of one benchmark ended with "no task has a trial that
  counts in both jobs". When each job ran one dataset and the names differ, tasks are now matched by
  name, and a warning gives both names. The JSON has them in `tasks.dataset_names`, and its
  `compare_schema_version` is `1.1`.
- Validation messages now read the same way: messages and hints are lowercase without a final
  full stop, and `Issue.format` adds the full stop before `Fix:`, so no message ends with a
  double full stop.

## [0.9.0] - 2026-12-22

### Added

- `journeygraph compare OLD NEW` compares two Harbor jobs and says for success, cost, agent time,
  and tokens whether the difference is more than noise: `changed`, `possible change`, or `can't
  tell`, with the 95% interval and the size of change that a comparison of this size finds. It reads
  the trials' `result.json`, so it needs no trajectories, mapping, or output directory. Trials that
  Harbor does not count are left out and named. `--json` and `--markdown` write the comparison to
  files, and `journeygraph.api.compare_jobs` returns it. See [Compare](docs/cli.md#compare) and the
  runnable [harbor-compare example](examples/harbor-compare/README.md).

### Fixed

- The ATIF importer counts the reward of a Harbor trial that ended with an exception when Harbor
  does. Every such trial had the outcome `unknown`, also one that reached the agent timeout and was
  graded. The import now follows Harbor's `reward_valid`, or its exception classes for older
  results: a timeout or a context limit keeps its reward, an environment, provider, or verifier
  failure does not. Success rates and mean scores change for runs with such trials, so re-analyze
  both sides before a `diff`.
- Harbor trials that have a `result.json` but no trajectory are no longer left out silently. The
  importer counts them in one `atif_missing_trajectory` warning, and `diff` prints it for each
  side.
- The links and the image of the README work on the PyPI page, where they were relative and led
  nowhere.

## [0.8.2] - 2026-12-22

### Fixed

- Parquet and CSV metadata keys that a row lacks no longer count as null values. An Arrow
  struct has every field in every row and a CSV header has every column, so a step without a
  key held a null field or an empty cell, and analysis counted that null as a cohort value:
  with the cohort set only on later steps, every trace landed in one `null` cohort and was
  counted as conflicting. Null struct fields (at any depth) and empty `metadata.*` cells are
  now absent keys, so these files normalize like the JSON Lines they came from. With
  `--mapping` and in presets, a null source value for a `[metadata]` key also leaves the key
  absent. Parquet float32 values are read by their shortest decimal form, so a stored `0.1`
  is no longer `0.10000000149011612` and rejected for its precision.
- CSV input no longer loses rows after an unclosed quote. A quoted field that was never
  closed read the rest of the file into one cell, so the remaining rows were silently missing
  and their text became part of a value; text after a closing quote was silently joined to
  the field. Both are now a `malformed_csv` error that names the row. Rows whose cells are all
  empty, as spreadsheet exports write them, are skipped like blank lines instead of failing
  the import, and row numbers in messages count blank rows, so they match the row in a
  spreadsheet. This applies to canonical CSV and to CSV read with `--mapping`.
- The OTLP importers (`otlp-json`, `otlp-jsonl`, `otlp-proto`, `otlp-proto-file`) accept two
  valid encodings that failed the whole file. An attribute with an empty value, which OTLP
  allows, or with the Profiling-only `string_value_strindex`, was an `invalid_otlp_attribute`
  error; it now counts as an absent value. A resource without scope spans or a scope without
  spans, which protobuf encodes by leaving the list out, was an `invalid_otlp_shape` error; it
  now adds no events.
- The ATIF importer reads subagent references in system steps. Harbor's Terminus-2 agent
  records its context-summarization subagents in a `source: "system"` step and stores them in
  other files; only agent steps were read, so these subagents were left out without the
  documented `atif_external_subagent` warning. An embedded subagent that a system step
  references now starts at that step, under the root, instead of after the last agent step.
  `docs/schema.md` also notes that an agent step with `llm_call_count` above 1 is one `llm`
  step.
- The ATIF importer follows `continued_trajectory_ref`. Harbor's Terminus-2 agent with
  `linear_history` continues a run in `trajectory.cont-1.json`, `trajectory.cont-2.json`, and
  so on after each context summarization, and only `trajectory.json` was read: the steps,
  tokens, and cost after the first summarization were missing without a warning. The segments
  of a run now form one trace. A continuation that cannot be followed gets an
  `atif_continuation_not_followed` warning.

## [0.8.1] - 2026-12-18

### Changed

- `diff.html` leads with the best-calibrated interval. For duration and cost over cohorts on
  both sides, the paired ratio now comes first and the paired difference after it; for the mean
  score, the paired interval comes before the Welch interval, which is now labelled unpaired.
  The Welch fallback in the metrics table is labelled unpaired too. When cohorts have fewer
  than 3 traces on a side (median), the ratio keeps its place and is labelled as one that can
  drift for large changes. `diff.json` is unchanged.
- `diff.html` shows metric values and changes with four significant digits and no exponent
  notation: 1.275 rather than 1.27535, and 1,020,891 rather than 1.02089e+06. Values of 1,000
  or more are shown to the unit. `diff.json` keeps the full values.
- Change statements in `diff.json`, `diff.html` ("Notable changes") and the `diff` command output
  write cost and duration values the same way: "Event p95 duration (ms) moved from 1,020,891 to
  649,491" rather than "from 1.02089e+06 to 649491". The values in `diff.json` are unchanged.

### Fixed

- OTLP input maps the OpenTelemetry GenAI operation `retrieval` (`gen_ai.operation.name`) to
  the `retriever` operation type, as OpenInference `RETRIEVER` spans already were. Retrieval
  spans used to keep their span kind and appeared as `client` steps.
- OTLP/JSON input accepts `doubleValue` attributes encoded as strings, as the protobuf JSON
  mapping allows: decimal strings and `"NaN"`, `"Infinity"`, and `"-Infinity"`. The
  OpenTelemetry Collector writes non-finite doubles this way, and one such attribute, even
  one JourneyGraph does not read, failed the whole file. The protobuf input already accepted
  these values. A non-finite cost is ignored.
- The `langsmith-runs` preset maps the LangSmith run statuses `INTERRUPTED` (to `error`) and
  `CANCELLED` (to `unset`, since the run was stopped on purpose). Before, one such run failed
  the whole file with `invalid_status`. The preset documentation also names the selects needed
  for tokens and cost, and warns that `include_subtree_usage` would count child usage twice.
- The `langfuse-observations` preset no longer rejects exports that contain `EVENT`
  observations. Langfuse events have no end time, so their `end_time` is null and every such
  export failed validation; they now get duration 0. Any other observation without
  `end_time` is still a validation error. Mappings can do the same with the new
  `[duration] instant_types` list of source operation types.
- Show the subcommand's usage when `analyze`, `diff`, or `check` receives an invalid
  `--outcome` filter.

## [0.8.0] - 2026-12-11

### Added

- `diff` reports duration and cost changes with 95% intervals, as it already did for the mean
  score. `metrics.trace_wall_ms` is the mean wall time per trace (first event start to last
  event end, so parallel tool calls count once) and `metrics.trace_work_ms` the mean work done
  (summed self time of events, so a span wrapping its tool spans counts once); with parallel
  calls the two can move in opposite directions. Both, and `mean_cost_per_trace`, get a Welch
  interval, a paired interval over the cohorts on both sides, and a paired ratio (1.41 reads as
  41% more). `diff.html` shows the interval for every metric, names the cohorts behind a paired
  interval, and flags one over fewer than 3. `diff.json` is now schema 1.4
  ([#80](https://github.com/GermanGerken/journeygraph/issues/80)).
- `analysis.json` 1.5 adds `trace_metrics`: per-trace wall time, work done, and cost, with
  mean and standard deviation, overall and per cohort, so stored analyses can be compared.

### Changed

- The package description, README opening, and `journeygraph --help` now say what the tool is
  for: comparing AI agent runs between versions.

### Fixed

- The ATIF importer accepts a PLE competition kit run folder as a whole. The kit copies each
  trajectory to the run's `artifacts/`, which made the directory a `duplicate_atif_trace`
  error. Byte-identical trajectory files are now imported once, from the Harbor trial
  directory when one of them is in it, and each skipped copy gets an `atif_identical_copy`
  warning. Files that share a `session_id` but differ, or identical files in two trial
  directories, are still an error.
- `docs/schema.md` no longer says that the ATIF trial reward is dropped: since 0.6.0 it is the
  root's `score`.

## [0.7.0] - 2026-12-06

### Added

- `journeygraph check` rules for the evaluation score: `min_mean_score` (threshold; fails
  when no score is present) and `max_mean_score_drop` (regression against `--baseline`,
  absolute).
- `journeygraph diff` reports 95% intervals for the mean-score change: a Welch interval
  (`metrics.mean_score.interval`, and `mean_score_interval` per cohort) and a paired t-interval
  over the named cohorts on both sides (`metrics.mean_score.paired_interval`), which suits two
  runs of the same tasks. `diff.html` shows both. The Student t quantiles are computed with the
  standard library; there is still no runtime dependency.
- `journeygraph inspect` suggests the `score` field for a numeric column named like `score`,
  `reward`, or `grade` whose values all lie from 0 to 1, and reports such columns with the new
  `unit_interval` hint.
- `--atif-steps tool-call` for `--format atif`: reads trajectories that record one tool call
  per agent step, as the PLE competition kit writes them, without counting every tool call as
  a model inference. In the default mode such trajectories get an `atif_tool_call_steps`
  warning that suggests the option.

### Changed

- `analysis.json` is `schema_version` `1.4`: `scores` (overall and per cohort) adds `std`, the
  sample standard deviation of the scores, so a stored analysis can be compared with an
  interval. `diff.json` is `diff_schema_version` `1.3`.

  **Migration:** consumers that check `schema_version == "1.3"` must accept `1.4`, and
  `diff.json` consumers must accept `1.3`. A stored 0.6.0 `analysis.json` still compares; its
  Welch intervals are `null` because it has no `std`.

## [0.6.0] - 2026-12-05

### Added

- Experimental `--format atif` input for Agent Trajectory Interchange Format files written by
  the Harbor evaluation framework (`ATIF-v1.0` to `ATIF-v1.8`). A file or a Harbor job
  directory becomes one trace per trajectory: the agent, one `llm` step per model inference
  (`component` `chat`, model in metadata), and one `tool` step per tool call. Outcomes come from
  Harbor verifier rewards with `--success-threshold` (default `1.0`), and the task name goes into
  metadata `workflow`. Message, reasoning, argument, and tool-output content is never read.
  Trajectories without step timestamps are analyzed with ordering-only times and an
  `atif_synthetic_time` warning.
- `journeygraph diff` compares cohorts: `diff.json` has a `cohorts` section with, for each value
  of the `--cohort-key` metadata key, trace count, success among known outcomes, mean events per
  trace, and mean cost and tokens per trace on both sides, and `diff.html` has a Cohorts table.
  With `--cohort-key workflow` a comparison of two agent versions shows which task changed. Two
  new notable-change kinds, `cohort_success_rate_change` and `cohort_cost_per_trace_change`,
  follow the existing thresholds and minimum support and are reported only when there are at
  least two named cohort values.
- Optional event field `score`: an evaluation score of the trace from 0 to 1, such as a grader's
  reward. The last score in a trace applies. `analysis.json` adds a `scores` summary overall and
  per cohort, `report.html` shows the mean score, and `journeygraph diff` reports the mean score
  and its change overall and per cohort, with `score_change` and `cohort_score_change` notable
  changes at 0.05. `--format atif` sets the root score from the Harbor verifier reward when it
  lies between 0 and 1 (rounded to 12 decimals). Field mappings accept `score`. Older
  JourneyGraph versions drop the field with an `unknown_field_excluded` warning.

### Changed

- `analysis.json` is now `schema_version` `1.3` (adds the required `scores` section and per-cohort
  `scores`), and `diff.json` is `diff_schema_version` `1.2` (adds `cohorts`,
  `metrics.mean_score`, score counts in `metrics.present_counts`, and three notable-change
  kinds). Existing fields keep their names and meaning.

  **Migration:** consumers that check `schema_version == "1.2"` or validate `analysis.json`
  against a stored copy of the 1.2 schema must accept `1.3` (the packaged
  `analysis-v1.schema.json` describes it). `diff.json` consumers that check
  `diff_schema_version` must accept `1.2`. A stored 0.5.0 `analysis.json` can still be compared
  through the Python API; its mean scores are `null`.
- The optional `parquet` extra now accepts pyarrow 26 (`>=25.0.0,<27`); CI tests pyarrow
  26.0.1.

### Fixed

- `report.html` showed success in the Chronological paths and Cohorts tables as a raw
  fraction (`0.666667`) and outcomes as a Python mapping (`{'success': 2, ...}`). Both
  tables now show success among known outcomes as "2 of 3 (67%)", like the other
  sections, and outcomes as "success 2 · unknown 1". Percentages in `report.html` and
  `diff.html` no longer round a partial rate to 0% or 100% ("<1%", ">99%").

## [0.5.0] - 2026-12-02

### Changed

- OTLP GenAI inference and embedding spans now use the operation name as `component`
  (`chat`, `generate_content`, `text_completion`, `embeddings`) instead of the span name, which
  the GenAI conventions set to `{operation} {model}`. The model stays in metadata `model`. A
  comparison of two models now treats the model call as the same step instead of reporting one
  step removed and another added. `examples/google-adk-bigquery/to_journeygraph.sql` uses the
  same model-neutral name (`generate_content`).

  **Migration:** for OTLP input with `gen_ai.operation.name`, model-call categories and the
  paths through them change (for example `llm:generate_content gemini-x` becomes
  `llm:generate_content`). Re-run baselines with this version before `diff` or
  `check --baseline`. To compare models as separate groups, use `--cohort-key model`. Spans
  that name the step with `llm.model_name` (OpenInference) are unchanged.

### Added

- Added `examples/google-adk-bigquery`: a SQL query and export script that turn the events
  ADK's `BigQueryAgentAnalyticsPlugin` writes to BigQuery into canonical events, checked on a
  real table. `examples/google-adk/run_adk_agent.py` gains `--bigquery PROJECT.DATASET` to
  register the plugin. The example changes no package behavior.

## [0.4.0] - 2026-12-01

### Added

- Added `examples/agent-regression`: a seeded, standard-library simulator of a support agent
  with a known injected regression, a rules file, and the expected `diff` and `check` output.
  The data is synthetic and the example changes no package behavior.
- Added `examples/google-adk`: a Google ADK agent with a seeded, scripted model (no provider
  or credentials) whose OTLP spans are compared with `journeygraph diff`, including an
  injected regression. The example changes no package behavior.
- Added `examples/trustgraph-agents`: scripts that export TrustGraph's agent provenance graph
  (`urn:graph:retrieval`), convert it to canonical events, and split one export into the
  configurations being compared with `--sessions`. Includes a seeded synthetic generator and was
  checked against a local TrustGraph 3.0.0rc7 deployment. The example changes no package
  behavior.

### Changed

- The OTLP importers read OpenTelemetry GenAI attributes: `gen_ai.operation.name` sets
  `operation_type` for its well-known values (for example `execute_tool` → `tool`,
  `invoke_agent` → `agent`), `gen_ai.tool.name` and, on agent spans, `gen_ai.agent.name` fill
  `component`, and `gen_ai.agent.name` fills metadata `agent`. Traces from frameworks such as
  Google ADK, which mark every span INTERNAL, no longer import as all `internal`.
  `openinference.span.kind` still takes precedence.

  **Migration:** for OTLP input that carries `gen_ai.operation.name`, step categories change
  (for example `internal:execute_tool lookup` becomes `tool:lookup`), so node and path
  identities differ from 0.3.0. Re-run the baseline with 0.4.0 before comparing it with
  `diff` or `check --baseline`. Input without these attributes maps as before.

## [0.3.0] - 2026-11-08

### Added

- Added experimental `--mapping FILE` on `validate`, `analyze`, `diff`, and `check`: a
  declarative TOML field mapping converts JSON Lines, CSV, or Parquet records of any shape into
  canonical events before validation, with dotted source paths, constants, value maps, epoch
  timestamp units, and durations from a field or an end-minus-start pair. Unmapped source
  fields are ignored and counted in an `unmapped_source_fields_ignored` warning; metadata
  privacy rules apply unchanged. The Python API gains `mapping=` and `load_mapping`.
- Added `journeygraph inspect INPUT [--sample N] [--mapping-out PATH] [--show-values]`,
  which profiles a JSON Lines, CSV, or Parquet sample by path, type, and shape without
  printing values and writes a commented draft field mapping; required fields it cannot fill
  stay as `TODO` lines. `--show-values` opts in to short status, outcome, and operation-type
  tokens for drafting value maps.
- Added experimental `--preset langfuse-observations` and `--preset phoenix-spans` on
  `validate`, `analyze`, `diff`, and `check`: packaged field mappings for the documented
  Langfuse enriched observations export and Arize Phoenix REST span objects, plus
  `journeygraph presets [--show NAME]`. They follow vendor documentation checked on
  2026-11-08 and were not tested against real exports.
- Added the experimental `--preset langsmith-runs` for LangSmith run objects from
  `runs.query` / `POST /api/v2/runs/query`, and `[N]`/`[-1]` array indexes in mapping paths.
- Added the `utc_naive` timestamp unit to field mappings for `YYYY-MM-DD HH:MM:SS[.fraction]`
  values without an offset, read as UTC.
- Added experimental `--format otlp-proto` (one binary OTLP/HTTP `ExportTraceServiceRequest`)
  and `--format otlp-proto-file` (OpenTelemetry Collector file exporter `format: proto`,
  uncompressed and length-prefixed), decoded by a standard-library protobuf wire decoder
  with the existing OTLP mapping; no runtime dependency is added.

Compatibility: the analysis schema stays `1.2` and no existing command, option, exit code, or
canonical input changes behavior. New issue codes are `mapped_field_missing`,
`mapped_value_invalid`, `unmapped_source_fields_ignored`, `malformed_otlp_proto`,
`compressed_otlp_proto`, and `empty_otlp_proto_file`.

## [0.2.0] - 2026-11-08

### Added

- Added the experimental `--format otlp-jsonl` input for OpenTelemetry Collector file-exporter
  output (one `ExportTraceServiceRequest` per line), decoded with the existing OTLP mapping.
- Added `journeygraph diff BASELINE CANDIDATE`, which writes `diff.json` and `diff.html` with
  outcome, category, transition, path-variant, and metric differences, a Newcombe interval for
  the change in success, and up to 15 ranked notable changes.
- Added `journeygraph check INPUT --rules RULES.toml [--baseline ...] [--summary-md ...]`
  with threshold and regression rules; it exits with the new code `5` when a rule fails.
- Added `compare_files`, `write_comparison`, and `Comparison` to the Python API.
- Added path variants (`path_variants`) that group traces after collapsing consecutive repeated
  blocks of up to four categories, recurring two- and three-step sequences
  (`sequence_patterns`), and a `sequence_association` finding, with Path variants and Recurring
  sequences sections in the HTML report.
- Added `journeygraph analyze --outcome`, `--since`, and `--until` trace filters; the payload
  records them under `filters`, and `normalized.jsonl` contains only retained traces.
- Added ranked, reproducible key findings to `analysis.json` (`findings`) and to the top of
  `report.html`: outcome associations, error hotspots, duration and cost concentration, and
  retry prevalence, each with support, a baseline, a Wilson interval where applicable, and an
  association-only statement. `journeygraph analyze --min-support N` (default 3) controls
  eligibility.
- Added per-category error counts, duration/token/cost summaries, and visiting-trace outcomes
  to `nodes`, and containing-trace outcomes to `transitions`.
- Replaced the elliptical SVG layout with a deterministic layered left-to-right layout that
  routes long transitions around categories, colors categories by error-event rate and
  transitions by success among known outcomes, dashes return transitions, and includes a text
  legend. At most 60 categories are drawn.
- Added an "Operation categories" table to the HTML report.
- Added a pinned local OpenTelemetry Collector test-data harness, actual offline OpenInference
  and official OpenTelemetry Demo fixtures, per-file provenance, deterministic sanitization,
  disclosure checks, and semantic integration coverage. These samples are instrumented-demo
  evidence, not production traces or broad producer compatibility claims.
- Added strict provenance and upstream-pin schemas, one authoritative dependency/image manifest,
  an independently covered corpus checker, and installed-CLI acceptance of the instrumented
  OpenInference fixture.

### Changed

- The analysis schema version is now `1.2`. All 1.0 keys, identities, and orderings are
  unchanged. Nodes, transitions, and the top level gained required fields (`findings`,
  `path_variants`, `sequence_patterns`, `filters`); finding items carry `pattern_id` and
  `labels`, and `node_id` is `null` for sequence findings. Strict validators pinned to the 1.0
  schema must update; readers that ignore unknown fields need no change.

### Fixed

- Corrected the README demo outcome counts, which still described the pre-0.1.2 inference.

Migration: strict validators pinned to analysis schema `1.0` must accept schema `1.2`; readers
that ignore unknown fields need no change. CI scripts that treat every non-zero exit as an
input error should note that `journeygraph check` uses the new exit code `5` for failed rules.

## [0.1.2] - 2026-08-02

### Changed

- Classify traces without an explicit business outcome as `unknown` regardless of terminal
  event or span status; technical error events remain visible without inventing business
  failure or drop-off.
- Emit an `otlp_chronological_adjacency` warning for accepted OTLP datasets and label report
  paths, transitions, repetitions, returns, and error signals with neutral chronological terms.

Migration: workflows that relied on an omitted outcome becoming `failure` or `dropoff` must now
set that business outcome explicitly; otherwise the trace is reported as `unknown`.

## [0.1.1] - 2026-07-22

### Added

- Added native Windows Python 3.12 distribution and installed-CLI verification covering the
  exact wheel, CRLF and Unicode input, native paths, deterministic reports, and the packaged
  demo.
- Added a privacy-safe real-trace discovery protocol, strict metadata-only evidence schema,
  synthetic failed/successful run example, publication gate, and repository checks that reject
  private evidence examples or tracked files under `data/private/`.
- Prepared a secretless PyPI Trusted Publishing workflow that builds once, verifies exact
  distributions, publishes only through a protected OIDC job, and checks remote hashes plus a
  fresh install after an authorized future release.
- Added strict distribution identity/content checks, a deterministic SHA-256 release manifest,
  package metadata links for the changelog and security policy, and focused unit coverage.

### Fixed

- Excluded ambiguous allowlisted metadata fields when multiple source spellings normalize to the
  same output key, with a privacy-safe warning instead of silent last-value replacement.
- Mapped malformed CSV parser failures to the documented validation exit code and an actionable,
  sanitized format error.
- Preserved the resolved source path in Python API analyses so later working-directory changes
  cannot bypass input/artifact collision protection.

### Security

- Limited the publication credential surface to one environment-protected job with only
  `id-token: write`, no long-lived package token, and full commit-SHA pins for external actions.

## [0.1.0] - 2026-07-21

### Added

- Canonical `journeygraph.event/v1` event schema and immutable domain contracts.
- Local JSON Lines and CSV readers plus optional Parquet decoding.
- Experimental import of one uncompressed OTLP/HTTP JSON `ExportTraceServiceRequest` shape.
- Deterministic UTC ordering, duplicate handling, parent diagnostics, and outcome reconciliation.
- Metadata allowlisting with a permanent sensitive-key denylist and structured safe warnings.
- Stable SHA-256 aggregate node and exact-path identities.
- Weighted transitions, exact paths, entries, terminals, retries, return loops, failure points,
  drop-off points, outcomes, cohorts, and event-level duration/token/cost summaries.
- Local `validate`, `analyze`, and `demo` commands.
- Deterministic JSON and normalized JSONL, escaped static HTML, and standalone SVG reports.
- Guarded local artifact publication with overwrite, traversal, direct symlink-root, and input
  collision checks.
- Deterministic synthetic AI-agent demo data.
- Unit and black-box functional tests, strict typing, linting, branch coverage enforcement,
  package smoke checks, documentation checks, security tooling, mutation configuration, and a
  deterministic local benchmark harness.
- Architecture, schema, privacy, CLI, testing, contributing, conduct, security, changelog, and
  release documentation.

### Security

- Added contextual HTML/XML escaping, a restrictive static-report Content Security Policy, and
  adversarial injection coverage.
- Hardened case-insensitive input/artifact collision checks, UTF-8 and XML-safe Unicode
  handling, finite JSON serialization, and safe ordinal diagnostics that never echo rejected
  metadata keys.
- Preserved exact timezone-aware Parquet timestamps from seconds through nanoseconds, including
  pre-epoch values, while mapping schema and row-conversion failures to actionable format errors.
- Expanded the non-overridable metadata denylist for common account, customer, employee, user,
  and visitor identifier key names; arbitrary allowlisted values remain explicitly non-anonymous.
- Added dependency audit, static analysis, and tracked-file secret scanning to the repository
  quality interface.

### Known limitations

- OTLP/JSON import is experimental and supports only the documented protobuf JSON request shape
  and selected field mappings.
- Parquet requires the optional PyArrow dependency.
- Metadata filtering is key-based and does not anonymize allowlisted values, labels, identifiers,
  timestamps, or aggregates.
- Multi-file publication is not transactional, and hostile-input resource-exhaustion resistance
  is not claimed.
- JourneyGraph does not collect traces and does not provide hosted operation, real-time streaming,
  prediction, clustering, causal attribution, an LLM judge, or prompt optimization.

Version headings and release dates are added only for authorized release candidates and must
match the final published release.

[Unreleased]: https://github.com/GermanGerken/journeygraph/compare/v0.9.1...HEAD
[0.9.1]: https://github.com/GermanGerken/journeygraph/compare/v0.9.0...v0.9.1
[0.9.0]: https://github.com/GermanGerken/journeygraph/compare/v0.8.2...v0.9.0
[0.8.2]: https://github.com/GermanGerken/journeygraph/compare/v0.8.1...v0.8.2
[0.8.1]: https://github.com/GermanGerken/journeygraph/compare/v0.8.0...v0.8.1
[0.8.0]: https://github.com/GermanGerken/journeygraph/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/GermanGerken/journeygraph/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/GermanGerken/journeygraph/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/GermanGerken/journeygraph/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/GermanGerken/journeygraph/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/GermanGerken/journeygraph/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/GermanGerken/journeygraph/compare/v0.1.2...v0.2.0
[0.1.2]: https://github.com/GermanGerken/journeygraph/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/GermanGerken/journeygraph/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/GermanGerken/journeygraph/releases/tag/v0.1.0
