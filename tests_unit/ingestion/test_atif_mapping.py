"""Unit tests for the pure ATIF trajectory mapping."""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import pytest

from journeygraph.exceptions import FormatError
from journeygraph.ingestion.atif import TrialResult, map_trajectory, parse_trial_result

_CONTENT_SENTINEL = "atif-content-leak-sentinel"


def _trajectory(steps: list[dict[str, object]], **root: object) -> dict[str, object]:
    document: dict[str, object] = {
        "schema_version": "ATIF-v1.7",
        "session_id": "task-a__run1__agent",
        "agent": {"name": "demo-harness", "version": "1.2", "model_name": "model-x"},
        "steps": steps,
    }
    document.update(root)
    return document


def _agent_step(
    step_id: int, calls: list[str], *, timestamp: str | None = None, **fields: object
) -> dict[str, object]:
    step: dict[str, object] = {
        "step_id": step_id,
        "source": "agent",
        "message": _CONTENT_SENTINEL,
        "reasoning_content": _CONTENT_SENTINEL,
        "tool_calls": [
            {
                "tool_call_id": f"c{step_id}-{index}",
                "function_name": name,
                "arguments": {"command": _CONTENT_SENTINEL},
            }
            for index, name in enumerate(calls)
        ],
        "observation": {
            "results": [
                {"source_call_id": f"c{step_id}-{index}", "content": _CONTENT_SENTINEL}
                for index in range(len(calls))
            ]
        },
    }
    if timestamp is not None:
        step["timestamp"] = timestamp
    step.update(fields)
    return step


def _records(document: dict[str, object], **options: Any) -> list[dict[str, object]]:
    imported = map_trajectory(document, location="file[t]", fallback_trace_id="t", **options)
    return [dict(record.data) for record in imported.records]


def test_maps_agent_inference_and_tool_steps() -> None:
    # Arrange
    document = _trajectory(
        [
            {"step_id": 1, "source": "user", "message": _CONTENT_SENTINEL},
            _agent_step(
                2,
                ["exec", "read_file"],
                metrics={"prompt_tokens": 120, "completion_tokens": 7, "cost_usd": 0.25},
            ),
            _agent_step(3, []),
        ]
    )

    # Act
    records = _records(document)

    # Assert
    shape = [
        (r["step_id"], r.get("parent_step_id"), r["operation_type"], r["component"])
        for r in records
    ]
    assert shape == [
        ("agent", None, "agent", "demo-harness"),
        ("step-2", "agent", "llm", "chat"),
        ("step-2.call-1", "step-2", "tool", "exec"),
        ("step-2.call-2", "step-2", "tool", "read_file"),
        ("step-3", "agent", "llm", "chat"),
    ]
    assert records[0]["metadata"] == {"model": "model-x", "version": "1.2"}
    assert records[1]["metadata"] == {"model": "model-x"}
    assert (records[1]["input_tokens"], records[1]["output_tokens"]) == (120, 7)
    assert records[1]["cost_usd"] == Decimal("0.25")
    assert {r["trace_id"] for r in records} == {"task-a__run1__agent"}
    assert all(r["status"] == "unset" for r in records)


def test_content_fields_are_never_read() -> None:
    # Arrange
    document = _trajectory([_agent_step(1, ["exec"])], notes=_CONTENT_SENTINEL)

    # Act
    records = _records(document)

    # Assert
    assert _CONTENT_SENTINEL not in json.dumps(records, default=str)


def test_dispatch_steps_and_copied_context_produce_no_inference() -> None:
    # Arrange
    document = _trajectory(
        [
            {"step_id": 1, "source": "system", "message": "s"},
            _agent_step(2, ["exec"], llm_call_count=0),
            _agent_step(3, ["exec"], is_copied_context=True),
            _agent_step(4, [], model_name="model-y"),
        ]
    )

    # Act
    records = _records(document)

    # Assert
    assert [(r["step_id"], r.get("parent_step_id")) for r in records] == [
        ("agent", None),
        ("step-2.call-1", "agent"),
        ("step-4", "agent"),
    ]
    assert records[2]["metadata"] == {"model": "model-y"}


@pytest.mark.parametrize(
    ("root", "expected"),
    [
        ({}, "task-a__run1__agent"),
        ({"session_id": None, "trajectory_id": "traj/7"}, "traj-7"),
        ({"session_id": None}, "jobs-dev-trial"),
    ],
)
def test_trace_id_falls_back_from_session_to_trajectory_to_path(
    root: dict[str, object], expected: str
) -> None:
    # Arrange
    document = _trajectory([_agent_step(1, [])], **root)

    # Act
    imported = map_trajectory(document, location="file[x]", fallback_trace_id="jobs/dev/trial")

    # Assert
    assert imported.records[0].data["trace_id"] == expected


