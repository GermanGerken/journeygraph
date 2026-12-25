"""Integration tests: two Harbor job directories compared through the public Python API."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from journeygraph.api import compare_jobs
from journeygraph.exceptions import UsageError


def _trial(job: Path, name: str, **fields: object) -> None:
    directory = job / name
    directory.mkdir(parents=True)
    result = {
        "id": f"{job}/{name}",
        "trial_name": name,
        "task_name": name.split("__")[0],
        "source": "bench",
        "agent_info": {
            "name": "agent-x",
            "version": "1.0",
            "model_info": {"name": "m-1", "provider": "lab"},
        },
        "agent_result": {"n_input_tokens": 1000, "n_output_tokens": 10, "cost_usd": 0.5},
        "agent_execution": {
            "started_at": "2026-12-01T10:00:00Z",
            "finished_at": "2026-12-01T10:01:00Z",
        },
        "verifier_result": {"rewards": {"reward": 1.0}},
        **fields,
    }
    (directory / "result.json").write_text(json.dumps(result), encoding="utf-8")


def _job(path: Path, tasks: int = 12, **fields: object) -> Path:
    for index in range(tasks):
        _trial(path, f"task-{index}__1", **fields)
    return path


def _agent(name: str, version: str = "1.0", model: str = "m-1") -> dict[str, object]:
    return {
        "agent_info": {
            "name": name,
            "version": version,
            "model_info": {"name": model, "provider": "lab"},
        }
    }


def _side(payload: Mapping[str, Any], name: str) -> tuple[object, ...]:
    side = payload[name]
    return (side["name"], side["agent"], side["agent_versions"], side["model"], side["trials"])


def test_the_payload_describes_both_jobs(tmp_path: Path) -> None:
    # Arrange: the candidate mixes two versions and has one trajectory.
    old, new = _job(tmp_path / "old"), _job(tmp_path / "new", **_agent("agent-x", "2.0"))
    _trial(new, "task-0__2", **_agent("agent-x", "2.1"))
    (new / "task-0__2" / "agent").mkdir()
    (new / "task-0__2" / "agent" / "trajectory.json").write_text("{}", encoding="utf-8")

    # Act
    payload: Mapping[str, Any] = compare_jobs(old, new)

    # Assert
    assert payload["compare_schema_version"] == "1.1"
    assert _side(payload, "baseline") == ("old", "agent-x", ["1.0"], "lab/m-1", 12)
    assert _side(payload, "candidate") == ("new", "agent-x", ["2.0", "2.1"], "lab/m-1", 13)
    assert (payload["baseline"]["trajectories"], payload["candidate"]["trajectories"]) == (0, 1)
    assert payload["tasks"] == {
        "common": 12,
        "dataset_names": None,
        "left_out": [],
        "changed": [],
    }
    assert [metric["name"] for metric in payload["metrics"]] == [
        "reward",
        "cost_usd",
        "agent_seconds",
        "tokens",
    ]
    assert str(tmp_path) not in json.dumps(payload)


def test_jobs_with_the_same_directory_name_are_told_apart(tmp_path: Path) -> None:
    # Arrange
    old, new = _job(tmp_path / "v1" / "jobs", 1), _job(tmp_path / "v2" / "jobs", 1)

    # Act
    payload: Mapping[str, Any] = compare_jobs(old, new)

    # Assert
    names = [payload[side]["name"] for side in ("baseline", "candidate")]
    assert names == ["v1/jobs", "v2/jobs"]


def test_a_selection_applies_to_the_job_that_needs_it(tmp_path: Path) -> None:
    # Arrange: only the new job ran two agents, one of them with two models.
    old = _job(tmp_path / "old", 2)
    new = _job(tmp_path / "new", 2)
    _trial(new, "task-0__2", **_agent("agent-y"))
    _trial(new, "task-1__2", **_agent("agent-y", model="m-2"))

    # Act
    payload: Mapping[str, Any] = compare_jobs(old, new, agent="agent-y", model="m-2")

    # Assert
    assert _side(payload, "baseline")[1:] == ("agent-x", ["1.0"], "lab/m-1", 2)
    assert _side(payload, "candidate")[1:] == ("agent-y", ["1.0"], "lab/m-2", 1)


@pytest.mark.parametrize(
    ("selection", "message"),
    [
        ({"agent": "agent-z"}, r"from agent agent-z; found: agent-x, agent-y"),
        ({"model": "m-9"}, r"from model m-9; found: lab/m-1"),
        ({"reward": "speed"}, r"the reward speed; found: reward"),
    ],
)
def test_a_name_that_neither_job_has_is_an_error(
    tmp_path: Path, selection: dict[str, str], message: str
) -> None:
    # Arrange
    old, new = _job(tmp_path / "old", 1), _job(tmp_path / "new", 1, **_agent("agent-y"))

    # Act / Assert
    with pytest.raises(UsageError, match=message):
        compare_jobs(old, new, **selection)


def test_different_rewards_need_a_choice(tmp_path: Path) -> None:
    # Arrange
    old = _job(tmp_path / "old", 1, verifier_result={"rewards": {"reward": 1.0, "tests": 0.5}})
    new = _job(tmp_path / "new", 1, verifier_result={"rewards": {"tests": 0.7}})

    # Act
    payload: Mapping[str, Any] = compare_jobs(old, new, reward="tests")

    # Assert
    assert payload["reward"] == {"key": "tests", "binary": False}
    with pytest.raises(UsageError, match="different rewards; choose one that both have"):
        compare_jobs(old, new)


def test_a_local_dataset_and_a_task_run_on_its_own_are_compared(tmp_path: Path) -> None:
    # Arrange: Harbor names a local dataset after its folder and records none for a single task.
    old = _job(tmp_path / "old", 2, source="tasks")
    new = _job(tmp_path / "new", 1, source=None)

    # Act
    payload: Mapping[str, Any] = compare_jobs(old, new)

    # Assert
    assert payload["tasks"]["common"] == 1
    assert payload["tasks"]["dataset_names"] == {"baseline": "tasks", "candidate": None}


def test_jobs_without_a_common_counted_task_are_an_error(tmp_path: Path) -> None:
    # Arrange: other tasks from another dataset, and a job in which every trial broke.
    old = _job(tmp_path / "old", 2)
    other = tmp_path / "other"
    for index in range(3):
        _trial(other, f"other-task-{index}__1", source="bench-2")
    broken = _job(
        tmp_path / "broken",
        2,
        verifier_result=None,
        exception_info={"exception_type": "EnvironmentStartTimeoutError"},
    )

    # Act / Assert
    with pytest.raises(
        UsageError, match=r"baseline has 2 task\(s\), 2 with .* candidate has 3 task\(s\), 3 with"
    ):
        compare_jobs(old, other)
    with pytest.raises(UsageError, match=r"candidate has 2 task\(s\), 0 with a trial that counts"):
        compare_jobs(old, broken)


def test_reader_warnings_name_their_side(tmp_path: Path) -> None:
    # Arrange
    old, new = _job(tmp_path / "old", 1), _job(tmp_path / "new", 1)
    (new / "task-1__1").mkdir()
    (new / "task-1__1" / "config.json").write_text('{"trial_name": "task-1__1"}', encoding="utf-8")

    # Act
    payload: Mapping[str, Any] = compare_jobs(old, new)

    # Assert
    assert [(item["side"], item["code"]) for item in payload["warnings"]] == [
        ("candidate", "harbor_unfinished_trial")
    ]
