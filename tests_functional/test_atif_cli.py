"""Black-box acceptance tests: Harbor ATIF runs through the installed CLI."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from tests_functional.helpers import CommandResult, assert_no_traceback, read_json

_CONTENT_SENTINEL = "atif-cli-leak-sentinel"


def _write_run(root: Path, tool_sequences: dict[str, tuple[float, list[str]]]) -> Path:
    for trial_name, (reward, calls) in tool_sequences.items():
        agent_dir = root / trial_name / "agent"
        agent_dir.mkdir(parents=True)
        steps: list[dict[str, object]] = [
            {"step_id": 1, "source": "user", "message": _CONTENT_SENTINEL}
        ]
        for number, call in enumerate(calls, start=2):
            steps.append(
                {
                    "step_id": number,
                    "source": "agent",
                    "message": _CONTENT_SENTINEL,
                    "tool_calls": [
                        {
                            "tool_call_id": f"c{number}",
                            "function_name": call,
                            "arguments": {"command": _CONTENT_SENTINEL},
                        }
                    ],
                    "observation": {
                        "results": [{"source_call_id": f"c{number}", "content": _CONTENT_SENTINEL}]
                    },
                }
            )
        trajectory = {
            "schema_version": "ATIF-v1.7",
            "session_id": f"{trial_name}__agent",
            "agent": {"name": "harness", "version": "1", "model_name": "model-x"},
            "steps": steps,
        }
        (agent_dir / "trajectory.json").write_text(json.dumps(trajectory), encoding="utf-8")
        result = {
            "started_at": "2026-12-01T10:00:00Z",
            "finished_at": "2026-12-01T10:20:00Z",
            "verifier_result": {"rewards": {"reward": reward}},
            "exception_info": None,
        }
        (root / trial_name / "result.json").write_text(json.dumps(result), encoding="utf-8")
    return root


def test_validate_reads_a_harbor_job_directory_without_content(
    cli: Callable[..., CommandResult], tmp_path: Path
) -> None:
    # Arrange
    run = _write_run(
        tmp_path / "run",
        {"task-a__1": (1.0, ["exec", "write_file"]), "task-b__2": (0.2, ["exec"])},
    )
    normalized = tmp_path / "normalized.jsonl"

    # Act
    result = cli("validate", run, "--format", "atif", "--normalized-out", normalized)

    # Assert
    result.assert_exit(0)
    assert_no_traceback(result)
    assert "valid: 8 event(s), 2 trace(s)" in result.stdout
    assert "[atif_synthetic_time]" in result.stdout
    text = normalized.read_text(encoding="utf-8")
    assert _CONTENT_SENTINEL not in text and _CONTENT_SENTINEL not in result.stdout
    outcomes = {
        json.loads(line)["trace_id"]: json.loads(line).get("outcome")
        for line in text.splitlines()
        if json.loads(line)["operation_type"] == "agent"
    }
    assert outcomes == {"task-a__1__agent": "success", "task-b__2__agent": "failure"}


def test_diff_compares_two_harness_runs_step_by_step(
    cli: Callable[..., CommandResult], tmp_path: Path
) -> None:
    # Arrange: the candidate stops verifying its output and fails more often.
    baseline = _write_run(
        tmp_path / "baseline",
        {f"task-{number}__b": (1.0, ["exec", "read_file", "write_file"]) for number in range(6)},
    )
    candidate = _write_run(
        tmp_path / "candidate",
        {f"task-{number}__c": (0.0, ["exec", "write_file"]) for number in range(6)},
    )
    output_dir = tmp_path / "diff"

    # Act
    result = cli(
        "diff",
        baseline,
        candidate,
        "--format",
        "atif",
        "--success-threshold",
        "0.5",
        "--output-dir",
        output_dir,
    )

    # Assert
    result.assert_exit(0)
    assert_no_traceback(result)
    diff = read_json(output_dir / "diff.json")
    statuses = {category["label"]: category["status"] for category in diff["categories"]}
    assert statuses["llm:chat"] == "common"
    assert statuses["tool:read_file"] == "removed"
    assert "Success among known outcomes moved from 100% to 0%" in result.stdout


def test_diff_names_trials_without_a_trajectory_and_counts_graded_timeouts(
    cli: Callable[..., CommandResult], tmp_path: Path
) -> None:
    # Arrange: in the candidate one trial timed out and was graded, and one never started.
    trials = {f"task-{number}__b": (1.0, ["exec"]) for number in range(4)}
    baseline = _write_run(tmp_path / "baseline", trials)
    candidate = _write_run(tmp_path / "candidate", trials)
    timed_out = candidate / "task-0__b" / "result.json"
    document = json.loads(timed_out.read_text(encoding="utf-8"))
    document["verifier_result"]["rewards"]["reward"] = 0.0
    document["exception_info"] = {
        "exception_type": "AgentTimeoutError",
        "exception_message": _CONTENT_SENTINEL,
    }
    timed_out.write_text(json.dumps(document), encoding="utf-8")
    not_started = candidate / "task-4__b"
    not_started.mkdir()
    (not_started / "result.json").write_text(
        json.dumps({"trial_name": "task-4__b", "exception_info": {"exception_type": "ApiError"}}),
        encoding="utf-8",
    )
    output_dir = tmp_path / "diff"

    # Act
    result = cli("diff", baseline, candidate, "--format", "atif", "--output-dir", output_dir)

    # Assert
    result.assert_exit(0)
    assert_no_traceback(result)
    assert "warning: candidate: [atif_missing_trajectory]" in result.stdout
    assert "warning: baseline:" not in result.stdout
    assert _CONTENT_SENTINEL not in result.stdout
    success = read_json(output_dir / "diff.json")["outcomes"]["known_success"]
    assert (success["baseline"], success["candidate"]) == (1.0, 0.75)


def test_success_threshold_without_atif_is_a_usage_error(
    cli: Callable[..., CommandResult], tmp_path: Path
) -> None:
    # Arrange
    events = tmp_path / "events.jsonl"
    events.write_text("", encoding="utf-8")

    # Act
    result = cli("validate", events, "--success-threshold", "0.5")

    # Assert
    result.assert_exit(2)
    assert_no_traceback(result)
    assert "--success-threshold applies only to --format atif" in result.stderr


def _write_kit_run(root: Path) -> Path:
    agent_dir = root / "task-a__1" / "agent"
    agent_dir.mkdir(parents=True)
    steps: list[dict[str, object]] = [
        {"step_id": 1, "source": "user", "message": _CONTENT_SENTINEL}
    ]
    for number, call in enumerate(["bash", "read_file", "bash"], start=2):
        steps.append(
            {
                "step_id": number,
                "source": "agent",
                "message": "",
                "tool_calls": [
                    {"tool_call_id": f"c{number}", "function_name": call, "arguments": {}}
                ],
                "observation": {
                    "results": [{"source_call_id": f"c{number}", "content": _CONTENT_SENTINEL}]
                },
            }
        )
    steps.append({"step_id": 5, "source": "agent", "message": _CONTENT_SENTINEL})
    trajectory = {
        "schema_version": "ATIF-v1.7",
        "session_id": "task-a__1__agent",
        "agent": {"name": "harness", "version": "1", "model_name": "model-x"},
        "steps": steps,
        "notes": "serve stop condition: done",
    }
    (agent_dir / "trajectory.json").write_text(json.dumps(trajectory), encoding="utf-8")
    return root


def test_tool_call_steps_mode_reads_one_tool_call_per_step(
    cli: Callable[..., CommandResult], tmp_path: Path
) -> None:
    # Arrange
    run = _write_kit_run(tmp_path / "run")

    # Act
    default = cli("validate", run, "--format", "atif")
    tool_calls = cli("validate", run, "--format", "atif", "--atif-steps", "tool-call")

    # Assert: the default counts four inferences and suggests the mode; tool-call mode
    # keeps the agent, three tool steps, and the final reply.
    default.assert_exit(0)
    assert "valid: 8 event(s), 1 trace(s)" in default.stdout
    assert "[atif_tool_call_steps]" in default.stdout
    tool_calls.assert_exit(0)
    assert "valid: 5 event(s), 1 trace(s)" in tool_calls.stdout
    assert "[atif_tool_call_steps]" not in tool_calls.stdout
    assert _CONTENT_SENTINEL not in default.stdout + tool_calls.stdout


def test_atif_steps_without_atif_is_a_usage_error(
    cli: Callable[..., CommandResult], tmp_path: Path
) -> None:
    # Arrange
    events = tmp_path / "events.jsonl"
    events.write_text("", encoding="utf-8")

    # Act
    result = cli("validate", events, "--atif-steps", "tool-call")

    # Assert
    result.assert_exit(2)
    assert_no_traceback(result)
    assert "--atif-steps applies only to --format atif" in result.stderr


def test_a_kit_run_folder_with_exported_copies_compares_task_by_task(
    cli: Callable[..., CommandResult], tmp_path: Path
) -> None:
    # Arrange: two run folders laid out as the PLE kit writes them, each with an exported
    # copy of every trajectory under artifacts/ next to the trial directories.
    runs = []
    for name, reward in (("base", 0.25), ("variant", 0.5)):
        run = tmp_path / name
        _write_run(run / "attempt1" / "jobs" / "dev", {"task-a__1": (reward, ["bash", "bash"])})
        source = run / "attempt1" / "jobs" / "dev" / "task-a__1" / "agent" / "trajectory.json"
        copy = run / "artifacts" / "task-a" / "trajectory.json"
        copy.parent.mkdir(parents=True)
        copy.write_bytes(source.read_bytes())
        runs.append(run)

    # Act
    result = cli(
        "diff",
        runs[0],
        runs[1],
        "--format",
        "atif",
        "--cohort-key",
        "workflow",
        "--min-support",
        "1",
        "--output-dir",
        tmp_path / "diff",
    )

    # Assert: each trajectory is imported once, from its trial, so the reward is kept.
    result.assert_exit(0)
    assert_no_traceback(result)
    assert "compared: 1 baseline trace(s), 1 candidate trace(s)" in result.stdout
    diff = read_json(tmp_path / "diff" / "diff.json")
    assert diff["metrics"]["mean_score"]["delta"] == 0.25
    assert _CONTENT_SENTINEL not in result.stdout + result.stderr


def test_validate_joins_a_continued_trajectory_into_one_trace(
    cli: Callable[..., CommandResult], tmp_path: Path
) -> None:
    # Arrange
    agent_dir = tmp_path / "job" / "task-c__3" / "agent"
    agent_dir.mkdir(parents=True)
    names = ["trajectory.json", "trajectory.cont-1.json", "trajectory.cont-2.json"]
    for number, name in enumerate(names):
        steps: list[dict[str, object]] = []
        if number:
            steps.append(
                {
                    "step_id": 1,
                    "source": "agent",
                    "message": _CONTENT_SENTINEL,
                    "is_copied_context": True,
                }
            )
        steps.append(
            {
                "step_id": 2,
                "timestamp": f"2026-12-01T10:0{number}:00Z",
                "source": "agent",
                "message": _CONTENT_SENTINEL,
                "tool_calls": [
                    {
                        "tool_call_id": "c",
                        "function_name": "exec",
                        "arguments": {"c": _CONTENT_SENTINEL},
                    }
                ],
                "metrics": {"prompt_tokens": 100 * (number + 1)},
            }
        )
        document: dict[str, object] = {
            "schema_version": "ATIF-v1.7",
            "session_id": "task-c__3" + (f"-cont-{number}" if number else ""),
            "agent": {"name": "terminus-2", "version": "2"},
            "steps": steps,
        }
        if number + 1 < len(names):
            document["continued_trajectory_ref"] = names[number + 1]
        (agent_dir / name).write_text(json.dumps(document), encoding="utf-8")
    normalized = tmp_path / "normalized.jsonl"

    # Act
    result = cli("validate", tmp_path / "job", "--format", "atif", "--normalized-out", normalized)

    # Assert
    result.assert_exit(0)
    assert_no_traceback(result)
    assert "valid: 7 event(s), 1 trace(s)" in result.stdout
    assert "[atif_continuation" not in result.stdout
    text = normalized.read_text(encoding="utf-8")
    assert _CONTENT_SENTINEL not in text
    rows = [json.loads(line) for line in text.splitlines()]
    assert {row["trace_id"] for row in rows} == {"task-c__3"}
    assert sum(row.get("input_tokens", 0) for row in rows) == 600
    assert "cont-2.step-2.call-1" in {row["step_id"] for row in rows}


def test_validate_reads_subagents_that_a_system_step_references(
    cli: Callable[..., CommandResult], tmp_path: Path
) -> None:
    # Arrange
    agent_dir = tmp_path / "job" / "task-d__4" / "agent"
    agent_dir.mkdir(parents=True)
    exec_call = {"tool_call_id": "c2", "function_name": "exec", "arguments": {}}
    summary = {
        "schema_version": "ATIF-v1.7",
        "trajectory_id": "summary",
        "agent": {"name": "terminus-2-summarization-summary", "version": "2"},
        "steps": [
            {
                "step_id": 1,
                "source": "agent",
                "message": _CONTENT_SENTINEL,
                "metrics": {"prompt_tokens": 50},
            }
        ],
    }
    document = {
        "schema_version": "ATIF-v1.7",
        "session_id": "task-d__4",
        "agent": {"name": "terminus-2", "version": "2"},
        "steps": [
            {"step_id": 1, "source": "user", "message": _CONTENT_SENTINEL},
            {
                "step_id": 2,
                "source": "agent",
                "message": _CONTENT_SENTINEL,
                "tool_calls": [exec_call],
            },
            {
                "step_id": 3,
                "source": "system",
                "message": _CONTENT_SENTINEL,
                "observation": {
                    "results": [
                        {
                            "subagent_trajectory_ref": [
                                {"trajectory_id": "summary"},
                                {"trajectory_path": "trajectory.summarization-1-questions.json"},
                            ]
                        }
                    ]
                },
            },
            {"step_id": 4, "source": "agent", "message": _CONTENT_SENTINEL},
        ],
        "subagent_trajectories": [summary],
    }
    (agent_dir / "trajectory.json").write_text(json.dumps(document), encoding="utf-8")
    normalized = tmp_path / "normalized.jsonl"

    # Act
    result = cli("validate", tmp_path / "job", "--format", "atif", "--normalized-out", normalized)

    # Assert
    result.assert_exit(0)
    assert_no_traceback(result)
    assert "valid: 6 event(s), 1 trace(s)" in result.stdout
    assert "[atif_external_subagent]" in result.stdout
    text = normalized.read_text(encoding="utf-8")
    assert _CONTENT_SENTINEL not in text
    rows = {json.loads(line)["step_id"]: json.loads(line) for line in text.splitlines()}
    assert rows["sub.summary.agent"]["parent_step_id"] == "agent"
    assert rows["sub.summary.step-1"]["input_tokens"] == 50
