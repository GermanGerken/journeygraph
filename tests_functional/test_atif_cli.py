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
