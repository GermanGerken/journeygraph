"""Seeded synthetic Harbor jobs, used to show what `journeygraph compare` reports.

Synthetic by construction: no agent, model, or Harbor run produced these files. They have the
layout of a Harbor job directory and only the fields that JourneyGraph reads.

    python make_jobs.py out

What is true by construction, so that the verdicts can be checked:

- `new` has a new tool, `search_docs`, and calls it before most edits. The extra calls raise the
  cost and the tokens by 32%.
- The tool does not help: `old` and `new` solve each task with the same probability, so any
  difference in success is noise.
- `old-again` is the old version run once more, so every difference to `old` is noise.

The seeds are picked to give a typical result, not an unlucky one.
"""

from __future__ import annotations

import json
import random
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

ATTEMPTS = 3
START = datetime(2026, 12, 1, 10, tzinfo=UTC)
# Task, probability that an attempt solves it, and typical number of edits.
TASKS = (
    ("add-cli-flag", 0.9, 3),
    ("convert-csv-files", 0.8, 3),
    ("find-memory-leak", 0.2, 12),
    ("fix-date-parser", 0.7, 5),
    ("migrate-config", 0.6, 6),
    ("port-shell-script", 0.7, 4),
    ("repair-build", 0.5, 8),
    ("resolve-merge", 0.6, 5),
    ("restore-backup", 0.4, 7),
    ("speed-up-query", 0.4, 9),
    ("tune-scheduler", 0.3, 10),
    ("write-tokenizer", 0.3, 11),
)
# The new job's first attempt at these tasks never got an environment.
BROKEN = ("migrate-config", "repair-build", "restore-backup", "tune-scheduler")

Document = dict[str, object]


def _time(moment: datetime) -> str:
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _tools(rng: random.Random, edits: int, search: float) -> list[str]:
    """The tool calls of one attempt; ``search`` is how often an edit starts with the new tool."""

    tools = ["read_file"]
    for _ in range(max(1, round(edits * rng.uniform(0.7, 1.3)))):
        if rng.random() < search:
            tools.append("search_docs")
        tools += ["edit_file", "run_tests"]
    return tools


def _attempt(
    rng: random.Random, tools: list[str], agent: Document, session: str, solved: bool
) -> tuple[Document, Document]:
    """The fields of ``result.json`` that the agent's run fills, and its trajectory."""

    moment = START
    tokens_in = tokens_out = 0
    steps: list[Document] = [
        {"step_id": 1, "source": "user", "message": "(synthetic)", "timestamp": _time(moment)}
    ]
    for number, tool in enumerate(tools, start=2):
        prompt, completion = rng.randint(3000, 5000), rng.randint(100, 400)
        moment += timedelta(seconds=rng.uniform(3, 8) + (9 if tool == "run_tests" else 1))
        tokens_in += prompt
        tokens_out += completion
        call = {"tool_call_id": f"call-{number}", "function_name": tool, "arguments": {}}
        steps.append(
            {
                "step_id": number,
                "source": "agent",
                "message": "(synthetic)",
                "timestamp": _time(moment),
                "tool_calls": [call],
                "metrics": {"prompt_tokens": prompt, "completion_tokens": completion},
            }
        )
    result: Document = {
        "agent_execution": {"started_at": _time(START), "finished_at": _time(moment)},
        "agent_result": {
            "n_input_tokens": tokens_in,
            "n_output_tokens": tokens_out,
            "cost_usd": round(tokens_in * 3e-6 + tokens_out * 15e-6, 6),
        },
        "verifier_result": {"rewards": {"reward": float(solved)}},
        "exception_info": None,
    }
    trajectory: Document = {
        "schema_version": "ATIF-v1.7",
        "session_id": session,
        "agent": {"name": agent["name"], "version": agent["version"]},
        "steps": steps,
    }
    return result, trajectory


def write_job(job: Path, version: str, seed: int, search: float, broken: bool) -> None:
    rng = random.Random(seed)
    agent: Document = {
        "name": "my-agent",
        "version": version,
        "model_info": {"name": "model-x", "provider": "lab"},
    }
    for task, probability, edits in TASKS:
        for attempt in range(1, ATTEMPTS + 1):
            name = f"{task}__{attempt}"
            identity = f"{job.name}-{name}"
            result, trajectory = _attempt(
                rng,
                _tools(rng, edits, search),
                agent,
                identity,
                rng.random() < probability,
            )
            trial = job / name
            (trial / "agent").mkdir(parents=True, exist_ok=True)
            if broken and attempt == 1 and task in BROKEN:
                exception = {"exception_type": "EnvironmentStartTimeoutError"}
                result = {"verifier_result": None, "exception_info": exception}
            else:
                (trial / "agent" / "trajectory.json").write_text(
                    json.dumps(trajectory), encoding="utf-8"
                )
            result |= {
                "id": identity,
                "trial_name": name,
                "task_name": task,
                "source": "synthetic-tasks",
                "agent_info": agent,
            }
            (trial / "result.json").write_text(json.dumps(result), encoding="utf-8")


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: python make_jobs.py OUTPUT_DIR", file=sys.stderr)
        return 2
    root = Path(sys.argv[1])
    write_job(root / "old", "1.4.0", seed=21, search=0.0, broken=False)
    write_job(root / "old-again", "1.4.0", seed=22, search=0.0, broken=False)
    write_job(root / "new", "1.5.0", seed=23, search=0.7, broken=True)
    print(f"wrote {root / 'old'}, {root / 'old-again'}, and {root / 'new'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
