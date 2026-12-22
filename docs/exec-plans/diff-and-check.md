# Diff and Check ExecPlan

This living plan implements Stage 3 of the product roadmap: answer "what changed after the
release?" and let teams gate CI or evaluation runs on journey-level rules. It adds a
`journeygraph diff` command that compares two exports and a `journeygraph check` command that
evaluates declarative thresholds. It reuses the existing analysis payload (schema 1.2) and does
not change ingestion, normalization, identities, or the privacy boundary.

Status: **implemented and merged in #28; released in 0.2.0.** Amended by #51 (cohorts) and
#52 (evaluation score), released in 0.6.0, and by #57 (score intervals and score rules),
released in 0.7.0, and by #80 (duration and cost intervals), released in 0.8.0. Approved by
the owner on 2026-11-08 as part of the product roadmap.

## Purpose and observable outcome

The north-star scenario is: "I shipped a new agent version. Show me in two minutes which paths
became more common, where retries, errors, or cost grew, and which steps are associated with
failures." Today a user must run two analyses and compare JSON by hand.

After this plan:

- `journeygraph diff BASELINE CANDIDATE --output-dir DIR` writes `diff.json` and a static
  `diff.html` comparing outcomes, categories, transitions, path variants, and metrics, plus a
  ranked list of notable changes;
- `journeygraph check INPUT --rules rules.toml [--baseline BASELINE]` evaluates absolute
  thresholds and, with a baseline, regression limits; it prints one line per rule, can write a
  Markdown summary (for example to `$GITHUB_STEP_SUMMARY`), and exits with code `5` when any
  rule fails.

## Scope and non-goals

In scope: a pure `journeygraph.analytics.compare` module, a pure `journeygraph.analytics.rules`
module, the two commands, a static diff renderer, documentation, and tests.

Out of scope: a hosted service, a GitHub Action package (the Markdown summary makes a workflow
step trivial; a packaged Action can follow), statistical significance testing beyond reported
intervals, graph-diff SVG, and releases.

## Contract decisions

### Comparison payload (`journeygraph.diff`, `diff_schema_version: "1.0"`)

`compare_analyses(baseline, candidate, min_support)` consumes two analysis payloads and returns:

- `config`: `min_support` and both payloads' `schema_version`.
- `totals`: baseline and candidate trace and event counts.
- `outcomes`: per outcome, baseline rate, candidate rate, and delta; plus `known_success`:
  success among known outcomes for both sides, the delta, and a 95% Newcombe hybrid score
  interval for the difference (`candidate - baseline`), built from Wilson intervals.
- `categories`: the union of node IDs with `status` (`added`, `removed`, `common`), and for each
  side the trace share (`trace_count / traces`), error-event rate, p95 duration, and
  known-outcome success among visiting traces, with deltas where both sides exist.
- `transitions`: the union of `(source, target)` with status and trace shares.
- `variants`: the union of variant IDs with status, labels, and trace shares.
- `metrics`: mean cost per trace, mean total tokens per trace, and global p50/p95 duration for
  both sides with absolute and relative deltas (`null` when undefined).
- `changes`: at most 15 ranked notable changes (below).

Lists are ordered by identity; rates use the existing 12-digit rounding.

### Notable changes

| Kind | Emitted when |
| --- | --- |
| `success_rate_change` | Known-outcome success differs by at least 0.05 and both sides have at least `min_support` known outcomes. |
| `category_added` / `category_removed` | A category appears only on one side in at least `min_support` traces. |
| `category_share_change` | A common category's trace share changes by at least 0.10, with at least `min_support` traces on one side. |
| `category_error_rate_change` | A common category's error-event rate changes by at least 0.10, with at least `min_support` events on both sides. |
| `variant_share_change` | A variant's trace share changes by at least 0.10 (including new or vanished variants), with at least `min_support` traces on one side. |
| `cost_per_trace_change`, `duration_p95_change` | The relative change is at least 20% and both sides have at least `min_support` present values. |

Ranking: kind order as listed, then absolute effect descending, then identity. Statements are
fixed English templates and describe observed differences between two samples, never causes.

### Rules (`check`)

Rules are TOML, parsed with the standard-library `tomllib`:

```toml
[thresholds]
min_success_rate = 0.8          # success among known outcomes
max_failure_rate = 0.1          # failure among known outcomes
max_unknown_rate = 0.5          # unknown among all traces
max_error_event_rate = 0.05     # error events among all events
max_mean_cost_per_trace = 0.05  # supplied cost; fails when no cost is present
max_p95_duration_ms = 5000      # global event p95

[regressions]                    # requires --baseline
max_success_rate_drop = 0.05
max_error_event_rate_increase = 0.02
max_mean_cost_per_trace_increase = 0.25   # relative
forbid_new_categories = true
```

