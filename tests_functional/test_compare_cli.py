"""Black-box acceptance tests: two Harbor jobs compared through the installed CLI."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from tests_functional.helpers import CommandResult, assert_no_traceback, read_json

_CONTENT_SENTINEL = "compare-cli-leak-sentinel"
_TASKS = 12
_ATTEMPTS = 3

_Cli = Callable[..., CommandResult]


def _write_job(
    job: Path,
    version: str,
    cost_factor: float = 1.0,
    broken: int = 0,
    trajectories: bool = False,
    dataset: str = "demo",
) -> Path:
    """Three attempts at twelve tasks; the first attempt at the first ``broken`` tasks failed."""

    for task in range(_TASKS):
        for attempt in range(_ATTEMPTS):
            name = f"task-{task:02d}__{attempt}"
            failed = attempt == 0 and task < broken
            # Costs differ between tasks and attempts, by a fixed pattern instead of chance.
            wobble = 1 + ((task * 7 + attempt * 5) % 11 - 5) / 50
            seconds = round(60 * (1 + task % 4) * wobble * cost_factor)
            result = {
                "id": f"{job.name}-{name}",
                "trial_name": name,
                "task_name": f"demo/task-{task:02d}",
                "source": dataset,
                "agent_info": {
                    "name": "my-agent",
                    "version": version,
                    "model_info": {"name": "model-x", "provider": "lab"},
                },
                "agent_result": {
                    "n_input_tokens": seconds * 1000,
                    "n_output_tokens": seconds * 10,
                    "cost_usd": seconds / 100,
                },
                "agent_execution": {
                    "started_at": "2026-12-01T10:00:00Z",
                    "finished_at": f"2026-12-01T10:{seconds // 60:02d}:{seconds % 60:02d}Z",
                },
                "verifier_result": None
                if failed
                else {"rewards": {"reward": float((task + attempt + broken) % 2)}},
                "exception_info": {
                    "exception_type": "EnvironmentStartTimeoutError",
                    "exception_message": _CONTENT_SENTINEL,
                    "exception_traceback": _CONTENT_SENTINEL,
                }
                if failed
                else None,
            }
            trial = job / name
            trial.mkdir(parents=True)
            (trial / "result.json").write_text(json.dumps(result), encoding="utf-8")
            if trajectories and not failed:
                trajectory = {
                    "schema_version": "ATIF-v1.7",
                    "session_id": result["id"],
                    "agent": {"name": "my-agent", "version": version},
                    "steps": [
                        {"step_id": 1, "source": "user", "message": _CONTENT_SENTINEL},
                        {"step_id": 2, "source": "agent", "message": _CONTENT_SENTINEL},
                    ],
                }
                (trial / "agent").mkdir()
                (trial / "agent" / "trajectory.json").write_text(
                    json.dumps(trajectory), encoding="utf-8"
                )
    return job


@pytest.fixture
def jobs(tmp_path: Path) -> Path:
    _write_job(tmp_path / "old", "1.4")
    _write_job(tmp_path / "new", "1.5", cost_factor=1.3, broken=4)
    return tmp_path


def _verdicts(stdout: str) -> dict[str, str]:
    """Metric to verdict, from the rows between the header row and the next empty line."""

    lines = stdout.splitlines()
    start = next(index for index, line in enumerate(lines) if line.endswith("verdict")) + 1
    rows = [line.split("   ") for line in lines[start : lines.index("", start)]]
    return {row[0].strip(): row[-1].strip() for row in rows}


def test_two_jobs_give_a_verdict_per_metric_without_options(cli: _Cli, jobs: Path) -> None:
    # Act
    result = cli("compare", "old", "new", cwd=jobs)

    # Assert
    result.assert_exit(0)
    assert_no_traceback(result)
    assert "baseline: old, 36 trials, agent my-agent 1.4, model lab/model-x" in result.stdout
    assert "candidate: new, 36 trials, agent my-agent 1.5, model lab/model-x" in result.stdout
    assert "12 common tasks" in result.stdout
    assert _verdicts(result.stdout) == {
        "success": "can't tell",
        "cost": "changed: higher",
        "agent time": "changed: longer",
        "tokens": "changed: higher",
    }
    assert "4 of 36 candidate trials (EnvironmentStartTimeoutError: 4)" in result.stdout
    assert _CONTENT_SENTINEL not in result.stdout
    # Without trajectories there is nothing for `diff` to read, and nothing was written.
    assert "journeygraph diff" not in result.stdout
    assert sorted(path.name for path in jobs.iterdir()) == ["new", "old"]


def test_a_job_compared_with_itself_has_no_change_and_a_warning(cli: _Cli, jobs: Path) -> None:
    # Act
    result = cli("compare", "old", "old", cwd=jobs)

    # Assert
    result.assert_exit(0)
    assert set(_verdicts(result.stdout).values()) == {"can't tell"}
    assert "36 trials with the same id in both jobs" in result.stdout


def test_a_dataset_with_another_name_in_each_job_is_compared_with_a_warning(
    cli: _Cli, tmp_path: Path
) -> None:
    # Arrange: the same tasks, once from a local folder and once from a registry.
    _write_job(tmp_path / "old", "1.4", dataset="tasks")
    _write_job(tmp_path / "new", "1.5", dataset="lab/demo")

    # Act
    result = cli("compare", "old", "new", cwd=tmp_path)

    # Assert
    result.assert_exit(0)
    assert "12 common tasks" in result.stdout
    assert (
        "Warning: the dataset is called tasks in the baseline and is called lab/demo"
        in result.stdout
    )


def test_json_and_markdown_are_written_and_protected(cli: _Cli, jobs: Path) -> None:
    # Arrange
    outputs = ("--json", "out/compare.json", "--markdown", "out/compare.md")

    # Act
    first = cli("compare", "old", "new", *outputs, cwd=jobs)
    payload = read_json(jobs / "out" / "compare.json")
    markdown = (jobs / "out" / "compare.md").read_text(encoding="utf-8")
    refused = cli("compare", "old", "new", *outputs, cwd=jobs)
    forced = cli("compare", "old", "new", *outputs, "--force", cwd=jobs)

    # Assert
    first.assert_exit(0)
    assert payload["compare_schema_version"] == "1.1"
    assert payload["candidate"]["not_counted"] == {"EnvironmentStartTimeoutError": 4}
    assert {metric["name"]: metric["verdict"] for metric in payload["metrics"]} == {
        "reward": "can't tell",
        "cost_usd": "changed",
        "agent_seconds": "changed",
        "tokens": "changed",
    }
    assert "| cost | " in markdown
    assert _CONTENT_SENTINEL not in json.dumps(payload) + markdown
    refused.assert_exit(4)
    assert "--force" in refused.stderr
    forced.assert_exit(0)
    assert read_json(jobs / "out" / "compare.json") == payload


def test_the_suggested_diff_command_runs(cli: _Cli, tmp_path: Path) -> None:
    # Arrange
    _write_job(tmp_path / "old", "1.4", trajectories=True)
    _write_job(tmp_path / "new", "1.5", trajectories=True)

    # Act
    result = cli("compare", "old", "new", cwd=tmp_path)
    command = next(
        line.split() for line in result.stdout.splitlines() if "journeygraph diff" in line
    )
    diff = cli(*command[1:], cwd=tmp_path)

    # Assert
    assert command[:4] == ["journeygraph", "diff", "old", "new"]
    diff.assert_exit(0)
    assert (tmp_path / "diff" / "diff.html").is_file()


def test_the_suggestion_quotes_paths_and_is_left_out_for_a_selection(
    cli: _Cli, tmp_path: Path
) -> None:
    # Arrange: a directory name that a shell would split.
    _write_job(tmp_path / "old run", "1.4", trajectories=True)
    _write_job(tmp_path / "new", "1.5", trajectories=True)

    # Act
    result = cli("compare", "old run", "new", cwd=tmp_path)
    selected = cli("compare", "old run", "new", "--agent", "my-agent", cwd=tmp_path)

    # Assert
    assert "journeygraph diff 'old run' new --format atif --output-dir diff\n" in result.stdout
    selected.assert_exit(0)
    assert "journeygraph diff" not in selected.stdout


@pytest.mark.parametrize(
    ("arguments", "code", "message"),
    [
        (("old", "missing"), 3, "does not exist"),
        (("old/task-00__0/result.json", "new"), 2, "not_a_harbor_job"),
        (("old", "new", "--agent", "other"), 2, "found: my-agent"),
        (("old", "new", "--reward", "speed"), 2, "found: reward"),
        (("old", "new", "--json", "x", "--markdown", "x"), 2, "different paths"),
        (("old",), 2, "candidate"),
    ],
)
def test_wrong_input_is_one_error_with_a_documented_exit_code(
    cli: _Cli, jobs: Path, arguments: tuple[str, ...], code: int, message: str
) -> None:
    # Act
    result = cli("compare", *arguments, cwd=jobs)

    # Assert
    result.assert_exit(code)
    assert_no_traceback(result)
    assert message in result.stderr
    assert result.stdout == ""
