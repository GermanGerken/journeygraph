"""Unit tests: the fields read from one Harbor trial ``result.json``."""

from __future__ import annotations

from decimal import Decimal

import pytest

from journeygraph.ingestion.harbor import NO_REWARD, parse_trial

_SECOND = 1_000_000_000


def _document(**fields: object) -> dict[str, object]:
    return {
        "id": "7f1c",
        "task_name": "org/task-a",
        "trial_name": "task-a__1",
        "source": "bench",
        "task_checksum": "abc",
        "agent_info": {
            "name": "agent-x",
            "version": "1.4",
            "model_info": {"name": "m-1", "provider": "lab"},
        },
        "agent_result": {
            "n_input_tokens": 1000,
            "n_cache_tokens": 900,
            "n_output_tokens": 50,
            "cost_usd": 0.25,
        },
        "agent_execution": {
            "started_at": "2026-12-01T10:00:00Z",
            "finished_at": "2026-12-01T10:02:30Z",
        },
        "verifier_result": {"rewards": {"reward": 1}},
        "exception_info": None,
        **fields,
    }


def _exception(name: object, **fields: object) -> dict[str, object]:
    return {"exception_type": name, "exception_message": "secret text", **fields}


def test_a_trial_gives_its_names_and_measurements() -> None:
    # Act
    trial = parse_trial(_document(), location="job/task-a__1")

    # Assert: input tokens include cached ones already, so 1000 + 50.
    assert (trial.source, trial.task, trial.task_checksum) == ("bench", "org/task-a", "abc")
    assert (trial.trial_id, trial.agent_version) == ("7f1c", "1.4")
    assert (trial.agent, trial.model) == ("agent-x", "lab/m-1")
    assert (trial.rewards, trial.discarded) == ({"reward": 1.0}, None)
    assert (trial.cost_usd, trial.tokens) == (Decimal("0.25"), 1050)
    assert trial.agent_ns == 150 * _SECOND


@pytest.mark.parametrize("document", [None, [], "text", {}, {"agent_result": 3, "step_results": 1}])
def test_an_unknown_shape_has_missing_values_instead_of_zeros(document: object) -> None:
    # Act
    trial = parse_trial(document, location="job/task-b__xyz")

    # Assert
    assert (trial.task, trial.agent, trial.model) == ("task-b", "unknown", "unknown")
    assert (trial.cost_usd, trial.tokens, trial.agent_ns) == (None, None, None)
    assert (trial.rewards, trial.discarded) == ({}, NO_REWARD)


@pytest.mark.parametrize(
    ("usage", "tokens"),
    [
        ({"n_input_tokens": 0, "n_output_tokens": 0}, None),
        ({"n_input_tokens": 0, "n_output_tokens": 70}, None),
        ({"n_input_tokens": 10, "n_output_tokens": None}, None),
        ({"n_input_tokens": 10, "n_output_tokens": 0}, 10),
        ({"n_input_tokens": True, "n_output_tokens": 1}, None),
    ],
)
def test_zero_input_tokens_mean_that_the_agent_reported_none(
    usage: dict[str, object], tokens: int | None
) -> None:
    # Act / Assert
    assert parse_trial(_document(agent_result=usage), location="t").tokens == tokens


@pytest.mark.parametrize(
    "phase",
    [
        None,
        {"started_at": "2026-12-01T10:00:00Z", "finished_at": None},
        {"started_at": "2026-12-01T10:00:00Z", "finished_at": "2026-12-01T09:59:59Z"},
        {"started_at": "yesterday", "finished_at": "2026-12-01T09:59:59Z"},
    ],
)
def test_a_time_without_a_usable_start_and_end_is_missing(phase: object) -> None:
    # Act / Assert
    assert parse_trial(_document(agent_execution=phase), location="t").agent_ns is None


