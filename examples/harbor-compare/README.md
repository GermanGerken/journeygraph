# Example: is the new agent version better, or is it noise?

This example compares two [Harbor](https://github.com/harbor-framework/harbor) jobs with
`journeygraph compare`. The new version of the agent got a tool, `search_docs`, and its success rate
went up. Did the tool help?

**The data is synthetic.** `make_jobs.py` is a seeded generator that writes files with the layout of
Harbor job directories. No agent, model, or Harbor run produced them, and the numbers say nothing
about real agents. Because the data is made, the right answers are known:

- The tool does not help. Both versions solve each task with the same probability.
- The tool calls are not free. They raise the cost and the tokens by 32%.
- Four trials of the new job never got an environment, which is not the agent's fault.

The seeds are picked to give a typical result, not an unlucky one.

## Run it

From this directory, with `journeygraph` 0.9.0 or later installed. The generator uses only the
standard library.

```bash
python make_jobs.py out
journeygraph compare out/old out/new
```

## What to expect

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

- **Success: `can't tell`.** 0.57 against 0.50 looks like progress, but the interval goes from -0.18
  to +0.32. The answer is not "no change": 12 tasks with 3 attempts are too few to see a small
  effect, and the last note says which size this comparison can find.
- **Cost and tokens: `changed`.** The interval for the cost, +12% to +44%, contains the true 32%.
- **Agent time: `possible change`.** Its own interval excludes zero, but four metrics are tested at
  once, and with that taken into account the evidence is not enough.
- **Four trials are not counted**, and the output says so. Leaving out broken trials without a word
  could make a version look better than it is.

## The same version twice

`out/old-again` is the old version run once more:

```bash
journeygraph compare out/old out/old-again
```

```text
baseline: old, 36 trials, agent my-agent 1.4.0, model lab/model-x
candidate: old-again, 36 trials, agent my-agent 1.4.0, model lab/model-x
12 common tasks

             baseline   candidate   change     95% interval   verdict
success          0.50        0.58    +0.08   -0.10 to +0.27   can't tell
cost           $0.239      $0.243    +0.6%    -9.3% to +12%   can't tell
agent time       154s        159s    +1.8%    -8.1% to +13%   can't tell
tokens          64.6k       65.8k    +0.1%    -9.7% to +11%   can't tell
```

Success moved by 0.08 although nothing changed, which is more than the "improvement" above.

## Which steps changed

These jobs have trajectories, so the last lines of the output give a second command:

```bash
journeygraph diff out/old out/new --format atif --output-dir out/diff
```

It names the new step, and `out/diff/diff.html` has the full report:

```text
change: tool:search_docs is new: it appears in 97% of candidate traces (31).
```

`diff` lists observed differences and gives no verdict: its success line is the same noise as above.
Take the verdicts from `compare`, and use `diff` to look for the reason.

## Your own jobs

Run both versions on the same dataset, with several attempts per task (`-k`), and name the jobs:

```bash
harbor run --dataset DATASET --agent AGENT --model MODEL -k 3 --job-name old
harbor run --dataset DATASET --agent AGENT --model MODEL -k 3 --job-name new
journeygraph compare jobs/old jobs/new
```

Decide on the number of tasks and attempts before you look at the result. Adding runs until something
shows up finds changes that are not there.

To show the result in a GitHub Actions job summary (the file exists before the step, so `--force` is
needed):

```bash
journeygraph compare jobs/old jobs/new --markdown "$GITHUB_STEP_SUMMARY" --force
```

The rules behind the verdicts, and what counts as a trial, are in
[CLI: Compare](../../docs/cli.md#compare).

## Files

- `make_jobs.py`: the generator. What is true by construction is listed at its top.