def test_missing_timestamps_give_ordered_synthetic_times_and_a_warning() -> None:
    # Arrange
    document = _trajectory([_agent_step(1, ["exec"]), _agent_step(2, ["exec"])])
    trial = TrialResult(
        task="task-a", started_ns=1_767_225_600_000_000_000, finished_ns=None, reward=None
    )

    # Act
    imported = map_trajectory(document, location="file[t]", fallback_trace_id="t", trial=trial)

    # Assert
    times = [record.timestamp_ns for record in imported.records]
    assert times == sorted(times) and len(set(times)) == len(times)
    assert imported.records[0].data["timestamp"] == "2026-01-01T00:00:00.000000000Z"
    assert {record.data["duration_ms"] for record in imported.records} == {Decimal("0.000")}
    assert [warning.code for warning in imported.warnings] == ["atif_synthetic_time"]


def test_step_lasts_until_the_next_step_and_the_last_until_the_trial_ends() -> None:
    # Arrange
    document = _trajectory(
        [
            _agent_step(1, ["exec"], timestamp="2026-01-01T00:00:01Z"),
            _agent_step(2, [], timestamp="2026-01-01T00:00:03.5Z"),
        ]
    )
    trial = TrialResult(
        task=None,
        started_ns=1_767_225_600_000_000_000,
        finished_ns=1_767_225_610_000_000_000,
        reward=None,
    )

    # Act
    imported = map_trajectory(document, location="file[t]", fallback_trace_id="t", trial=trial)

    # Assert
    durations = {record.data["step_id"]: record.data["duration_ms"] for record in imported.records}
    assert durations["step-1"] == Decimal("2500.000")
    assert durations["step-2"] == Decimal("6500.000")
    assert durations["agent"] == Decimal("10000.000")
    assert not imported.warnings


def test_extra_status_on_a_call_or_its_result_sets_the_tool_status() -> None:
    # Arrange
    step = _agent_step(1, ["exec", "exec", "exec"])
    step["tool_calls"][0]["extra"] = {"status": "ERROR"}  # type: ignore[index]
    step["observation"]["results"][1]["extra"] = {"status": "ok"}  # type: ignore[index]
    step["observation"]["results"][2]["extra"] = {"status": "maybe"}  # type: ignore[index]

    # Act
    records = _records(_trajectory([step]))

    # Assert
    assert [r["status"] for r in records if r["operation_type"] == "tool"] == [
        "error",
        "ok",
        "unset",
    ]


def test_embedded_subagent_nests_under_the_calling_tool_and_files_are_warned() -> None:
    # Arrange
    step = _agent_step(1, ["delegate"])
    step["observation"]["results"][0]["subagent_trajectory_ref"] = [  # type: ignore[index]
        {"trajectory_id": "helper-1"},
        {"trajectory_path": "other.json"},
    ]
    sub = _trajectory([_agent_step(1, ["exec"])], trajectory_id="helper-1")
    sub["agent"] = {"name": "helper", "version": "1"}
    document = _trajectory([step], subagent_trajectories=[sub])

    # Act
    imported = map_trajectory(document, location="file[t]", fallback_trace_id="t")

    # Assert
    shape = [(r.data["step_id"], r.data.get("parent_step_id")) for r in imported.records]
    assert shape == [
        ("agent", None),
        ("step-1", "agent"),
        ("step-1.call-1", "step-1"),
        ("sub.helper-1.agent", "step-1.call-1"),
        ("sub.helper-1.step-1", "sub.helper-1.agent"),
        ("sub.helper-1.step-1.call-1", "sub.helper-1.step-1"),
    ]
    assert "atif_external_subagent" in {warning.code for warning in imported.warnings}


@pytest.mark.parametrize("version", ["ATIF-v2.0", "ATIF-v1.9", 1.7, None])
def test_unsupported_versions_are_rejected(version: object) -> None:
    # Arrange
    document = _trajectory([], schema_version=version)

    # Act / Assert
    with pytest.raises(FormatError, match="unsupported_atif_version"):
        map_trajectory(document, location="file[t]", fallback_trace_id="t")


def test_a_trajectory_without_steps_is_rejected() -> None:
    with pytest.raises(FormatError, match="invalid_atif_trajectory"):
        map_trajectory(
            {"schema_version": "ATIF-v1.8", "agent": {}}, location="f", fallback_trace_id="t"
        )


