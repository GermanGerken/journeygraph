# ATIF Trajectory Import ExecPlan

Status: **implemented and merged in #50** (2026-12-03); owner chose option A for all three
decisions. Released in 0.6.0. Amended by #59 (one tool call per agent step), released in
0.7.0, by #69 (identical exported copies), released in 0.8.0, and by #98 (continued
trajectories) and #99 (subagents referenced from system steps), released in 0.8.2, and by #105
(graded trials with exceptions, trials without a trajectory), released in 0.9.0.

## Purpose and observable outcome

The Agent Trajectory Interchange Format (ATIF) is the JSON format in which Harbor, the
evaluation framework behind several agent benchmarks, records what an agent did: each model
inference, each tool call, and token usage. Benchmarks run on Harbor (for example Google's
Physical-Engineering's Last Exam) leave one `agent/trajectory.json` per task run, next to
Harbor's `result.json` with the verifier's reward.

Today JourneyGraph cannot read these files, so comparing two harness versions on a benchmark
needs a custom converter. After this change:

```bash
journeygraph validate runs/baseline --format atif --normalized-out baseline.jsonl
journeygraph diff runs/baseline runs/candidate --format atif --output-dir out/diff
```

reads every trajectory under a run directory, builds one trace per task run (agent step → model
calls → tool calls), and compares the two populations step by step, with outcomes taken from
Harbor's verifier rewards.

## Evidence

- Specification: RFC 0001 "Agent Trajectory Interchange Format" in harbor-framework/harbor
  (Apache-2.0), read 2026-12-03; current version ATIF-v1.8, Harbor accepts v1.0 to v1.8.
  Key rules used here:
  - one root `Trajectory` object per file: `schema_version`, `session_id` (optional since
    v1.7, run-scoped), `trajectory_id` (v1.7), `agent` {`name`, `version`, `model_name`},
    `steps`, `final_metrics`, `subagent_trajectories` (v1.7, embedded, complete trajectories);
  - step: `step_id` (sequential from 1), `timestamp` (optional, ISO 8601), `source`
    (`system`, `user`, `agent`), `model_name`, `message`, `reasoning_content`, `tool_calls`
    [{`tool_call_id`, `function_name`, `arguments`}], `observation.results`
    [{`source_call_id`, `content`, `subagent_trajectory_ref`}], `metrics` {`prompt_tokens`
    (includes cached), `completion_tokens`, `cached_tokens`, `cost_usd`}, `llm_call_count`
    (v1.7; `0` means a deterministic dispatch without an inference), `is_copied_context`;
  - ATIF has no error or exit-status field for tool calls or steps.
- Observed 2026-12-03 on real Harbor 0.20.0 output (three PLE dev runs with the
  `custom-openai` sample harness, outside this repository): `ATIF-v1.7`, one user step then
  106 to 171 agent steps, `tool_calls` present, no step `timestamp`, no per-step `metrics`,
  `final_metrics` with prompt, completion, and cached token totals. The trial directory also
  holds `result.json` with `started_at`, `finished_at`, and `verifier_result.rewards.reward`
  (a number from 0 to 1).
- Canonical events require `timestamp` and `duration_ms` (`docs/schema.md`), so missing ATIF
  timestamps need an explicit rule.

## Proposed mapping

One trace per root trajectory file (`trace_id`: `session_id`, else `trajectory_id`, else the
file path relative to the input directory).

| ATIF | Canonical event | Fields |
| --- | --- | --- |
| root trajectory | `agent` step, root of the trace | `component` = `agent.name`; metadata `model` = `agent.model_name`, `version` = `agent.version` |
| `source: "agent"` step with an inference (`llm_call_count` absent, `null`, or ≥ 1) | `llm` step, child of the root | `component` = `chat` (model-neutral, as for GenAI spans since 0.5.0); metadata `model` = step `model_name` or the agent's; tokens from `metrics` |
| each `tool_calls[]` entry | `tool` step, child of its agent step | `component` = `function_name` |
| embedded `subagent_trajectories[]` referenced from an observation | its own `agent` subtree under the tool step that produced the reference | same mapping, recursively |
| `source: "user"` / `"system"` steps, `is_copied_context: true` steps | not exported | |

- `input_tokens` = `prompt_tokens` and `output_tokens` = `completion_tokens` (ATIF counts
  cached tokens inside `prompt_tokens`, as the canonical schema expects); `cost_usd` when
  present.
- Never read: `message`, `reasoning_content`, `arguments`, observation `content`, token ids,
  logprobs, images, audio. The import keeps only structure, names, counts, and timings, which
  preserves the privacy invariant without new denylist entries.
- External subagent files (`trajectory_path`) are not followed in this version; each such
  reference produces a warning.

## Decisions needed

1. **Missing timestamps** (the observed harness writes none).
   - **A. Ordering-only timestamps (recommended).** When a trajectory has no step timestamps,
     steps get synthetic, strictly increasing timestamps in `step_id` order, anchored at the
     Harbor trial's `started_at` when available, else at the Unix epoch, with
     `duration_ms = 0` and one `atif_synthetic_time` warning per trace. Paths, sequences,
     loops, and outcome associations stay valid; latency figures are reported as unavailable.
     When timestamps are present, a step lasts until the next step's timestamp (the last step
     until the trial's `finished_at`, else `0`), documented as an approximation because ATIF
     records start times only.
   - B. Reject such files with a fix hint asking the producer to emit timestamps. Stricter,
     but rejects today's real output.
2. **Outcome source.** ATIF has no outcome.
   - **A. Read Harbor's trial `result.json` when it sits next to `agent/trajectory.json`
     (recommended).** `--success-threshold R` (default `1.0`) turns the verifier reward into
     `success` or `failure`; a trial without a reward, or with an exception, is `unknown` (amended in #105). The
     task name (the trial directory name before `__`) goes into metadata `workflow`, so
     per-task cohorts work with `--cohort-key workflow`. The reward itself is not stored
     (canonical outcomes are categorical); a later version could add it if needed.
   - B. Outcome `unknown` for every trace; users join outcomes themselves.
3. **Tool errors.** ATIF has no status field.
   - **A. `status` = `unset` unless the producer sets `extra.status` (`ok` or `error`) on the
     tool call or its observation result (recommended).** This is a JourneyGraph convention,
     documented as such; ATIF allows arbitrary `extra` objects. Our own harness would emit it.
   - B. Always `unset`.

## Plan (with the recommended options)

1. Tests first (AGENTS.md):
   - unit: mapping of agent, llm, and tool steps; `llm_call_count = 0`; copied context skipped;
     trace id fallbacks; synthetic time ordering; `extra.status`; embedded subagent nesting;
     external subagent warning; schema version outside v1.0 to v1.8 rejected with a fix hint;
     content fields never read (a trajectory whose messages contain secrets produces no
     metadata or labels with them);
   - integration: a synthetic Harbor run directory (two trials with `result.json` and
     `agent/trajectory.json`) imported through the public API, outcomes from rewards and
     threshold;
   - functional: `journeygraph validate` and `journeygraph diff` on two synthetic run
     directories, asserting the CLI output. All fixtures are synthetic; no benchmark data is
     committed (PLE data may not be redistributed).
2. Importer `src/journeygraph/ingestion/atif.py`, separate from the canonical domain, plus
   `--format atif` in readers and the CLI. A file argument reads one trajectory; a directory
   argument reads every `trajectory.json` below it in sorted path order.
3. Docs: `docs/schema.md` ATIF section with the mapping table and the three rules above;
   `docs/cli.md` format list and `--success-threshold`; README input formats; CHANGELOG
   `Added` (experimental, like other new importers).
4. Verify: lint and typecheck locally; tests in CI only. Run the importer on the real PLE
   trajectories outside the repository and check that `diff` between two runs reads as
   expected.
5. Release in 0.6.0 after review (`docs/releasing.md`).

## Risks

- ATIF producers differ; fields beyond the RFC are ignored, and unknown versions fail loudly.
- Synthetic timestamps could be mistaken for real latency; the warning and the docs say they
  are not.
- `result.json` is Harbor's file, not part of ATIF; reading it couples the outcome rule to
  Harbor's layout. It is optional: without it, outcomes are `unknown`.

## Progress

- 2026-12-03: specification read, real output inspected, plan drafted.
- 2026-12-03: owner chose option A for decisions 1, 2, and 3.
- 2026-12-03: implemented `src/journeygraph/ingestion/atif.py` (pure `map_trajectory` plus the
  file and directory reader `read_atif`), `--format atif` in readers, the API
  (`success_threshold` on `validate_file`, `analyze_file`, `compare_files`), and the CLI
  (`--success-threshold`); `--mapping` or `--preset` with `atif` is a usage error. Tests:
  `tests_unit/ingestion/test_atif_mapping.py`, `tests_integration/ingestion/test_atif_import.py`,
  `tests_functional/test_atif_cli.py`, all on synthetic data. Docs: `docs/schema.md`
  (Experimental ATIF import), `docs/cli.md`, README input table, CHANGELOG. Lint and typecheck
  pass locally; tests run in CI.
- 2026-12-03: discovery: Harbor's trial `result.json` carries `task_name` (for example
  `ple/wind-diaphragm-shear`), used for metadata `workflow` before the directory-name fallback.
- 2026-12-03: checked on the three real PLE dev trajectories outside the repository: 836 events,
  3 traces, 3 `atif_synthetic_time` warnings; with `--success-threshold 0.3` the trial with reward
  0.379 is a success and the two below are failures; `analyze` writes all artifacts.

## Amendment: one tool call per agent step (`--atif-steps tool-call`)

Added on 2026-12-06 in #59; released in 0.7.0. In ATIF an agent step is one model response,
which may call several tools. The PLE competition kit records one tool call per agent step
instead, so the default mapping counted every tool call as a model inference, as in the
check on the PLE dev trajectories above.

- **An explicit mode, not a guess.** With `--atif-steps tool-call`, an agent step with tool
  calls becomes its `tool` steps under the root, and an agent step without one (the final
  reply) becomes the `llm` step. The default keeps the ATIF meaning.
- **A hint in the default mode.** A trajectory whose `notes` start with the kit's
  `serve stop condition:` gets an `atif_tool_call_steps` warning that suggests the option.
  `notes` is only tested for that prefix and never exported.

## Amendment: identical exported copies

Added on 2026-12-08 in #69; released in 0.8.0. Pointing `journeygraph diff` at two PLE kit run folders failed with
`duplicate_atif_trace`: the kit's `eval/run.py` copies each trial's trajectory to
`runs/<run>/artifacts/<task>/trajectory.json`, and the directory import reads both files. On
ten real trials the copies were byte-identical to the originals. Users had to know to pass
`attempt1/jobs` instead.

- **Identical bytes, imported once.** Before mapping, files below the input directory are
  grouped by SHA-256 of their bytes. Of a group, the file in a Harbor trial directory
  (`<trial>/agent/trajectory.json` next to `result.json`) is kept, else the first in path
  order, and each other file gets an `atif_identical_copy` warning. Keeping the trial file
  matters: only it carries the outcome, score, and `workflow`, and the copy sorts first.
- **Still an error:** different files with one `session_id`, and identical files in two trial
  directories, which could be two trials whose results disagree.
- **Docs fix in the same change:** the schema still said the trial reward is not kept, which
  stopped being true when 0.6.0 added `score`.
- Tests: integration (identical copy kept once from the trial with its score; identical files
  in two trials stay an error; the earlier duplicate test now uses a different file) and a
  functional `diff` over two kit-style run folders.

## Amendment: continued trajectories

Added on 2026-12-18 in #98. A check of the importer against RFC 0001 and Harbor's Terminus-2
agent found that runs split across files lost data. With `linear_history`, Terminus-2 writes
`trajectory.json` until the first context summarization, then `trajectory.cont-1.json`, and so
on; each file names the next in `continued_trajectory_ref`, has its own `session_id`
(`<run>-cont-<n>`), and repeats earlier steps marked `is_copied_context`. The directory import
read only `trajectory.json`. On a synthetic three-call run, 800 prompt tokens and $0.03 were
reported as 100 tokens and $0.01, with no warning.

- **Owner's decision (2026-12-18): join the segments**, rather than only warning about them.
- **One trace per run.** The reader follows the chain from each `trajectory.json`; the agent
  steps of every segment go under the first file's root, with the first file's `trace_id`.
  Step ids of later segments are prefixed `cont-<n>.`, and embedded subagents resolve within
  their own segment, so ids stay unique. Copied context is skipped as before, so nothing is
  counted twice. Step times and durations run across segment boundaries.
- **Only file names next to the referencing file.** A reference with a path, to a missing
  file, or back to a file already read stops the chain with an `atif_continuation_not_followed`
  warning. The rule keeps a reference inside the run's directory and away from another trial's
  `trajectory.json`, which the directory import reads as a root of its own.
- **No `final_metrics` totals for a chain.** The RFC defines them per trajectory, while a
  writer may count the run so far, so neither summing nor picking a segment is safe. When no
  agent step carries `metrics`, the root gets no totals and an `atif_continuation_totals`
  warning. Terminus-2 writes step metrics, so this does not affect it.
- Tests: unit (segments join one trace with prefixed ids, per-segment subagents, durations
  across the boundary; no totals for a chain without step metrics; an unusable continuation is
  a format error), integration (a Terminus-2 style trial with two continuations is one trace
  with every segment's tokens and the trial outcome; four kinds of unusable reference are
  warned), and a functional `validate` of a continued trajectory through the CLI.

## Amendment: subagents referenced from system steps

Added on 2026-12-18 in #99, from the same check. RFC 0001 allows an observation on a system
step since v1.2, for example for subagent delegation, and Terminus-2 records its three
context-summarization subagents that way, each in its own file (`trajectory_path`). The
importer read references only in agent steps, so these subagents were dropped without the
`atif_external_subagent` warning that the schema promises.

- **Every new step is read for references.** Steps other than agent steps still produce no
  event; their observation is read only for `subagent_trajectory_ref`. A file reference gets
  the warning; an embedded subagent goes under the root at that step's place in the trace,
  instead of with the unreferenced subagents after the last agent step. Copied context is
  skipped, so a continuation does not warn twice about the same subagent.
- **Agent step timing and keys are unchanged.** A step lasts until the next agent step, as
  before, and the fallback key `step-i<n>` still counts agent steps only.
- **Docs only:** an agent step with `llm_call_count` above 1 stays one `llm` step, so `llm`
  step counts are lower than the number of model calls while tokens and cost are complete.
- Tests: unit (a system step's embedded and file references, with a copied system step
  ignored; durations and fallback keys unchanged by a system step) and a functional `validate`
  through the CLI.

## Amendment: graded trials with exceptions, trials without a trajectory

Added on 2026-12-22 in #105. A check of `diff --format atif` on Harbor job directories found that
runs which broke were misread or lost, which makes the side that breaks more look better.

- **Owner's decision (2026-12-22): follow Harbor's own rule for rewards.** Before, every trial with
  an exception was `unknown`. Harbor grades some of them: its `error_policy.py` keeps the reward
  after `AgentTimeoutError`, `NonZeroAgentExitCodeError`, context and output limits, and exceptions
  it does not classify. A public Terminal-Bench 2 trial with `AgentTimeoutError` and reward 1.0 was
  reported as `unknown`. The import now uses `reward_valid` when the file has it, else the
  exception type (with a recorded `policy_override`), on the trial and on its steps.
- **Trials without a trajectory are counted in one warning.** They still produce no trace, because
  there are no steps to import. `atif_missing_trajectory` gives their number and the number of
  trials, and `diff`, which prints no other warnings, prints this one for each side.
- **Not changed:** reading rewards, cost, and times of trials without a trajectory. That is the
  planned Harbor job comparison ([`harbor-compare.md`](harbor-compare.md)).
- Tests: unit (counted and uncounted exceptions, `reward_valid`, an override, a step exception),
  integration (missing trajectories next to a job result and an unreadable file), and a functional
  `diff` through the CLI.
