"""Unit tests: which trials and tasks of two jobs are compared, and what is reported as left out."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal

import pytest

from journeygraph.analytics._payload import as_items, as_mapping
from journeygraph.analytics.jobs import compare_trials

_SECOND = 1_000_000_000


@dataclass(frozen=True)
class _Trial:
    task: str
    rewards: dict[str, float] = field(default_factory=lambda: {"reward": 1.0})
    cost_usd: Decimal | None = Decimal("0.5")
    tokens: int | None = 1000
    agent_ns: int | None = 60 * _SECOND
    discarded: str | None = None
    source: str | None = "bench"
    task_checksum: str | None = "v1"
    trial_id: str | None = None


def _compare(
    baseline: Sequence[_Trial], candidate: Sequence[_Trial], reward_key: str | None = "reward"
) -> dict[str, object]:
    return compare_trials(baseline, candidate, reward_key=reward_key)


def _metrics(payload: dict[str, object]) -> dict[object, dict[str, object]]:
    return {metric["name"]: dict(metric) for metric in as_items(payload["metrics"])}


def test_the_four_metrics_are_averages_over_tasks_not_trials() -> None:
    # Arrange: three passing runs of one task must not outweigh one failing run of another.
    baseline = [*[_Trial("a")] * 3, _Trial("b", {"reward": 0.0}, Decimal("1.5"), 3000)]
    candidate = [_Trial("a", agent_ns=90 * _SECOND), _Trial("b", agent_ns=30 * _SECOND)]

    # Act
    metrics = _metrics(_compare(baseline, candidate))

    # Assert
    assert {name: (m["baseline"], m["candidate"]) for name, m in metrics.items()} == {
        "reward": (0.5, 1.0),
        "cost_usd": (1.0, 0.5),
        "agent_seconds": (60.0, 60.0),
        "tokens": (2000.0, 1000.0),
    }
    assert {name: m["minimum_tasks"] for name, m in metrics.items()} == {
        "reward": 10,
        "cost_usd": 5,
        "agent_seconds": 5,
        "tokens": 5,
    }


def test_a_discarded_trial_is_left_out_of_every_metric_and_counted_by_reason() -> None:
    # Arrange: the discarded trial would change each average.
    broken = _Trial("a", {"reward": 0.0}, Decimal(9), 9, 9 * _SECOND, discarded="ApiError")
    trials = [_Trial("a"), _Trial("a")]

    # Act
    payload = _compare(trials, [_Trial("a"), broken, broken, _Trial("a", discarded="no reward")])

    # Assert
    assert payload["baseline"] == {
        "trials": 2,
        "not_counted": {},
        "compared_trials": 2,
        "tasks_with_one_trial": 0,
    }
    assert payload["candidate"] == {
        "trials": 4,
        "not_counted": {"ApiError": 2, "no reward": 1},
        "compared_trials": 1,
        "tasks_with_one_trial": 1,
    }
    for metric in _metrics(payload).values():
        assert metric["baseline"] == metric["candidate"]


def test_tasks_are_matched_by_dataset_and_name_and_the_others_are_listed() -> None:
    # Arrange: "a" is in both jobs but from another dataset, and "c" has no counted baseline trial.
    baseline = [_Trial("a"), _Trial("b"), _Trial("c", discarded="ApiError")]
    candidate = [_Trial("a", source="other"), _Trial("b"), _Trial("c"), _Trial("c")]

    # Act
    tasks = as_mapping(_compare(baseline, candidate)["tasks"])

    # Assert
    def side(trials: int, counted: int) -> dict[str, int]:
        return {"trials": trials, "counted": counted}

    assert tasks["common"] == 1
    assert tasks["dataset_names"] is None
    assert tasks["left_out"] == [
        {"source": "bench", "task": "a", "baseline": side(1, 1), "candidate": side(0, 0)},
        {"source": "bench", "task": "c", "baseline": side(1, 0), "candidate": side(2, 2)},
        {"source": "other", "task": "a", "baseline": side(0, 0), "candidate": side(1, 1)},
    ]


@pytest.mark.parametrize("name", ["registry/bench", None])
def test_one_dataset_with_two_names_is_matched_by_task_name(name: str | None) -> None:
    # Arrange: Harbor named the dataset after its folder in one job, and otherwise in the other.
    baseline = [_Trial("a", source="folder"), _Trial("b", source="folder")]
    candidate = [_Trial("a", source=name), _Trial("c", source=name)]

    # Act
    tasks = as_mapping(_compare(baseline, candidate)["tasks"])
    swapped = as_mapping(_compare(candidate, baseline)["tasks"])

    # Assert
    assert tasks["common"] == swapped["common"] == 1
    assert [(task["source"], task["task"]) for task in as_items(tasks["left_out"])] == [
        (None, "b"),
        (None, "c"),
    ]
    assert tasks["dataset_names"] == {"baseline": "folder", "candidate": name}
    assert swapped["dataset_names"] == {"baseline": name, "candidate": "folder"}


def test_a_task_name_in_several_datasets_is_not_matched_by_name() -> None:
    # Arrange: the candidate has two tasks "a", and nothing says which one the baseline ran.
    baseline = [_Trial("a", source="folder")]
    candidate = [_Trial("a", source="one"), _Trial("a", source="two")]

    # Act
    tasks = as_mapping(_compare(baseline, candidate)["tasks"])

    # Assert
    assert (tasks["common"], tasks["dataset_names"]) == (0, None)


def test_a_task_whose_content_differs_is_named() -> None:
    # Arrange: an unknown checksum says nothing about the content.
    baseline = [_Trial("a"), _Trial("b"), _Trial("c")]
    candidate = [_Trial("a"), _Trial("b", task_checksum="v2"), _Trial("c", task_checksum=None)]

    # Act
    tasks = as_mapping(_compare(baseline, candidate)["tasks"])

    # Assert
    assert tasks["changed"] == [{"source": "bench", "task": "b"}]


@pytest.mark.parametrize(
    ("values", "binary"), [((1.0, 0.0), True), ((1.0, 0.5), False), ((1.0, 2.0), False)]
)
def test_a_reward_of_zeros_and_ones_is_a_success_rate(
    values: tuple[float, float], binary: bool
) -> None:
    # Arrange
    trials = [_Trial("a", {"score": values[0]}), _Trial("b", {"score": values[1]})]

    # Act
    payload = _compare(trials, trials, "score")

    # Assert
    assert payload["reward"] == {"key": "score", "binary": binary}


def test_without_a_reward_only_the_other_metrics_are_compared() -> None:
    # Arrange: both jobs ran with the verifier disabled.
    trials = [_Trial("a", {})]

    # Act
    payload = _compare(trials, trials, None)

    # Assert
    assert payload["reward"] == {"key": None, "binary": False}
    assert list(_metrics(payload)) == ["cost_usd", "agent_seconds", "tokens"]


def test_a_value_missing_in_a_counted_trial_leaves_the_metric_without_a_verdict() -> None:
    # Arrange
    names = [f"task-{index}" for index in range(12)]
    baseline = [_Trial(name) for name in names]
    candidate = [_Trial(name, cost_usd=None if name == "task-3" else Decimal(1)) for name in names]

    # Act
    metrics = _metrics(_compare(baseline, candidate))

    # Assert
    cost = metrics["cost_usd"]
    assert (cost["candidate_missing"], cost["reason"], cost["verdict"]) == (
        1,
        "missing_values",
        None,
    )
    assert metrics["tokens"]["verdict"] == "can't tell"


def test_trials_that_are_in_both_jobs_are_counted() -> None:
    # Arrange: trials without an id are not known to be the same.
    baseline = [_Trial("a", trial_id="1"), _Trial("b", trial_id="2"), _Trial("c")]
    candidate = [_Trial("a", trial_id="1"), _Trial("b", trial_id="3"), _Trial("c")]

    # Act / Assert
    assert _compare(baseline, candidate)["shared_trials"] == 1


def test_the_order_of_trials_does_not_matter_and_small_p_values_keep_their_digits() -> None:
    # Arrange: a doubled cost with little spread, so the p-value is far below 1e-12.
    names = [f"task-{index}" for index in range(12)]
    baseline = [_Trial(name, cost_usd=Decimal(1)) for name in names]
    candidate = [
        _Trial(name, cost_usd=Decimal(2) + Decimal(index) / 1000)
        for index, name in enumerate(names)
    ]

    # Act
    payload = _compare(baseline, candidate)

    # Assert
    assert _compare(baseline[::-1], candidate[::-1]) == payload
    p_value = _metrics(payload)["cost_usd"]["p_value"]
    assert isinstance(p_value, float)
    assert 0 < p_value < 1e-12