def test_a_multi_step_trial_sums_its_steps_and_is_missing_when_a_step_is() -> None:
    # Arrange: Harbor records usage and times on the steps and leaves the trial's own empty.
    def step(cost: float | None, minute: int) -> dict[str, object]:
        return {
            "agent_result": {"n_input_tokens": 100, "n_output_tokens": 10, "cost_usd": cost},
            "agent_execution": {
                "started_at": f"2026-12-01T10:{minute:02d}:00",
                "finished_at": f"2026-12-01T10:{minute:02d}:20",
            },
        }

    not_run: dict[str, object] = {"agent_result": None, "agent_execution": None}
    empty = {"agent_result": None, "agent_execution": None}

    # Act
    complete = parse_trial(
        _document(**empty, step_results=[step(0.1, 0), step(0.2, 5), not_run]), location="t"
    )
    partial = parse_trial(
        _document(**empty, step_results=[step(0.1, 0), step(None, 5)]), location="t"
    )

    # Assert: decimal cost, and the pause between the steps is not agent time.
    assert (complete.cost_usd, complete.tokens) == (Decimal("0.3"), 220)
    assert complete.agent_ns == 40 * _SECOND
    assert (partial.cost_usd, partial.tokens) == (None, 220)


_GRADED = {"rewards": {"reward": 0.5}}
_NO_VERIFIER = {"verifier": {"disable": True}}


@pytest.mark.parametrize(
    ("fields", "discarded"),
    [
        ({"exception_info": _exception("AgentTimeoutError")}, None),
        (
            {"exception_info": _exception("AgentTimeoutError"), "verifier_result": None},
            "AgentTimeoutError without a reward",
        ),
        (
            {
                "exception_info": _exception("AgentTimeoutError"),
                "verifier_result": None,
                "reward_valid": False,
            },
            "AgentTimeoutError without a reward",
        ),
        (
            {
                "exception_info": _exception("EnvironmentStartTimeoutError"),
                "verifier_result": None,
                "reward_valid": False,
            },
            "EnvironmentStartTimeoutError",
        ),
        ({"exception_info": _exception("ApiRateLimitError")}, "ApiRateLimitError"),
        ({"step_results": [{"exception_info": _exception("ApiError")}]}, "ApiError"),
        ({"exception_info": _exception("ApiError"), "reward_valid": True}, None),
        ({"exception_info": _exception("NewError"), "reward_valid": False}, "NewError"),
        ({"reward_valid": False}, NO_REWARD),
        ({"verifier_result": {"rewards": {}}}, NO_REWARD),
        ({"verifier_result": {"rewards": {"reward": float("nan")}}}, NO_REWARD),
        ({"verifier_result": {"rewards": {"reward": 10**400}}}, NO_REWARD),
        ({"verifier_result": None, "config": _NO_VERIFIER}, None),
        ({"verifier_result": None, "config": _NO_VERIFIER, "reward_valid": False}, None),
        (
            {
                "verifier_result": None,
                "config": _NO_VERIFIER,
                "exception_info": _exception("AgentTimeoutError"),
            },
            "AgentTimeoutError",
        ),
        (
            {"exception_info": _exception("secret text here"), "verifier_result": None},
            "unrecognized exception without a reward",
        ),
    ],
)
def test_a_trial_counts_when_harbor_counts_it(
    fields: dict[str, object], discarded: str | None
) -> None:
    # Act
    trial = parse_trial(_document(**{"verifier_result": _GRADED, **fields}), location="t")

    # Assert
    assert trial.discarded == discarded


@pytest.mark.parametrize(
    ("fields", "model"),
    [
        ({"agent_info": {"name": "a", "model_info": {"name": "m-1"}}}, "m-1"),
        (
            {
                "agent_info": {"name": "a", "model_info": None},
                "config": {"agent": {"model_name": "lab/m-2"}},
            },
            "lab/m-2",
        ),
        ({"agent_info": {"name": "a"}}, "unknown"),
    ],
)
def test_the_model_name_falls_back_to_the_configuration(
    fields: dict[str, object], model: str
) -> None:
    # Act / Assert
    assert parse_trial(_document(**fields), location="t").model == model