@pytest.mark.parametrize(
    ("reward", "threshold", "outcome"),
    [(1.0, 1.0, "success"), (0.4, 1.0, "failure"), (0.4, 0.3, "success"), (None, 1.0, None)],
)
def test_trial_reward_sets_the_outcome_and_task_metadata(
    reward: float | None, threshold: float, outcome: str | None
) -> None:
    # Arrange
    trial = TrialResult(task="task-a", started_ns=None, finished_ns=None, reward=reward)

    # Act
    root = _records(_trajectory([_agent_step(1, [])]), trial=trial, success_threshold=threshold)[0]

    # Assert
    assert root.get("outcome") == outcome
    assert root["metadata"]["workflow"] == "task-a"  # type: ignore[index]


def test_final_metrics_go_on_the_root_only_without_step_metrics() -> None:
    # Arrange
    final = {"total_prompt_tokens": 900, "total_completion_tokens": 40, "total_cost_usd": 1.5}
    without = _trajectory([_agent_step(1, [])], final_metrics=final)
    with_steps = _trajectory(
        [_agent_step(1, [], metrics={"prompt_tokens": 9})], final_metrics=final
    )

    # Act
    root_without = _records(without)[0]
    root_with = _records(with_steps)[0]

    # Assert
    assert (root_without["input_tokens"], root_without["output_tokens"]) == (900, 40)
    assert root_without["cost_usd"] == Decimal("1.5")
    assert "input_tokens" not in root_with


def test_parse_trial_result_reads_the_task_times_and_reward() -> None:
    # Arrange
    ok = {
        "task_name": "task-a",
        "started_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:01:00",
        "verifier_result": {"rewards": {"reward": 0.75}},
        "exception_info": None,
    }

    # Act
    parsed = parse_trial_result(ok)

    # Assert
    assert parsed == TrialResult(
        "task-a", 1_767_225_600_000_000_000, 1_767_225_660_000_000_000, 0.75
    )
    assert parse_trial_result("not an object") == TrialResult(None, None, None, None)


@pytest.mark.parametrize(
    ("fields", "counts"),
    [
        ({"exception_info": {"exception_type": "AgentTimeoutError"}}, True),
        ({"exception_info": {"exception_type": "SomeNewError"}}, True),
        ({"exception_info": {"exception_type": ["ApiError"]}}, True),
        ({"exception_info": {"exception_type": "ApiRateLimitError"}}, False),
        ({"exception_info": {"exception_type": "CancelledError"}}, False),
        ({"exception_info": {"exception_type": "ApiError"}, "reward_valid": True}, True),
        ({"exception_info": {"exception_type": "AgentTimeoutError"}, "reward_valid": False}, False),
        (
            {
                "exception_info": {
                    "exception_type": "ApiError",
                    "policy_override": {"has_valid_reward": True},
                }
            },
            True,
        ),
        (
            {
                "exception_info": {
                    "exception_type": "AgentTimeoutError",
                    "policy_override": {"has_valid_reward": False},
                }
            },
            False,
        ),
        (
            {
                "exception_info": None,
                "step_results": [
                    {},
                    {"exception_info": {"exception_type": "VerifierTimeoutError"}},
                ],
            },
            False,
        ),
    ],
)
def test_a_trial_with_an_exception_keeps_its_reward_when_harbor_counts_it(
    fields: dict[str, object], counts: bool
) -> None:
    # Arrange
    document = {"task_name": "task-a", "verifier_result": {"rewards": {"reward": 0.75}}, **fields}

    # Act
    parsed = parse_trial_result(document)

    # Assert
    assert parsed.reward == (0.75 if counts else None)


_IDENTIFIER_CHARACTERS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._:-")


@pytest.mark.parametrize("session_id", ["x" * 200, "--leading-dashes", "!!!"])
def test_unusable_session_ids_become_valid_stable_identifiers(session_id: str) -> None:
    # Arrange
    document = _trajectory([_agent_step(1, [])], session_id=session_id)

    # Act
    first = map_trajectory(document, location="f", fallback_trace_id="t").records[0]
    again = map_trajectory(document, location="f", fallback_trace_id="t").records[0]

    # Assert
    trace_id = str(first.data["trace_id"])
    assert trace_id == again.data["trace_id"]
    assert 0 < len(trace_id) <= 128 and trace_id[0].isalnum()
    assert set(trace_id) <= _IDENTIFIER_CHARACTERS