Unknown tables or keys, wrong types, and `[regressions]` without `--baseline` are usage errors
(exit code `2`). Each rule reports `name`, `passed`, `observed`, `limit`, and a message. Rules
are evaluated in a fixed order and only from analysis payloads, so a stored `analysis.json`
could be checked the same way. A per-trace retry rule was considered and deferred: the payload
reports retries per category, and traces with retries in several categories cannot be
de-duplicated from it.

Exit codes: `0` all rules passed, `5` at least one rule failed; existing codes are unchanged.
`--summary-md PATH` writes (or with `--force` replaces) a Markdown table; `-` is not
supported, to keep file semantics explicit.

## Test strategy

- Unit: comparison of hand-built payloads (added/removed/common, shares, deltas, Newcombe
  interval against a published example, change thresholds and ranking, missing metrics);
  rule parsing errors and each rule at, below, and above its limit.
- Functional (installed CLI): `diff` on two fixtures with hand-computed changes and byte-stable
  artifacts; `check` passing, failing (exit 5), regression rules with a baseline, Markdown
  summary, and usage errors.

## Acceptance criteria

- [x] `diff` writes `diff.json` and `diff.html` with the documented content; HTML is static and
  escaped with the same CSP as `report.html`.
- [x] `check` evaluates thresholds and regressions with exit codes 0, 2, and 5.
- [x] `make verify` passes with coverage at or above 90%.
- [x] README, CLI, architecture docs, and changelog are updated.

## Progress

- [x] 2026-11-08: Branched `feat/diff-check` from `feat/path-variants`.
- [x] Comparison, notable changes, rules, both commands, renderer, docs, tests.

## Decision log

- **Compare payloads, not datasets.** `diff` analyzes both inputs with the same options and
  compares the resulting payloads, so a stored `analysis.json` can be compared later by the API.
- **Newcombe interval for the success-rate difference.** It is well defined for small samples
  and rates of 0 or 1, matching the existing Wilson intervals.
- **New exit code 5 for failed checks.** Distinguishes "the data violates your rules" from
  invalid input (2) or I/O problems (3).

## Outcomes and retrospective

Verification on macOS with Python 3.12 on 2026-11-08: `make verify` passed with 403 tests
(9 intentionally rejected fixtures skipped) and 95.60% combined branch-aware coverage, plus
Ruff, mypy, wheel smoke, documentation, corpus, dependency audit, Bandit, and secret scanning.
The Newcombe implementation reproduces the published 56/70 versus 48/80 example. On the new
release fixtures, `diff` reports seven hand-computed changes; the 95% interval for the -30
point success change still includes zero at 10 traces per side, which the report shows.

`make mutation` (unit and integration tests): killed mutants `compare.py` 868 of 1,178
(73.7%) and `rules.py` 336 of 396 (84.8%). Most `compare.py` survivors change statement text
or the ordering of equal-effect changes, which the functional tests check only through the
CLI, which mutation runs do not execute.

Follow-ups: a packaged GitHub Action around `check`, a graph-diff SVG, and tighter unit
oracles for change statements.

## Amendment: per-cohort comparison (diff schema 1.1)

Added on 2026-12-04 after comparing two agent-harness variants on three evaluation tasks: the
overall diff pooled the tasks, so a +73% cost change on one task appeared as +31% overall and
the affected task was not named.

- The analysis payload already groups traces by `--cohort-key`; `compare_analyses` now adds a
  `cohorts` section (union by `cohort_id`, statuses as for categories) and bumps
  `diff_schema_version` to `1.1`. The change is additive.
- Per side: `trace_count`, `known_outcomes`, `known_success_rate`, `mean_events_per_trace`,
  `mean_cost_per_trace`, `mean_total_tokens_per_trace`, and `cost_present`; deltas for success
  and events per trace and the relative cost change.
- Notable changes `cohort_success_rate_change` and `cohort_cost_per_trace_change` reuse the
  success (5 points) and relative (20%) thresholds and rank after the global kinds. They are
  skipped when fewer than two named cohort values exist (one named cohort is nearly the whole
  sample), for cohorts present on one side only, and for the `null` cohort (traces without the
  key).
- Tests: unit tests for the section, thresholds, support, the single-cohort and missing-key
  cases; a functional test with two two-task fixtures (`cohort_baseline.jsonl`,
  `cohort_candidate.jsonl`); the release-fixture test now also checks that a missing cohort key
  adds no cohort changes.

## Amendment: evaluation score (event `score`, analysis 1.3, diff 1.2)

