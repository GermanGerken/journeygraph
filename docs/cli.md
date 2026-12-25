# CLI and Python API

Every command operates on local files. There is no stdin, URL, collector, server, account, or
network input mode. To compare two Harbor jobs, start with [Compare](#compare); it needs no
options.

## Installation

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install journeygraph
```

Optional Parquet decoding requires:

```bash
python -m pip install 'journeygraph[parquet]'
```

Repository contributors should use `make setup`, which creates the editable development
environment and installs the pinned quality tools described in [Testing and Quality](testing.md).

The installed version is available with:

```bash
journeygraph --version
```

## Format selection and maturity

| Format | Selection | Maturity and boundary |
| --- | --- | --- |
| JSON Lines | `--format jsonl` or `.jsonl`/`.ndjson` auto-detection | Stable canonical input; one event object per line. |
| CSV | `--format csv` or `.csv` auto-detection | Stable canonical scalar input; `metadata.<key>` columns. |
| Parquet | `--format parquet` or `.parquet`/`.pq` auto-detection | Optional canonical input through PyArrow; not installed by default. |
| OTLP/JSON | explicit `--format otlp-json` only | Experimental importer for one uncompressed official OTLP/HTTP JSON trace request shape. |
| OTLP JSON Lines | explicit `--format otlp-jsonl` only | Experimental importer for Collector file-exporter output: one request object per non-empty line, same mapping as OTLP/JSON. |
| OTLP protobuf | explicit `--format otlp-proto` only | Experimental importer for one binary `ExportTraceServiceRequest` (an OTLP/HTTP protobuf body), same mapping. |
| OTLP protobuf file | explicit `--format otlp-proto-file` only | Experimental importer for Collector file-exporter `format: proto` output: uncompressed, 4-byte big-endian length-prefixed messages. |
| ATIF | explicit `--format atif` only | Experimental importer for Agent Trajectory Interchange Format files (Harbor): one trajectory file, or a directory whose `trajectory.json` files are read as one trace each. `--success-threshold REWARD` (default `1.0`) turns a Harbor verifier reward into `success` or `failure`. `--atif-steps tool-call` reads trajectories that record one tool call per agent step (as the PLE competition kit writes them). Both are usage errors with other formats. See [ATIF import](schema.md#experimental-atif-import). |

Auto-detection is extension-based. `.json` is intentionally ambiguous and is not inferred as
OTLP. See [Data and Analysis Schemas](schema.md) for exact contracts and upstream OTLP sources.

### Field mappings

`--mapping FILE` (on `validate`, `analyze`, `diff`, and `check`) reads JSON Lines, CSV, or
Parquet records in any shape and builds canonical events from a declarative TOML mapping
before validation:

```bash
journeygraph validate export.jsonl --mapping mapping.toml --normalized-out events.jsonl
journeygraph analyze export.jsonl --mapping mapping.toml --output-dir report
```

With a mapping, CSV and Parquet need no canonical column names, and `metadata.*` CSV columns
are ordinary columns. `validate --normalized-out` writes the mapped canonical events, which is
the recommended way to check a new mapping. A mapping cannot be combined with OTLP formats
(usage error, exit code `2`); an invalid mapping document is a usage error and an unreadable
mapping file an I/O error (exit code `3`). Source values that cannot be mapped are validation
errors that name the record location and the source path, never the value. The document
format is specified in [Field mappings](schema.md#field-mappings).

### Presets

`--preset NAME` (mutually exclusive with `--mapping`) applies a packaged, experimental
mapping for a documented vendor export shape:

| Preset | Input |
| --- | --- |
| `langfuse-observations` | Langfuse enriched observations export (`observations_v2/`) as JSON Lines. |
| `langsmith-runs` | LangSmith run objects from `runs.query` / `POST /api/v2/runs/query`, one per line. |
| `phoenix-spans` | Arize Phoenix span objects in the REST API shape, one per line. |

```bash
journeygraph analyze observations.jsonl --preset langfuse-observations --output-dir report
journeygraph presets
journeygraph presets --show phoenix-spans > my-mapping.toml
```

`journeygraph presets` lists each preset with its source documentation and the date it was
checked; `--show NAME` prints its TOML to copy and adapt into a `--mapping` file. Presets
follow vendor documentation only and were not tested against real exports; see
[Vendor presets](schema.md#vendor-presets). An unknown preset name, or `--preset` with
`--mapping` or an OTLP or ATIF format, is a usage error (exit code `2`).

## Validate

```text
journeygraph validate INPUT
    [--format auto|jsonl|csv|parquet|otlp-json|otlp-jsonl|otlp-proto|otlp-proto-file|atif]
    [--success-threshold REWARD] [--atif-steps inference|tool-call]
    [--mapping FILE | --preset NAME]
    [--allow-metadata-key KEY ...]
    [--normalized-out PATH]
    [--force]
```

Example:

```bash
journeygraph validate traces.jsonl \
  --normalized-out accepted.jsonl
```

Validation decodes, validates, orders, deduplicates, reconciles outcomes, and filters metadata.
It prints accepted event/trace/warning counts. Without `--normalized-out`, it writes no file.

`--allow-metadata-key` is repeatable and extends the operational allowlist. It cannot override
the sensitive-key denylist. The normalized file follows the same privacy policy.

An existing normalized output is not replaced unless `--force` is supplied. The output may
not collide with the input file.

## Inspect

```text
journeygraph inspect INPUT
    [--format auto|jsonl|csv|parquet]
    [--sample N]
    [--mapping-out PATH]
    [--show-values]
    [--force]
```

Example:

```bash
journeygraph inspect export.jsonl --mapping-out mapping.toml
journeygraph validate export.jsonl --mapping mapping.toml --normalized-out events.jsonl
```

`inspect` profiles the first `N` records (default `1000`) of a JSON Lines, CSV, or Parquet
file in any shape. It prints one line per source leaf path with the number of records that
contain it, how many are null, the observed types, shape hints (`identifier`, `rfc3339`,
`numeric`, `unit_interval` for numbers that all lie from 0 to 1, `epoch_s`, `epoch_ms`,
`epoch_us`, `epoch_ns`, `empty_object`), a bucketed distinct-value count (`1`, `2-10`,
`11-100`, `>100`), and the canonical field it suggests. It then lists required fields it could
not fill. It prints no source value.

`--mapping-out` writes a commented draft [field mapping](schema.md#field-mappings). Every
entry is a deterministic heuristic based on path names and value shapes, and required fields
without a candidate stay as `# ... TODO` lines, so an incomplete draft fails `validate` until
it is finished. Review every line before use. The draft is not replaced without `--force` and
cannot overwrite the input.

`--show-values` is an explicit opt-in. For the paths suggested as `status`, `outcome`, and
`operation_type` only, it lists up to 20 distinct observed tokens made of letters, digits,
`_`, `.`, `:`, and `-` (at most 64 characters) and drafts `[values.*]` tables from them.
Tokens it cannot classify are left as `TODO` comments. Free text never qualifies.

Inspection is advisory: incomplete suggestions do not fail the command. Invalid options and
unreadable input are exit code `2`, I/O errors `3`, and an output conflict `4`.

## Analyze

```text
journeygraph analyze INPUT --output-dir DIR
    [--format auto|jsonl|csv|parquet|otlp-json|otlp-jsonl|otlp-proto|otlp-proto-file|atif]
    [--success-threshold REWARD] [--atif-steps inference|tool-call]
    [--mapping FILE | --preset NAME]
    [--allow-metadata-key KEY ...]
    [--cohort-key KEY]
    [--min-support N]
    [--outcome OUTCOMES ...]
    [--since TIMESTAMP]
    [--until TIMESTAMP]
    [--force]
```

Example:

```bash
journeygraph analyze traces.jsonl \
  --output-dir journeygraph-report \
  --cohort-key environment
```

The cohort key defaults to `cohort`. Analysis automatically allows the selected cohort key,
subject to the permanent sensitive-key policy. A trace with no retained value appears in the
missing cohort; a trace with multiple values is assigned its first chronological value and is
included in the conflict count.

`--min-support N` sets the minimum number of traces or events behind a ranked key finding
(default `3`). It must be a positive integer; any other value is a usage error with exit code
`2`. The value is recorded in `analysis.json` under `findings.config.min_support`. It also
sets the minimum number of traces for a published recurring sequence.

Trace filters apply after validation and before analysis:

- `--outcome success,failure` (comma-separated or repeated) keeps traces whose reconciled
  outcome is listed; allowed values are `success`, `failure`, `handoff`, `dropoff`, `unknown`.
- `--since` and `--until` take ISO 8601 timestamps with an explicit offset or `Z`. A trace is
  kept when its first event is at or after `since` and strictly before `until`.

Invalid values are usage errors (exit code `2`). Filters that keep no trace, or a window whose
`since` is not before `until`, are validation errors (exit code `2`); no artifacts are written.
`normalized.jsonl` contains only the retained traces, and `analysis.json` records the filters
and trace counts under `filters`.

On success the directory contains:

| File | Contents |
| --- | --- |
| `analysis.json` | Versioned deterministic graph and analytics payload. |
| `normalized.jsonl` | Privacy-filtered canonical events. |
| `report.html` | Static escaped local report; no executable JavaScript or remote dependency. |
| `graph.svg` | Standalone escaped aggregate graph. |

The target must be empty unless `--force` is supplied. Force allows JourneyGraph to replace
its fixed artifact names in a non-empty directory; unrelated files are not removed.

## Demo

```text
journeygraph demo [--output-dir DIR] [--force]
```

Example:

```bash
journeygraph demo --output-dir journeygraph-demo
```

The demo uses packaged deterministic synthetic AI-agent events. It writes the four standard
artifacts plus `demo-traces.jsonl`. It needs no network, account, API key, or model.

The default output directory is `journeygraph-demo`. As with analysis, a non-empty directory
requires `--force`.

## Compare

```text
journeygraph compare BASELINE CANDIDATE
    [--agent NAME] [--model NAME] [--reward KEY]
    [--json PATH] [--markdown PATH] [--force]
```

Example:

```bash
journeygraph compare jobs/old jobs/new
```

Compares two [Harbor](https://github.com/harbor-framework/harbor) jobs that ran the same tasks and
says for success, cost, agent time, and tokens whether the difference is more than noise. The output
for the synthetic jobs of [examples/harbor-compare](../examples/harbor-compare/README.md):

```text
baseline: old, 36 trials, agent my-agent 1.4.0, model lab/model-x
candidate: new, 36 trials, agent my-agent 1.5.0, model lab/model-x
12 common tasks

             baseline   candidate   change     95% interval   verdict
success          0.50        0.57    +0.07   -0.18 to +0.32   can't tell
cost           $0.239      $0.310     +27%     +12% to +44%   changed: higher
agent time       154s        183s     +16%    +1.4% to +32%   possible change: longer
tokens          64.6k       83.8k     +27%     +11% to +44%   changed: higher

- Not counted: 4 of 36 candidate trials (EnvironmentStartTimeoutError: 4). Every finished baseline
  trial counts.
- Baseline and candidate are averages over the common tasks. For cost, time, and tokens, the change
  is that of a typical task (geometric mean).
- A comparison of this size finds a change of 35 points in success or 20% in agent time in 4 of 5
  cases. To check for a smaller change, plan a larger comparison and run it once. Adding runs until
  something shows up finds changes that are not there.
```

**Input.** Each side is a job directory, a directory with several job directories, or one trial
directory. Only the trials' `result.json` files are read, so agents that write no trajectory work
too. Trials that did not finish, results that cannot be read, and copies of a trial are reported as
warnings.

- `--agent` and `--model` choose the trials of a job that ran several; without them such a job is an
  error that lists the names. A job that ran only one agent or model stays as it is, so one side can
  be another agent. The provider of a model may be left out: `m-1` selects `lab/m-1`.
- `--reward` names the verifier's reward that is the result. The default is `reward`, or the only
  one there is.

**Which trials count.** Harbor's own rule: `reward_valid` when the result has it, else a recorded
reward counts unless the exception is one that Harbor attributes to the environment, the provider,
or the verifier. A trial that reached the agent timeout and was graded counts; one that was not
graded is listed as `AgentTimeoutError without a reward`. The trials that do not count are left out
of every metric, and the output names their number and exception types per side. Look at that line
first: when the new version breaks more trials, its averages cover only the ones that worked.

The mean in a job's own `result.json` can be lower. Harbor before 0.26.0 counted a trial without a
reward as 0; later versions leave it out, as `compare` does. That mean is also taken over trials,
while `compare` gives every task the same weight.

**Which tasks count.** Tasks are matched by dataset and name. Harbor names a dataset after its
folder or its registry entry, and records none for a task that was run on its own, so one dataset
can have two names. When each job ran one dataset and the names differ, tasks are matched by name
alone, and a warning gives both names. Tasks without a trial that counts on both sides are left out
and named. A common task whose checksum differs is kept with a warning.

**Metrics.**

| Metric | From each trial | Change |
| --- | --- | --- |
| success, or the reward's name when it is not 0 or 1 | the verifier's reward | difference |
| cost | the cost that the agent reported | ratio |
| agent time | the agent's run, without environment setup and verification | ratio |
| tokens | input (cached tokens included) plus output | ratio |

The trials of a task are averaged first, so every task has the same weight. A ratio is the typical
one, the geometric mean over tasks. It can differ from the ratio of the two averages, in which large
tasks weigh more; when the averages tell another story, a note says so. A metric that some counted
trial did not record has no verdict, because trials that break or time out lose their values more
often than others.

**Verdicts.**

| Verdict | Meaning |
| --- | --- |
| `changed` | The difference holds after a correction for testing several metrics at once (Holm, 5%). |
| `possible change` | Only the metric's own 95% interval excludes "no difference". |
| `can't tell` | The data fit both a change and none. This does not mean that nothing changed. |
| `no verdict` | Fewer than 10 common tasks for success or 5 for the others, or values are missing or zero. A note under the table gives the reason. |

The intervals are paired t-intervals over tasks, for ratios on the logarithms with a correction for
their bias. With one trial per task the spread between runs is unknown, and a note says what was
assumed. The verdicts are about these tasks: they do not say what caused a change or how the agent
does on others.

**Output.** The exit code is `0` for every verdict; use [`check`](#check) to fail a build. `--json`
writes the comparison with `compare_schema_version: "1.1"`, including the p-values and every task
that was left out. Its `tasks.dataset_names` is `null`, or holds both names when tasks were matched
by name alone; the listed tasks then have no `source`. `--markdown` writes the same table and notes,
for example for a CI job summary. Existing files need `--force`. When both jobs have trajectories,
the last lines give the [`diff`](#diff) command that shows which steps changed. It compares all
tasks together: with `--cohort-key workflow`, `diff` would also list each task whose success moved,
which with a few attempts per task is mostly noise.

Names of tasks, datasets, agents, models, and exception types come from the job files and appear in
the output. Exception messages, tracebacks, prompts, and agent output are not used.

## Diff

```text
journeygraph diff BASELINE CANDIDATE --output-dir DIR
    [--format auto|jsonl|csv|parquet|otlp-json|otlp-jsonl|otlp-proto|otlp-proto-file|atif]
    [--success-threshold REWARD] [--atif-steps inference|tool-call]
    [--mapping FILE | --preset NAME]
    [--allow-metadata-key KEY ...]
    [--cohort-key KEY]
    [--min-support N]
    [--outcome OUTCOMES ...] [--since TIMESTAMP] [--until TIMESTAMP]
    [--force]
```

Example:

```bash
journeygraph diff last-week.jsonl this-week.jsonl --output-dir release-diff
```

Both inputs are analyzed with identical options, then compared. The command writes
`diff.json` (`diff_schema_version: "1.4"`) and a static, escaped `diff.html`, and prints each
notable change. The comparison covers outcome rates, success among known outcomes with a 95%
Newcombe interval for the difference, categories (added, removed, common; trace share, error
rate, p95 duration, success), transitions, path variants, cohorts, and mean score, cost,
tokens, and duration.

When events carry a `score` (an evaluation score from 0 to 1, such as a grader's reward), the
comparison reports the mean per-trace score overall (`metrics.mean_score`) and per cohort
(`mean_score`, `mean_score_delta`). Unlike success among known outcomes, it does not depend on a
success threshold, so a partial-credit change from 0.296 to 0.313 is a +0.017 score change, not a
failure turning into a success.

Two 95% intervals come with the overall mean-score change:

- `metrics.mean_score.interval`: a Welch interval for the difference of the two means (unpaired),
  from each side's score count, mean, and standard deviation. Per cohort the same interval is
  `mean_score_interval`.
- `metrics.mean_score.paired_interval`: a paired t-interval over the named cohorts present on both
  sides, using each cohort's mean-score change. Use it when both runs cover the same tasks or
  workflows (`--cohort-key workflow`): pairing removes the spread between tasks, which the
  unpaired interval counts as noise. Each cohort counts once, so its mean difference can differ
  from the overall delta when cohorts have different trace counts.

Each interval is `null` below two values (two scored traces per side, or two paired cohorts) or
when no value varies. Bounds are clipped to [-1, 1]. Intervals describe sampling uncertainty under
the usual t-interval assumptions; with a handful of tasks they are wide, which is the point.

Duration and cost get the same intervals, from one value per trace:

- `metrics.trace_wall_ms`: mean wall time per trace, from the first event start to the last event
  end. Parallel events (for example tool calls that run at once) count once, so this is the time
  a user or a CI budget waits for.
- `metrics.trace_work_ms`: mean work done per trace, the summed self time of its events. An
  event's self time is its duration minus the time its child events (those naming it as
  `parent_step_id`) run inside it, so an agent span that wraps its tool spans, as in OpenTelemetry
  traces, is not counted twice, while a planning step that only precedes its children keeps its
  whole duration. Parallel events each count, so with parallel tool calls work can grow while wall
  time shrinks.
- `metrics.mean_cost_per_trace`: mean supplied cost per trace. Its intervals need a cost on every
  trace; otherwise they are `null`.

Each has `interval` (Welch), `paired_interval` (over the named cohorts on both sides, using each
cohort's mean), and `paired_ratio`: the typical candidate/baseline ratio (geometric mean of the
per-cohort ratios, with a paired t-interval on their logarithms), so 1.41 reads as 41% more. These
bounds are not clipped. `duration_p50_ms` and `duration_p95_ms` stay percentiles over events.
`diff.html` names the number of cohorts behind each paired interval and flags one over fewer than
3: with 2 pairs the interval rests on one degree of freedom.

Which interval `diff.html` shows first:

- Duration and cost with cohorts on both sides: the paired ratio, then the change with its paired
  interval. Per-task costs and durations are often very unequal, and a few expensive tasks can
  make the t-interval on their differences too narrow; the interval on log ratios is much less
  affected. When cohorts have fewer than 3 traces (median, on either side), the ratio is labelled
  "fewer than 3 traces per cohort, can drift for large changes": it is taken over per-cohort
  means, and the mean of logs of noisy one- or two-run means can drift from the log of the ratio
  over many runs when the change is large. Compare it with the paired difference that follows.
- Mean score with cohorts on both sides: the paired interval, then the Welch interval labelled
  unpaired. When both runs cover the same tasks, the Welch interval counts the spread between
  tasks as noise, so it is much wider and rarely shows a real change.
- Without cohorts on both sides: the Welch interval, labelled unpaired.

`diff.json` keeps all three intervals unchanged.

Cohorts group traces by the metadata key `--cohort-key` (default `cohort`), so
`--cohort-key workflow` compares each task or workflow on its own. For each cohort value the
`cohorts` section reports the status (added, removed, common) and, per side, trace count,
known outcomes, success among known outcomes, mean score, mean events per trace, and mean supplied
cost and tokens per trace, with the success and events-per-trace deltas and the relative cost change.
Traces without the key form one cohort with value `null`.

```bash
journeygraph diff gate-off.jsonl gate-on.jsonl --output-dir gate-diff \
  --cohort-key workflow --min-support 1
```

Notable changes (at most 15) are emitted when success among known outcomes moves by at least 5
percentage points, the mean score moves by at least 0.05 (with at least `--min-support` scored
traces on both sides), a category appears or disappears in at least `--min-support` traces, a
category's trace share or error-event rate moves by at least 10 points, a path variant's share
moves by at least 10 points, or mean cost per trace or event p95 duration changes by at least
20%. With at least two named cohort values, a cohort present on both sides also produces a
change when its success among known outcomes moves by at least 5 points (with at least
`--min-support` known outcomes on both sides), its mean score moves by at least 0.05 (with at
least `--min-support` scored traces on both sides), or its mean cost per trace changes by at least 20%
(with at least `--min-support` traces on both sides); traces without the cohort key never do.
Changes describe differences between two samples, not their causes.

## Check

```text
journeygraph check INPUT --rules RULES.toml
    [--baseline BASELINE]
    [--summary-md PATH]
    [analysis options as for analyze]
    [--force]
```

Example rules:

```toml
[thresholds]
min_success_rate = 0.8          # success among known outcomes
max_failure_rate = 0.1          # failure among known outcomes
max_unknown_rate = 0.5          # unknown outcomes among traces
max_error_event_rate = 0.05     # error events among events
max_mean_cost_per_trace = 0.05  # supplied cost; fails when no cost is present
max_p95_duration_ms = 5000      # global event p95
min_mean_score = 0.6            # mean per-trace score; fails when no score is present

[regressions]                    # requires --baseline
max_success_rate_drop = 0.05
max_error_event_rate_increase = 0.02
max_mean_cost_per_trace_increase = 0.25   # relative
max_mean_score_drop = 0.05      # absolute drop of the mean score
forbid_new_categories = true
```

The command prints `PASS` or `FAIL` per rule and a total, and exits `5` when any rule fails. A
rule whose observation is unavailable (for example, no cost values) fails explicitly. The
relative cost regression passes when cost is zero on both sides and fails when only the
baseline is zero.
`--summary-md` writes a Markdown table; an existing file is replaced only with `--force`.
GitHub Actions creates `$GITHUB_STEP_SUMMARY` before each step, so writing to it directly
requires `--force`; without it the rules are still printed but the command exits with code
`4`. Unknown tables or rules, wrong types, and regression
rules without `--baseline` are usage errors (exit code `2`).

## Exit codes and streams

| Code | Meaning |
| --- | --- |
| `0` | Success, including success with data-quality or privacy warnings and every `compare` verdict. |
| `1` | Unexpected internal failure, interrupt, or broken output stream. |
| `2` | CLI usage, selected-format, decode, or canonical validation error. |
| `3` | Input/output filesystem failure. |
| `4` | Unsafe path, overwrite refusal, or input/output collision. |
| `5` | `check` evaluated the rules and at least one failed. |

Stable success information and warnings are printed to stdout. Actionable errors are printed
to stderr. Ordinary user-input failures do not emit Python tracebacks.

## Output-path behavior

JourneyGraph rejects:

- an explicit output path containing a `..` component;
- an output root that is itself a symbolic link;
- a normalized output that resolves or aliases to the input file, including a
  case-insensitive filesystem alias;
- an analysis artifact that resolves or aliases to the input file;
- an existing output file without `--force`;
- a non-empty analysis directory without `--force`;
- an output-directory path that exists but is not a directory.

Each file is written through a temporary sibling and replaced atomically where supported.
The complete multi-file directory is not transactional; see [Privacy and Threat Model](privacy.md).

## Warnings and errors

Warnings do not block output. Common warnings include:

- input rows reordered chronologically;
- equal timestamps ordered by `step_id`;
- exact duplicate events removed;
- missing explicit business outcomes classified as `unknown`;
- OTLP paths and transitions limited to chronological adjacency rather than parent-aware
  control flow;
- missing, cross-trace, or time-inconsistent parents;
- disconnected parent structures;
- unknown valid operation types;
- excluded unknown, nested, oversized, non-finite, or sensitive metadata;
- high-cardinality operation/component categories.

Blocking errors include missing required fields, malformed identifiers or timestamps, invalid
status/outcome/schema values, negative or non-finite metrics, conflicting duplicate identities,
parent cycles, malformed format structure, and empty input.

Issue messages contain a code, safe location, explanation, and corrective hint. They are
designed not to echo input values.

## Python API

The supported composition surface is:

```python
from journeygraph.api import (
    analyze_file,
    compare_files,
    compare_jobs,
    validate_file,
    write_analysis,
)

dataset = validate_file("traces.jsonl", input_format="jsonl")
analysis = analyze_file(
    "traces.jsonl",
    input_format="jsonl",
    cohort_key="cohort",
)
artifacts = write_analysis(analysis, "journeygraph-report")
```

### `validate_file`

```python
validate_file(
    input_path,
    *,
    input_format="auto",
    allow_metadata_keys=(),
) -> NormalizedDataset
```

Returns immutable accepted events, grouped traces, warnings, the selected input format, and
the original record count. It does not write output.

### `analyze_file`

```python
analyze_file(
    input_path,
    *,
    input_format="auto",
    cohort_key="cohort",
    allow_metadata_keys=(),
) -> Analysis
```

Returns an `Analysis` containing the normalized dataset, deterministic report mapping, and
resolved input path. Resolving the path at analysis time preserves input/artifact collision
protection if the process later changes its working directory. Passing `cohort_key=None` through
the Python API disables cohort grouping.

### `write_analysis`

```python
write_analysis(
    analysis,
    output_dir,
    *,
    force=False,
    extra_files=None,
) -> AnalysisArtifacts
```

Publishes the standard artifact set. `extra_files`, when used by an integration, accepts only
plain unique filenames and cannot replace a standard artifact name.

### `compare_jobs`

```python
compare_jobs(
    baseline_path,
    candidate_path,
    *,
    agent=None,
    model=None,
    reward=None,
) -> dict[str, object]
```

Compares two Harbor job directories and returns the payload that `compare --json` writes. Ratios are
factors: a `change` of `1.32` is 32% more. A metric without a verdict has a `reason`: `few_tasks`,
`missing_values`, or `zero_values`.

The functions and `Analysis` dataclass exported by `journeygraph.api`, with the signatures
shown above, are the documented composition surface for version 0.1. Other module import
paths, exception classes, dataclass constructors, and underscore-prefixed functions are not
currently a compatibility promise.

## Interpretation limits

Path/outcome and cohort/outcome differences are associations. JourneyGraph does not perform
causal inference, clustering, prediction, quality judging, or prompt optimization. Missing
telemetry remains missing; cost values are summarized as supplied and are not recalculated
from provider pricing.