def test_invalid_numbers_and_times_are_ignored_not_guessed() -> None:
    # Arrange
    step = _agent_step(
        1,
        [],
        timestamp="not a time",
        metrics={"prompt_tokens": -5, "completion_tokens": True, "cost_usd": "1.0"},
    )

    # Act
    imported = map_trajectory(_trajectory([step]), location="f", fallback_trace_id="t")

    # Assert
    llm = dict(imported.records[1].data)
    assert not {"input_tokens", "output_tokens", "cost_usd"} & set(llm)
    assert [warning.code for warning in imported.warnings] == ["atif_synthetic_time"]


@pytest.mark.parametrize(
    ("reward", "expected"),
    [(0.2666666666666667, Decimal("0.266666666667")), (1.0, Decimal("1.0")), (3.0, None)],
)
def test_reward_in_range_becomes_the_root_score(reward: float, expected: Decimal | None) -> None:
    # Arrange
    trial = TrialResult(task="demo/task", started_ns=None, finished_ns=None, reward=reward)

    # Act
    root = _records(_trajectory([_agent_step(1, [])]), trial=trial)[0]

    # Assert
    assert root.get("score") == expected


def _kit_trajectory() -> dict[str, object]:
    """One tool call per agent step, then a final reply, as the PLE competition kit writes."""
    steps: list[dict[str, object]] = [
        {"step_id": 1, "source": "user", "message": _CONTENT_SENTINEL}
    ]
    for number, name in enumerate(["bash", "read_file", "bash"], start=2):
        steps.append({**_agent_step(number, [name]), "message": ""})
    steps.append({"step_id": 5, "source": "agent", "message": _CONTENT_SENTINEL})
    return _trajectory(steps, notes="serve stop condition: done")


def test_tool_call_mode_maps_kit_steps_to_tool_steps_and_a_final_reply() -> None:
    # Act
    imported = map_trajectory(
        _kit_trajectory(), location="f", fallback_trace_id="t", step_mode="tool-call"
    )

    # Assert
    shape = [
        (r.data["operation_type"], r.data["component"], r.data.get("parent_step_id"))
        for r in imported.records
    ]
    assert shape == [
        ("agent", "demo-harness", None),
        ("tool", "bash", "agent"),
        ("tool", "read_file", "agent"),
        ("tool", "bash", "agent"),
        ("llm", "chat", "agent"),
    ]
    assert "atif_tool_call_steps" not in {warning.code for warning in imported.warnings}


def test_kit_trajectories_in_inference_mode_get_a_hint() -> None:
    # Act
    imported = map_trajectory(_kit_trajectory(), location="f", fallback_trace_id="t")

    # Assert: four inferences (three tool steps and the reply), and a hint to switch modes
    assert [r.data["operation_type"] for r in imported.records].count("llm") == 4
    assert "atif_tool_call_steps" in {warning.code for warning in imported.warnings}
    hint = next(w for w in imported.warnings if w.code == "atif_tool_call_steps")
    assert _CONTENT_SENTINEL not in str(hint)


def test_unknown_step_mode_is_rejected() -> None:
    with pytest.raises(ValueError, match="step_mode"):
        map_trajectory(_kit_trajectory(), location="f", fallback_trace_id="t", step_mode="steps")


def test_continuation_segments_join_the_root_trace() -> None:
    # Arrange
    sub = _trajectory([_agent_step(1, [])], trajectory_id="helper")
    first = _trajectory(
        [
            _agent_step(
                1, ["exec"], timestamp="2026-01-01T00:00:01Z", metrics={"prompt_tokens": 100}
            )
        ],
        subagent_trajectories=[sub],
        continued_trajectory_ref="trajectory.cont-1.json",
    )
    copied = _agent_step(
        1,
        ["exec"],
        timestamp="2026-01-01T00:00:01Z",
        metrics={"prompt_tokens": 100},
        is_copied_context=True,
    )
    second = _trajectory(
        [
            copied,
            _agent_step(2, [], timestamp="2026-01-01T00:00:04Z", metrics={"prompt_tokens": 300}),
        ],
        session_id="task-a__run1__agent-cont-1",
        subagent_trajectories=[sub],
    )

    # Act
    imported = map_trajectory(
        first, location="file[t]", fallback_trace_id="t", continuations=[(second, "file[c]")]
    )

    # Assert
    records = {record.data["step_id"]: record for record in imported.records}
    assert list(records) == [
        "agent",
        "step-1",
        "step-1.call-1",
        "cont-1.step-2",
        "sub.helper.agent",
        "sub.helper.step-1",
        "cont-1.sub.helper.agent",
        "cont-1.sub.helper.step-1",
    ]
    assert {record.data["trace_id"] for record in imported.records} == {"task-a__run1__agent"}
    assert records["cont-1.step-2"].data["parent_step_id"] == "agent"
    assert records["cont-1.step-2"].location == "file[c].steps[2]"
    assert records["step-1"].data["duration_ms"] == Decimal("3000.000")
    tokens = [record.data.get("input_tokens") for record in imported.records]
    assert sum(value for value in tokens if isinstance(value, int)) == 400
    assert not imported.warnings


