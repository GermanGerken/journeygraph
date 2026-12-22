"""Integration tests: Harbor job directories with ATIF trajectories through the public API."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from journeygraph.api import analyze_file, load_preset, validate_file
from journeygraph.exceptions import FormatError, UsageError
from journeygraph.ingestion import read_records


def _trial(job: Path, name: str, reward: float | None, calls: list[str]) -> None:
    trial = job / name
    (trial / "agent").mkdir(parents=True)
    steps: list[dict[str, object]] = [{"step_id": 1, "source": "user", "message": "task text"}]
    for number, call in enumerate(calls, start=2):
        steps.append(
            {
                "step_id": number,
                "source": "agent",
                "message": "",
                "tool_calls": [
                    {"tool_call_id": f"c{number}", "function_name": call, "arguments": {}}
                ],
                "observation": {"results": [{"source_call_id": f"c{number}", "content": "x"}]},
            }
        )
    trajectory = {
        "schema_version": "ATIF-v1.7",
        "session_id": f"{name}__agent",
        "agent": {"name": "harness", "version": "1", "model_name": "model-x"},
        "steps": steps,
        "final_metrics": {"total_prompt_tokens": 1000, "total_completion_tokens": 50},
    }
    (trial / "agent" / "trajectory.json").write_text(json.dumps(trajectory), encoding="utf-8")
    result: dict[str, object] = {
        "started_at": "2026-12-01T10:00:00Z",
        "finished_at": "2026-12-01T10:30:00Z",
        "verifier_result": {"rewards": {"reward": reward}} if reward is not None else None,
        "exception_info": None,
    }
    (trial / "result.json").write_text(json.dumps(result), encoding="utf-8")


def _job(tmp_path: Path) -> Path:
    job = tmp_path / "jobs" / "dev"
    _trial(job, "roof-check__aaa", 1.0, ["exec", "write_file"])
    _trial(job, "roof-check__bbb", 0.4, ["exec", "exec", "write_file"])
    _trial(job, "cable-sizing__ccc", None, ["read_file"])
    return tmp_path / "jobs"


def test_a_harbor_job_directory_becomes_one_trace_per_trial(tmp_path: Path) -> None:
    # Arrange
    job = _job(tmp_path)

    # Act
    dataset = validate_file(job, input_format="atif", allow_metadata_keys=["workflow"])

    # Assert
    outcomes = {trace.trace_id: trace.outcome for trace in dataset.traces}
    assert outcomes == {
        "cable-sizing__ccc__agent": "unknown",
        "roof-check__aaa__agent": "success",
        "roof-check__bbb__agent": "failure",
    }
    roots = [event for event in dataset.events if event.operation_type == "agent"]
    assert {event.metadata["workflow"] for event in roots} == {"roof-check", "cable-sizing"}
    assert {event.input_tokens for event in roots} == {1000}
    assert "atif_synthetic_time" in {warning.code for warning in dataset.warnings}


def test_harbor_trials_without_a_trajectory_are_counted_in_one_warning(tmp_path: Path) -> None:
    # Arrange: two of five trials broke before the agent wrote a trajectory. The job's own result,
    # a file inside a trial, and an unreadable file are not trials.
    job = _job(tmp_path) / "dev"
    for name in ("broken__ddd", "broken__eee"):
        (job / name).mkdir()
        (job / name / "result.json").write_text(json.dumps({"trial_name": name}), encoding="utf-8")
    for name in ("roof-check__aaa", "roof-check__bbb", "cable-sizing__ccc"):
        path = job / name / "result.json"
        document = json.loads(path.read_text(encoding="utf-8")) | {"trial_name": name}
        path.write_text(json.dumps(document), encoding="utf-8")
    (job / "result.json").write_text(json.dumps({"n_total_trials": 5}), encoding="utf-8")
    nested = job / "broken__ddd" / "artifacts"
    nested.mkdir()
    (nested / "result.json").write_text(json.dumps({"trial_name": "inner"}), encoding="utf-8")
    (job / "notes").mkdir()
    (job / "notes" / "result.json").write_text("{", encoding="utf-8")

    # Act
    dataset = validate_file(job, input_format="atif")

    # Assert
    warnings = [item for item in dataset.warnings if item.code == "atif_missing_trajectory"]
    assert len(dataset.traces) == 3
    assert len(warnings) == 1
    assert "2 of 5 Harbor trial(s)" in warnings[0].message


def test_the_success_threshold_moves_partial_rewards_to_success(tmp_path: Path) -> None:
    # Arrange
    job = _job(tmp_path)

    # Act
    dataset = validate_file(job, input_format="atif", success_threshold=0.3)

    # Assert
    assert {trace.trace_id: trace.outcome for trace in dataset.traces}[
        "roof-check__bbb__agent"
    ] == "success"


def test_a_single_trajectory_file_is_accepted_without_a_trial_result(tmp_path: Path) -> None:
    # Arrange
    job = _job(tmp_path)
    single = tmp_path / "copy.json"
    single.write_text(
        (job / "dev" / "roof-check__aaa" / "agent" / "trajectory.json").read_text("utf-8"),
        encoding="utf-8",
    )

    # Act
    analysis = analyze_file(single, input_format="atif")

    # Assert
    assert [trace.outcome for trace in analysis.dataset.traces] == ["unknown"]
    assert analysis.report["schema_version"]


def test_read_records_supports_atif_directories(tmp_path: Path) -> None:
    # Act
    records = read_records(_job(tmp_path), "atif")

    # Assert
    assert {record.data["operation_type"] for record in records} == {"agent", "llm", "tool"}


def test_options_that_do_not_apply_to_atif_are_usage_errors(tmp_path: Path) -> None:
    # Arrange
    canonical = tmp_path / "events.jsonl"
    canonical.write_text("", encoding="utf-8")

    # Act / Assert
    with pytest.raises(UsageError, match="success-threshold"):
        validate_file(canonical, input_format="jsonl", success_threshold=0.5)
    with pytest.raises(UsageError, match="mapping"):
        validate_file(
            _job(tmp_path), input_format="atif", mapping=load_preset("langfuse-observations")
        )


def test_duplicate_sessions_and_empty_directories_are_format_errors(tmp_path: Path) -> None:
    # Arrange
    job = _job(tmp_path)
    duplicate = job / "dev" / "again__zzz" / "agent"
    duplicate.mkdir(parents=True)
    source = job / "dev" / "roof-check__aaa" / "agent" / "trajectory.json"
    reused = json.loads(source.read_text("utf-8"))
    reused["steps"] = reused["steps"][:-1]
    (duplicate / "trajectory.json").write_text(json.dumps(reused), encoding="utf-8")
    empty = tmp_path / "empty"
    empty.mkdir()

    # Act / Assert
    with pytest.raises(FormatError, match="duplicate_atif_trace"):
        validate_file(job, input_format="atif")
    with pytest.raises(FormatError, match="no_atif_trajectories"):
        validate_file(empty, input_format="atif")


def test_an_identical_exported_copy_is_imported_once_from_its_trial(tmp_path: Path) -> None:
    # Arrange: a run folder that also holds an exported copy of each trajectory, as the PLE
    # kit writes it; the copy sorts before the trial directory.
    job = _job(tmp_path)
    source = job / "dev" / "roof-check__aaa" / "agent" / "trajectory.json"
    copy = job / "artifacts" / "roof-check" / "trajectory.json"
    copy.parent.mkdir(parents=True)
    copy.write_bytes(source.read_bytes())

    # Act
    analysis = analyze_file(job, input_format="atif", cohort_key="workflow")

    # Assert
    dataset = analysis.dataset
    assert len(dataset.traces) == 3
    warnings = [issue for issue in dataset.warnings if issue.code == "atif_identical_copy"]
    assert [(issue.location, issue.message) for issue in warnings] == [
        (
            "file[artifacts/roof-check/trajectory.json]",
            "identical to file[dev/roof-check__aaa/agent/trajectory.json]; "
            "imported once from there",
        )
    ]
    cohorts = analysis.report["cohorts"]["items"]
    roof = next(c for c in cohorts if c["value"] == "roof-check")
    assert roof["trace_count"] == 2
    assert roof["scores"]["count"] == 2


def test_identical_trajectories_in_two_trials_stay_duplicates(tmp_path: Path) -> None:
    # Arrange
    job = _job(tmp_path)
    source = job / "dev" / "roof-check__aaa"
    _trial(job / "dev", "roof-check__ddd", 0.2, ["exec"])
    other = job / "dev" / "roof-check__ddd" / "agent" / "trajectory.json"
    other.write_bytes((source / "agent" / "trajectory.json").read_bytes())

    # Act / Assert
    with pytest.raises(FormatError, match="duplicate_atif_trace"):
        validate_file(job, input_format="atif")


def test_malformed_trajectory_json_is_a_format_error(tmp_path: Path) -> None:
    # Arrange
    job = _job(tmp_path)
    broken = job / "dev" / "roof-check__aaa" / "agent" / "trajectory.json"
    broken.write_text("{not json", encoding="utf-8")

    # Act / Assert
    with pytest.raises(FormatError, match="malformed_atif_json"):
        validate_file(job, input_format="atif")


def _continued_trial(job: Path, last_reference: str | None = None) -> Path:
    """A Terminus-2 style trial: trajectory.json continued in two more files."""

    agent = job / "fix-bug__ddd" / "agent"
    agent.mkdir(parents=True)

    def step(number: int, second: int, tokens: int, **fields: object) -> dict[str, object]:
        return {
            "step_id": number,
            "timestamp": f"2026-12-01T10:00:{second:02d}Z",
            "source": "agent",
            "message": "",
            "metrics": {"prompt_tokens": tokens, "completion_tokens": 5},
            **fields,
        }

    copied = step(1, 1, 100, is_copied_context=True)
    segments = [
        ("trajectory.json", [step(2, 1, 100)], "trajectory.cont-1.json"),
        ("trajectory.cont-1.json", [copied, step(2, 5, 300)], "trajectory.cont-2.json"),
        ("trajectory.cont-2.json", [copied, step(2, 9, 400)], None),
    ]
    if last_reference is not None:
        segments = [segments[0], (*segments[1][:2], last_reference)]
    for number, (name, steps, reference) in enumerate(segments):
        document: dict[str, object] = {
            "schema_version": "ATIF-v1.7",
            "session_id": "fix-bug__ddd" + (f"-cont-{number}" if number else ""),
            "agent": {"name": "terminus-2", "version": "2", "model_name": "model-x"},
            "steps": [{"step_id": 0, "source": "user", "message": "task"}, *steps],
        }
        if reference is not None:
            document["continued_trajectory_ref"] = reference
        (agent / name).write_text(json.dumps(document), encoding="utf-8")
    result = {
        "started_at": "2026-12-01T10:00:00Z",
        "finished_at": "2026-12-01T10:00:20Z",
        "verifier_result": {"rewards": {"reward": 1.0}},
    }
    (agent.parent / "result.json").write_text(json.dumps(result), encoding="utf-8")
    return job


def test_a_continued_trial_is_one_trace_with_every_segment(tmp_path: Path) -> None:
    # Arrange
    job = _continued_trial(tmp_path / "job")

    # Act
    dataset = validate_file(job, input_format="atif")

    # Assert
    assert [(trace.trace_id, trace.outcome) for trace in dataset.traces] == [
        ("fix-bug__ddd", "success")
    ]
    llm = [event for event in dataset.events if event.operation_type == "llm"]
    assert [event.step_id for event in llm] == ["step-2", "cont-1.step-2", "cont-2.step-2"]
    assert sum(event.input_tokens or 0 for event in llm) == 800
    assert "atif_continuation_not_followed" not in {w.code for w in dataset.warnings}


@pytest.mark.parametrize(
    "reference",
    [
        "trajectory.cont-9.json",
        "../elsewhere/trajectory.cont-2.json",
        "trajectory.json",
        "./trajectory.cont-1.json",
    ],
)
def test_a_continuation_that_cannot_be_followed_is_warned(tmp_path: Path, reference: str) -> None:
    # Arrange
    job = _continued_trial(tmp_path / "job", last_reference=reference)

    # Act
    dataset = validate_file(job, input_format="atif")

    # Assert
    warnings = [w for w in dataset.warnings if w.code == "atif_continuation_not_followed"]
    assert [w.location for w in warnings] == [
        "file[fix-bug__ddd/agent/trajectory.cont-1.json].continued_trajectory_ref"
    ]
    assert sum(event.input_tokens or 0 for event in dataset.events) == 400
