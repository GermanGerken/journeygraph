# Harbor Job Comparison ExecPlan

Status: **implemented and merged** in #105 (import fix), #106 (job reader), #107 (statistics), #108
(command), #110 (fixes from the check on public jobs), and #109 (README and example). Released in
0.9.0. Amended by #113 (jobs that name the same dataset differently), released in 0.9.1. The owner
approved the plan and the four rules below on 2026-12-22.

## Purpose and observable outcome

A person who ran two [Harbor](https://github.com/harbor-framework/harbor) jobs, an old and a new
version of an agent, asks one question: did it get better, worse, slower, or more expensive, or is
the difference noise? After this plan:

```bash
journeygraph compare jobs/old jobs/new
```

answers in the terminal, with no options, mapping, or output directory (two synthetic jobs):

```text
baseline: old, 36 trials, agent my-agent 1.4.0, model lab/model-x
candidate: new, 36 trials, agent my-agent 1.5.0, model lab/model-x
12 common tasks

             baseline   candidate   change     95% interval   verdict
success          0.53        0.56    +0.03   -0.31 to +0.36   can't tell
cost           $0.488      $0.655     +32%     +25% to +40%   changed: higher
agent time       146s        196s     +33%     +25% to +41%   changed: longer
tokens          53.7k       72.0k     +32%     +25% to +40%   changed: higher

- Not counted: 4 of 36 candidate trials (EnvironmentStartTimeoutError: 4). Every finished baseline
  trial counts.
- Baseline and candidate are averages over the common tasks. For cost, time, and tokens, the change
  is that of a typical task (geometric mean).
- A comparison of this size finds a change of 47 points in success in 4 of 5 cases. To check for a
  smaller change, plan a larger comparison and run it once. Adding runs until something shows up
  finds changes that are not there.
```

## Evidence

Checked on 2026-12-22 with Harbor v0.31.0:

- Harbor's viewer compares jobs by averages, without intervals. `harbor run --diff` selects trials
  to run again; it does not compare results.
- `journeygraph diff` on two job directories needs `--format atif --cohort-key workflow`, prints a
  line per task and metric, and gives no overall answer. It reads trajectories, so it cannot
  compare agents that do not write them: 7 of 19 public Terminal-Bench 2 submissions had none in
  the trial that was looked at.
- `result.json` had agent times in all 19 of those trials, and a cost in 4. Some record
  `n_input_tokens: 0` where the agent reported no usage.

## Design

Read `result.json` of every trial, not trajectories. It holds the reward, cost, tokens, agent
times, and the exception, also for agents without ATIF and for trials that broke.

### Input

- A job directory, a directory with several job directories, or one trial directory. A trial is a
  directory whose `result.json` or `config.json` has a `trial_name`; a job's own files do not. What
  an agent left inside a trial directory is not searched.
- Every trial directory is read or named. Harbor writes `config.json` when a trial starts and
  `result.json` when it ends, so a trial with only the first is reported as unfinished. Damaged
  results are counted, and a trial `id` that repeats, as in a copied job, counts once.
- Tasks are matched by (`source`, `task_name`), or by `task_name` with a warning when each side has
  one `source` and they differ. Tasks on one side only are listed and left out. A different
  `task_checksum` on the two sides is a warning: the task itself changed.
- More than one agent or model in a side is an error that lists them; `--agent` and `--model`
  select one. A side with a single one stays as it is, whatever its name, and a name that neither
  side has is an error. A model may be given without its provider.

### Measurements, per trial

| Metric | Field | Missing |
| --- | --- | --- |
| success | `verifier_result.rewards.reward`, or the only reward; else `--reward KEY` | no numeric reward |
| cost | `agent_result.cost_usd` | `null` |
| agent time | `agent_execution` start to finish, without environment setup | either is `null` |
| tokens | `agent_result` input (cached tokens included) plus output | `null`, or zero input |

A multi-step trial records these on its steps; they are summed. Harbor's own totals skip a step
without a value. Here the total is then missing, because a partial sum looks like a cheaper run.

A metric with a missing value in any counted trial shows its numbers and the count, without a
verdict. Values are not missing at random: in a public submission, trials that reached the agent
timeout had no token counts while the others did.

### Statistics

The unit is the task: repeated trials are averaged first.

- success: paired t-interval on per-task differences;
- cost, time, tokens: paired t-interval on per-task log ratios, with a first-order correction for
  the bias of a log ratio of means ([Lajeunesse 2015](https://doi.org/10.1890/14-2402.1)). The
  correction needs the spread between a task's trials. A task with one counted trial on a side gets
  the average spread of that side's other tasks, and a side without any repeated trial gets the
  spread of the other side. With one trial per task on both sides there is no correction.
- The size of a change that a comparison with this many tasks and this spread finds in 80% of cases,
  from the same standard error.

The rule for tasks with one trial matters when the sides have different numbers of trials, for
example one attempt of the old version and three of the new one. The mean of three trials has less
bias than a single one, so without a correction an unchanged agent looks more expensive: with 50
tasks, a plain 95% interval called 12% of such comparisons changed instead of 5%. With the rule it
is 5% again.

A limit that no formula removes: one trial per task says nothing about the spread of that side. When
the new version is much less stable than the old one, a comparison with single trials can be off,
and the output says that it assumed equal stability.

### Verdict rules (owner's decisions)

The rules were chosen by simulation on public runs of coding agents: comparisons of an agent with
itself, and of agents with known differences.

1. **Three words, because several metrics are tested at once.** `changed` when the difference holds
   after the Holm correction over the metrics, `possible change` when only the plain 95% interval
   excludes zero, `can't tell` otherwise. The 95% interval is always shown. In comparisons of an
   agent with itself, a plain 95% rule reported some change in 8% to 13% of cases and the corrected
   rule in 2% to 3%. The price is that it finds fewer real changes: with 50 tasks and 2 trials, a
   20% higher cost in 77% of comparisons instead of 86%. `can't tell` is never written as "no
   change".
2. **A minimum number of common tasks:** 10 for success, 5 for cost, time, and tokens. With 5 tasks
   and 1 trial, the 95% interval for success held the true difference in only 76% of cases; for
   cost it was 95%. Below the minimum, numbers appear without a verdict.
3. **Harbor decides which trials count.** `reward_valid` when the file has it; else a recorded
   reward counts unless the exception is one that Harbor classifies as an infrastructure, provider,
   or verifier failure. A timeout or a context limit is a result of the agent and counts. A trial
   without a reward does not count, except in a job that ran with its verifier disabled and only
   when the trial had no exception. Trials that do not count are left out of all metrics and always
   reported per side with the exception type.
4. **The same rule for the ATIF import**, merged first in #105.

The output never advises adding a number of runs. Looking after every added run and stopping at the
first `changed` raised false reports for tokens from 5% to 15%.

### Output

- Terminal, plain ASCII. Exit code 0 for any verdict: `compare` informs, `check` gates.
- `--json FILE` for scripts, with its own `compare_schema_version` (`"1.1"` since 2026-12-25).
- `--markdown FILE` with the same table, for a job summary or a pull request.
- The path view stays in `diff`; when both sides have trajectories, `compare` prints the exact
  `diff` command.

### Privacy

Only the fields above, the names of the task, dataset, agent, and model, the task checksum, the
trial `id`, and the exception type are used. Exception messages, tracebacks, prompts, and agent
output are not. An exception type that does not look like a class name is replaced by a fixed text.

## Out of scope for 0.9

A Harbor plugin, canonical JSON Lines input for `compare`, more than two sides, comparing two agents
inside one job, equivalence margins, a packaged GitHub Action.

## Steps

1. ATIF import: Harbor's reward rule and a warning for trials without a trajectory. Merged in #105.
2. Reader: `ingestion/harbor.py`, a pure `parse_trial` and `read_harbor_jobs` for directories. The
   JSON helpers and the exception list move out of `atif.py`, which now uses the same trial search.
3. Statistics: `analytics/verdict.py` with the bias correction, Holm, the detectable change, and the
   verdict words. It takes plain numbers and does not know Harbor. `diff` and `check` results stay
   the same.
4. Command: `journeygraph compare`, `--json`, `--markdown`, `docs/cli.md`, functional tests.
5. First screen: the README starts with `compare` for Harbor users; a runnable synthetic example.

## Acceptance

- The command above, without options, on two synthetic jobs gives the four metrics, names the trials
  that do not count, and says `can't tell` for success.
- On public Terminal-Bench 2 jobs, every trial is counted or named, and mean rewards equal an
  independent count.
- One job split by attempt, over random splits, gives `changed` in no more than 5% of comparisons.
- Jobs without trajectories work.
- `make verify` passes; the core still has no dependencies.

## Risks

- `result.json` can change. The reader uses few fields and treats unknown shapes as missing.
- Harbor can add exception types that it does not trust. Files with `reward_valid` are not affected;
  for others the list in `ingestion/harbor.py` must be updated.
- The evidence for the rules comes from coding tasks; other tasks can have heavier tails.
- Many agents record no cost, so their comparisons will have a verdict on success and time only.

## Progress

- 2026-12-22: Harbor's result model and public results inspected; rules measured and approved.
- 2026-12-22: step 1 merged (#105).
- 2026-12-22: step 2 merged (#106). Discoveries: multi-step trials keep usage and times on their
  steps; a job without a verifier has no rewards by design; unfinished trials can be told apart by
  `config.json`. 24 results from 6 public submissions were read and matched their files.
- 2026-12-22: step 3 written. The module itself was run on public runs of coding agents: in
  comparisons of an agent with itself, some metric was `changed` in 2% to 3.5% of cases, also with
  one trial against three and with a fifth of the trials dropped. A cost that is 20% higher was
  `changed` in 77% of comparisons with 50 tasks and 2 trials. A change of the detectable size was
  found in 78% to 83% of cases. Discoveries: the rule for uneven numbers of trials above, and that
  an earlier draft of the output misread the detectable size as the limit below which changes are
  usually missed.
- 2026-12-22: step 3 merged (#107) and step 4 written. The ratio is the typical one per task and can
  differ from the ratio of the two averages when a few tasks dominate the bill, so the output says
  which is which, and names the averages when they fall outside the interval. The detectable size is
  given only for metrics without a `changed` verdict. The header names the agent's version, because
  two versions of one agent are the usual comparison. A warning tells when trials of both jobs have
  the same id.
- 2026-12-22: step 4 merged (#108) and the command run on 8 public Terminal-Bench 2 jobs with 3,560
  trials, in 7 pairs. Every trial counts or is named, and a separate script gives the same averages,
  changes, intervals, and verdicts. Each job was split by attempt 4,000 times: some metric was
  `changed` in 4.2% of comparisons on average, 3.1% to 4.8% in seven jobs and 5.9% in one, so the 5%
  hold on average and not for every single job. Discoveries: the reason for a missing verdict made
  table rows up to 151 characters wide and is a note now; a timeout without a reward is named as
  such, because the other timeouts count; and Harbor before 0.26.0 counted a trial without a reward
  as 0 in its own mean, which `docs/cli.md` now says.
- 2026-12-22: the fixes from that check merged (#110) and step 5 written: the README starts with
  `compare`, and `examples/harbor-compare` has synthetic jobs in which the true changes are known.
  `make docs-check` runs the example and compares its output with the documents. Over 2,000
  comparisons of the example's old version with itself, some metric was `changed` in 3.1%; over
  1,500 of the old with the new version, the 95% interval for tokens held the true ratio in 94.8%.
  Discoveries from the example: the suggested `diff` command no longer has `--cohort-key workflow`,
  because it listed every task whose success moved, which is the noise that `compare` had just
  named; and `diff` does not say when an agent calls the same tool more often, although `diff.json`
  has the counts.
- 2026-12-25: `compare` run on public DeepSWE jobs made with Pier, a fork of Harbor. A separate
  script gives the same averages and changes. Discovery: `source` is the folder name for a local
  dataset, the registry name for a registry one, and empty for a task run on its own, so two jobs
  over the same 113 tasks had no common task. Decided: when each side has one `source` and they
  differ, tasks are matched by name, with a warning that gives both names. A side with several
  datasets is still matched by dataset and name. `compare_schema_version` is `1.1` for the new field
  `tasks.dataset_names`.

## Outcome

- `journeygraph compare OLD NEW` answers the question of this plan without options, for any Harbor
  agent, and names every trial and task that it leaves out.
- Acceptance: met, with one exception. In comparisons of a public job with itself, `changed` appeared
  in 4.2% of cases on average over eight jobs, but in 5.9% for one of them.
- Known limits: many agents record no cost, and trials that reach the timeout often lose their token
  counts, so these metrics then have no verdict. The evidence comes from coding tasks.
- Left for later: what is listed under "Out of scope for 0.9", and a line in `diff` for tools that are
  called more often.