def test_a_chain_without_step_metrics_keeps_no_totals() -> None:
    # Arrange
    first = _trajectory([_agent_step(1, [])], final_metrics={"total_prompt_tokens": 900})
    totals = _trajectory([_agent_step(2, [])], final_metrics={"total_prompt_tokens": 1900})
    bare = _trajectory([_agent_step(2, [])])

    # Act
    with_totals = map_trajectory(
        first, location="file[t]", fallback_trace_id="t", continuations=[(totals, "file[c]")]
    )
    without_totals = map_trajectory(
        _trajectory([_agent_step(1, [])]),
        location="file[t]",
        fallback_trace_id="t",
        continuations=[(bare, "file[c]")],
    )

    # Assert
    assert "input_tokens" not in with_totals.records[0].data
    assert "atif_continuation_totals" in {warning.code for warning in with_totals.warnings}
    assert "atif_continuation_totals" not in {warning.code for warning in without_totals.warnings}


@pytest.mark.parametrize(
    ("segment", "code"),
    [
        ([], "invalid_atif_trajectory"),
        ({"schema_version": "ATIF-v2.0", "agent": {}, "steps": []}, "unsupported_atif_version"),
    ],
)
def test_an_unusable_continuation_is_rejected(segment: object, code: str) -> None:
    with pytest.raises(FormatError, match=code):
        map_trajectory(
            _trajectory([_agent_step(1, [])]),
            location="file[t]",
            fallback_trace_id="t",
            continuations=[(segment, "file[c]")],
        )


def _system_step(step_id: int, *refs: dict[str, object], **fields: object) -> dict[str, object]:
    step: dict[str, object] = {
        "step_id": step_id,
        "source": "system",
        "message": _CONTENT_SENTINEL,
        "observation": {"results": [{"subagent_trajectory_ref": list(refs)}]},
    }
    step.update(fields)
    return step


def test_a_subagent_referenced_from_a_system_step_nests_under_the_root() -> None:
    # Arrange
    summary = _trajectory([_agent_step(1, [])], trajectory_id="summary")
    document = _trajectory(
        [
            _system_step(1, {"trajectory_path": "earlier.json"}, is_copied_context=True),
            _agent_step(2, ["exec"]),
            _system_step(
                3,
                {"trajectory_id": "summary"},
                {"trajectory_path": "trajectory.summarization-1-answers.json"},
            ),
            _agent_step(4, []),
        ],
        subagent_trajectories=[summary],
    )

    # Act
    imported = map_trajectory(document, location="file[t]", fallback_trace_id="t")

    # Assert
    shape = [(r.data["step_id"], r.data.get("parent_step_id")) for r in imported.records]
    assert shape == [
        ("agent", None),
        ("step-2", "agent"),
        ("step-2.call-1", "step-2"),
        ("sub.summary.agent", "agent"),
        ("sub.summary.step-1", "sub.summary.agent"),
        ("step-4", "agent"),
    ]
    codes = [warning.code for warning in imported.warnings]
    assert codes.count("atif_external_subagent") == 1


def test_system_steps_leave_agent_step_times_and_keys_unchanged() -> None:
    # Arrange
    unnumbered = _agent_step(3, [], timestamp="2026-01-01T00:00:05Z")
    unnumbered["step_id"] = "three"
    document = _trajectory(
        [
            _agent_step(1, [], timestamp="2026-01-01T00:00:01Z"),
            _system_step(2, timestamp="2026-01-01T00:00:02Z"),
            unnumbered,
        ]
    )

    # Act
    imported = map_trajectory(document, location="file[t]", fallback_trace_id="t")

    # Assert
    durations = {record.data["step_id"]: record.data["duration_ms"] for record in imported.records}
    assert list(durations) == ["agent", "step-1", "step-i2"]
    assert durations["step-1"] == Decimal("4000.000")
    assert not imported.warnings
