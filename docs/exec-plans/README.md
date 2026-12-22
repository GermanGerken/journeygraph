# Execution Plans

Significant features and architectural changes in JourneyGraph are developed from self-contained
execution plans. Each plan records its purpose, contract decisions, progress, and outcomes; its
status line says where the work stands.

## In progress

- [`real-trace-discovery.md`](real-trace-discovery.md): the privacy-safe evidence process for
  issue #5 (merged in #12). The process is in place; no partner or real export has been validated
  yet.
- [`harbor-compare.md`](harbor-compare.md): `journeygraph compare` for two Harbor jobs, planned for
  0.9.0. The import fix (#105), the job reader (#106), the statistics (#107), and the command (#108)
  are merged, and the check on public Harbor jobs is done (#110). The README and the example are
  written; the release is next.

## Completed

| Plan | What it delivered | Merged | Released |
| --- | --- | --- | --- |
| [`journeygraph-mvp.md`](journeygraph-mvp.md) | The v0.1 architecture, contracts, validation strategy, and release evidence | #1 | 0.1.0 |
| [`pypi-trusted-publishing.md`](pypi-trusted-publishing.md) | Secretless, exact-artifact PyPI publication for issue #4 | #11 | 0.1.1 |
| [`semantic-safety.md`](semantic-safety.md) | Missing outcomes stay `unknown`; the chronological-only OTLP boundary is visible | #19 | 0.1.2 |
| [`instrumented-trace-harness.md`](instrumented-trace-harness.md) | A reproducible, privacy-gated corpus from official OpenTelemetry and OpenInference instrumentation | #23 | test data only |
| [`readable-report.md`](readable-report.md) | Per-node and per-transition statistics, ranked findings, a layered graph (analysis schema 1.1) | #26 | 0.2.0 |
| [`path-variants.md`](path-variants.md) | Path variants, recurring sequences, trace filters (analysis schema 1.2) | #27 | 0.2.0 |
| [`diff-and-check.md`](diff-and-check.md) | `journeygraph diff` and `journeygraph check`; amended for cohorts (#51), the evaluation score (#52), score intervals and rules (#57), and duration and cost intervals (#80) | #28 | 0.2.0; cohort and score amendments 0.6.0; score intervals and rules 0.7.0; duration and cost intervals 0.8.0 |
| [`collector-jsonl.md`](collector-jsonl.md) | The `otlp-jsonl` input for Collector file-exporter output | #29 | 0.2.0 |
| [`field-mapping.md`](field-mapping.md) | Declarative TOML field mappings (`--mapping`) | #31 | 0.3.0 |
| [`inspect-command.md`](inspect-command.md) | `journeygraph inspect`: describe an export and draft a mapping; amended for the `score` field (#58) | #33 | 0.3.0; score amendment 0.7.0 |
| [`vendor-presets.md`](vendor-presets.md) | Packaged Langfuse and Arize Phoenix mappings; amended for Langfuse `EVENT` durations (#92) | #34 | 0.3.0; `EVENT` durations 0.8.1 |
| [`langsmith-preset.md`](langsmith-preset.md) | The LangSmith runs preset and array indexes in mapping paths; amended for `INTERRUPTED` and `CANCELLED` runs (#93) | #36 | 0.3.0; run statuses 0.8.1 |
| [`otlp-protobuf.md`](otlp-protobuf.md) | Binary OTLP protobuf input through a standard-library decoder | #36 | 0.3.0 |
| [`genai-model-neutral-component.md`](genai-model-neutral-component.md) | One model-neutral component for GenAI inference spans | #47 | 0.5.0 |
| [`atif-import.md`](atif-import.md) | The `atif` input for Harbor agent trajectories; amended for one tool call per agent step (#59), identical exported copies (#69), continued trajectories (#98), subagents referenced from system steps (#99), and graded trials with exceptions (#105) | #50 | 0.6.0; tool-call steps 0.7.0; identical copies 0.8.0; continued trajectories and system-step subagents 0.8.2; graded trials with exceptions unreleased |