Added on 2026-12-05. Agent evaluations often grade a run with partial credit (a reward between 0
and 1). Turning that into success or failure with a threshold hid real changes and created false
ones: in a three-task harness ablation, rewards of 0.296 and 0.313 on one task became "success
moved from 0% to 100%", while the mean reward did not move (0.414 on both sides).

- **Event field.** Optional `score`, a finite number from 0 to 1, parsed like the other decimal
  fields; above 1 is a `score_out_of_range` error. The event schema stays `1.0`: the field is
  additive, and older versions drop it with an `unknown_field_excluded` warning.
- **Trace score.** The last score in a trace, mirroring how the last explicit outcome wins.
- **Analysis 1.3.** Top-level `scores` and per-cohort `scores` reuse the metric summary shape
  (count, missing count, sum, min, max, mean, p50, p95), one value per trace.
- **Diff 1.2.** `metrics.mean_score` with delta and relative delta, `present_counts.*.score`; per
  cohort `mean_score`, `score_present`, `mean_score_delta`. Notable changes `score_change` and
  `cohort_score_change` at an absolute 0.05 with `min_support` scored traces on both sides; they
  rank right after the matching success-rate kinds.
- **ATIF.** The root event gets `score` from the trial reward when it lies in [0, 1], rounded to
  12 decimals because rewards such as 0.2666666666666667 exceed the 15-digit number contract.
- **Not in this change.** `check` rules on the score (a minimum mean score, a maximum drop) and a
  confidence interval for the mean-score difference; both are natural follow-ups.

## Amendment: score intervals and score rules (analysis 1.4, diff 1.3)

Added on 2026-12-06 in #57; released in 0.7.0. A mean-score change on a few tasks needs its
uncertainty next to it: in the three-task harness ablation the mean score moved by +0.0004.

- **Spread in the payload.** `scores` gains `std` (sample standard deviation), so intervals can be
  computed from stored `analysis.json` files, keeping the rule that `diff` compares payloads.
- **Welch interval** for the difference of two means, with Welch–Satterthwaite degrees of freedom.
  The Student t quantile is computed in the standard library (regularized incomplete beta by
  continued fraction, then bisection); it matches published two-sided 95% values to 1e-4.
- **Paired t-interval over cohorts.** Ablations run the same tasks in both arms; between-task
  spread dominates an unpaired interval (on the ablation: Welch -0.52 to +0.52, paired -0.04 to
  +0.04). Pairs are the named cohorts present on both sides; each counts once.
- **Rules.** `min_mean_score` (threshold) and `max_mean_score_drop` (regression, absolute) follow
  the existing rules: unavailable values fail explicitly.
- **Not in this change:** a rule on the interval itself (for example "fail only when the whole
  interval is below -0.05"), and bootstrap intervals.

## Amendment: duration and cost intervals (analysis 1.5, diff 1.4)

Added on 2026-12-09 for [#80](https://github.com/GermanGerken/journeygraph/issues/80) in #81 and
#82; released in 0.8.0. A reader timing sandbox runs found that the first run was about 25%
slower, and computed a paired interval on duration by hand: +5.45 s (3.4 to 7.5 s) paired, -17.0
to +28.0 s unpaired. `diff` had intervals only for the mean score.

- **Per-trace values in the payload.** `trace_metrics` holds one value per trace, overall and per
  cohort, with `std`, so stored `analysis.json` files still compare with intervals. Event-level
  `metrics` stay as they are.
- **Wall time is the main duration.** `wall_ms` runs from the earliest event start to the latest
  event end. It is what a user or a CI budget waits for and stays right when tool calls run in
  parallel, where summing event durations counts overlaps twice. Work done is kept as
  `work_ms`, the summed self time of events: a child running inside its parent is subtracted from
  the parent, so OpenTelemetry spans that wrap their tool spans count once (found by the same
  reader: a 1000 ms child in a 3000 ms parent summed to 4000), while a parent that only precedes
  its children keeps its duration. On a reader's test set of 16 traces (4 tool calls one after
  another or at once, 2 vCPU sandboxes), parallel calls cut wall time by 12% while work grew by
  11%; event-level p50 read +62%.
- **Mean with Welch and paired t-intervals**, as for the score, without clipping. A paired ratio
  (geometric mean of per-cohort ratios, t-interval on logs) reads as a percentage.
- **Cost intervals need a cost on every trace**, so that the per-trace mean is the reported
  `mean_cost_per_trace`; cost pairs need complete cohorts on both sides.
- **Few pairs.** A paired interval over 2 cohorts rests on one degree of freedom; `diff.html` names
  the cohort count and flags intervals over fewer than 3.
- **Not in this change:** a median with a bootstrap interval, notable-change kinds and `check`
  rules on wall time, and per-cohort duration columns in `diff.html`.
