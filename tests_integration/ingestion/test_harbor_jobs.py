"""Integration tests: Harbor job directories read from disk."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from journeygraph.exceptions import FileOperationError, FormatError, UsageError
from journeygraph.ingestion.harbor import HarborJobs, check_selection, read_harbor_jobs


def _write(path: Path, document: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document), encoding="utf-8")


def _trial(job: Path, name: str, **fields: object) -> Path:
    directory = job / name
    _write(directory / "config.json", {"trial_name": name})
    _write(
        directory / "result.json",
        {
            "id": f"{job.name}/{name}",
            "trial_name": name,
            "task_name": name.split("__")[0],
            "agent_info": {"name": "agent-x", "model_info": {"name": "m-1", "provider": "lab"}},
            "verifier_result": {"rewards": {"reward": 1.0}},
            **fields,
        },
    )
    return directory


def _job(root: Path, name: str, *trials: str) -> Path:
    job = root / name
    _write(job / "config.json", {"job_name": name, "n_attempts": 1})
    _write(job / "result.json", {"id": name, "n_total_trials": len(trials), "stats": {}})
    for trial in trials:
        _trial(job, trial)
    return job


def _codes(jobs: HarborJobs) -> dict[str, str]:
    return {warning.code: warning.message for warning in jobs.warnings}


def test_a_job_directory_gives_its_trials_without_trajectories(tmp_path: Path) -> None:
    # Arrange
    job = _job(tmp_path, "old", "task-b__1", "task-a__1")

    # Act
    jobs = read_harbor_jobs(job)

    # Assert: path order, and the job's own result.json is not a trial.
    assert [(trial.location, trial.task) for trial in jobs.trials] == [
        ("task-a__1", "task-a"),
        ("task-b__1", "task-b"),
    ]
    assert (jobs.reward_key, jobs.warnings) == ("reward", ())


def test_a_directory_of_jobs_and_a_single_trial_are_accepted(tmp_path: Path) -> None:
    # Arrange: leaderboard submissions often have one job per attempt.
    for attempt in ("run-1", "run-2"):
        _job(tmp_path / "jobs", attempt, "task-a__1")

    # Act
    several = read_harbor_jobs(tmp_path / "jobs")
    single = read_harbor_jobs(tmp_path / "jobs" / "run-1" / "task-a__1")

    # Assert
    assert [trial.location for trial in several.trials] == ["run-1/task-a__1", "run-2/task-a__1"]
    assert [trial.location for trial in single.trials] == ["task-a__1"]


def test_every_trial_directory_is_read_or_named(tmp_path: Path) -> None:
    # Arrange: one trial still runs, two results are damaged, and one trial's agent left files
    # that look like a trial of their own.
    job = _job(tmp_path, "old", "task-a__1", "task-b__1", "task-c__1", "task-d__1")
    (job / "task-b__1" / "result.json").unlink()
    (job / "task-c__1" / "result.json").write_text('{"trial_name": ', encoding="utf-8")
    _write(job / "task-d__1" / "result.json", {"other": 1})
    _trial(job / "task-a__1" / "artifacts", "inner__1")
    _trial(job / "task-b__1" / "agent", "inner__2")

    # Act
    jobs = read_harbor_jobs(job)

    # Assert
    assert [trial.location for trial in jobs.trials] == ["task-a__1"]
    codes = _codes(jobs)
    assert set(codes) == {"harbor_unfinished_trial", "harbor_unreadable_result"}
    assert codes["harbor_unfinished_trial"].startswith("1 trial(s)")
    assert codes["harbor_unreadable_result"].startswith("2 trial(s)")


def test_a_copied_job_is_counted_once(tmp_path: Path) -> None:
    # Arrange: a second copy would make the same runs look like more evidence.
    _job(tmp_path / "jobs", "old", "task-a__1", "task-b__1")
    copy = tmp_path / "jobs" / "old-backup"
    for name in ("task-a__1", "task-b__1"):
        _trial(copy, name, id=f"old/{name}")

    # Act
    jobs = read_harbor_jobs(tmp_path / "jobs")

    # Assert
    assert [trial.location for trial in jobs.trials] == ["old/task-a__1", "old/task-b__1"]
    assert _codes(jobs)["harbor_duplicate_trial"].startswith("2 trial(s)")


def test_one_agent_and_model_must_be_chosen_from_a_mixed_job(tmp_path: Path) -> None:
    # Arrange
    job = _job(tmp_path, "mixed", "task-a__1")
    other = {"name": "agent-y", "model_info": {"name": "m-1", "provider": "lab"}}
    _trial(job, "task-a__2", agent_info=other)
    _trial(job, "task-a__3", agent_info={**other, "model_info": {"name": "m-2", "provider": "lab"}})

    # Act / Assert
    with pytest.raises(UsageError, match=r"2 agents: agent-x, agent-y; choose one with --agent"):
        read_harbor_jobs(job)
    with pytest.raises(UsageError, match=r"2 models: lab/m-1, lab/m-2; choose one with --model"):
        read_harbor_jobs(job, agent="agent-y")
    with pytest.raises(UsageError, match=r"agent agent-z; found: agent-x, agent-y"):
        read_harbor_jobs(job, agent="agent-z")
    with pytest.raises(UsageError, match=r"model m-3; found: lab/m-1, lab/m-2"):
        read_harbor_jobs(job, agent="agent-y", model="m-3")
    for name in ("m-2", "lab/m-2"):
        chosen = read_harbor_jobs(job, agent="agent-y", model=name)
        assert [trial.location for trial in chosen.trials] == ["task-a__3"]
        assert (chosen.agent, chosen.model) == ("agent-y", "lab/m-2")


def test_a_job_of_one_agent_needs_no_selection_but_the_name_must_be_in_some_job(
    tmp_path: Path,
) -> None:
    # Arrange: the names of the other job's agent and model.
    old = read_harbor_jobs(_job(tmp_path, "old", "task-a__1"), agent="agent-y", model="m-2")
    new = _trial(
        tmp_path / "new",
        "task-a__1",
        agent_info={"name": "agent-y", "model_info": {"name": "m-2", "provider": "lab"}},
    )
    both = (old, read_harbor_jobs(new.parent))

    # Act / Assert
    assert (old.agent, old.model) == ("agent-x", "lab/m-1")
    check_selection(both, None, None)
    check_selection(both, "agent-y", "m-2")
    with pytest.raises(UsageError, match=r"agent agent-z; found: agent-x, agent-y"):
        check_selection(both, "agent-z", None)
    with pytest.raises(UsageError, match=r"model m-3; found: lab/m-1, lab/m-2"):
        check_selection(both, "agent-y", "m-3")


def test_names_in_an_error_have_no_control_characters(tmp_path: Path) -> None:
    # Arrange
    job = _job(tmp_path, "mixed", "task-a__1")
    _trial(job, "task-a__2", agent_info={"name": "agent-\x1b[31m"})

    # Act / Assert
    with pytest.raises(UsageError, match=r"2 agents: agent-\?\[31m, agent-x;"):
        read_harbor_jobs(job)


def test_a_trial_says_whether_it_has_a_trajectory(tmp_path: Path) -> None:
    # Arrange
    job = _job(tmp_path, "old", "task-a__1", "task-b__1")
    _write(job / "task-b__1" / "agent" / "trajectory.json", {})

    # Act / Assert
    assert [trial.has_trajectory for trial in read_harbor_jobs(job).trials] == [False, True]


def test_the_reward_is_named_when_there_are_several(tmp_path: Path) -> None:
    # Arrange
    def rewards(name: str, **values: float) -> Path:
        job = tmp_path / name
        _trial(job, "task-a__1", verifier_result={"rewards": values})
        return job

    usual = rewards("usual", reward=1.0, style=0.5)
    single = rewards("single", score=0.5)
    several = rewards("several", style=0.5, tests=1.0)

    # Act / Assert
    assert read_harbor_jobs(usual).reward_key == "reward"
    assert read_harbor_jobs(usual, reward="style").reward_key == "style"
    assert read_harbor_jobs(single).reward_key == "score"
    assert read_harbor_jobs(rewards("none")).reward_key is None
    with pytest.raises(UsageError, match=r"2 rewards: style, tests; choose one with --reward"):
        read_harbor_jobs(several)
    with pytest.raises(UsageError, match=r"the reward speed; found: style, tests"):
        read_harbor_jobs(several, reward="speed")


def test_inputs_that_are_not_a_job_are_errors(tmp_path: Path) -> None:
    # Arrange: a job directory in which nothing has finished yet.
    started = tmp_path / "started"
    _write(started / "task-a__1" / "config.json", {"trial_name": "task-a__1"})

    # Act / Assert
    with pytest.raises(FormatError, match=r"\[no_harbor_trials\].*1 unfinished, 0 unreadable"):
        read_harbor_jobs(started)
    with pytest.raises(FormatError, match=r"\[not_a_harbor_job\]"):
        read_harbor_jobs(started / "task-a__1" / "config.json")
    with pytest.raises(FileOperationError, match="does not exist"):
        read_harbor_jobs(tmp_path / "missing")
