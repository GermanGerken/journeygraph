"""The comparison of two evaluation jobs that ran the same tasks.

A job is a set of trials, each one attempt of an agent at a task. Only trials that count are
compared, over the tasks with such a trial in both jobs; everything left out is reported.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict
from decimal import Decimal
from typing import Protocol

from journeygraph.analytics.verdict import (
    DIFFERENCE,
    MINIMUM_TASKS,
    RATIO,
    Metric,
    TaskRuns,
    compare_metrics,
)

COMPARE_SCHEMA_VERSION = "1.1"
_PRECISION = 12
_NS_PER_SECOND = 1_000_000_000


class TrialLike(Protocol):
    """The stable attributes of a trial that the comparison relies on."""

    @property
    def trial_id(self) -> str | None: ...

    @property
    def source(self) -> str | None: ...

    @property
    def task(self) -> str: ...

    @property
    def task_checksum(self) -> str | None: ...

    @property
    def rewards(self) -> Mapping[str, float]: ...

    @property
    def cost_usd(self) -> Decimal | None: ...

    @property
    def tokens(self) -> int | None: ...

    @property
    def agent_ns(self) -> int | None: ...

    @property
    def discarded(self) -> str | None: ...


_Key = tuple[str, str]
_Tasks = Mapping[_Key, Sequence[TrialLike]]


def _dataset_names(
    baseline: Sequence[TrialLike], candidate: Sequence[TrialLike]
) -> dict[str, str | None] | None:
    """Both dataset names, when each job ran one dataset and the names differ.

    Harbor names a dataset after its folder or its registry entry, and gives a task that was run on
    its own no dataset, so the same tasks can come under different names.
    """

    before, after = ({trial.source for trial in trials} for trials in (baseline, candidate))
    if before == after or len(before) != 1 or len(after) != 1:
        return None
    return {"baseline": before.pop(), "candidate": after.pop()}


def _by_task(trials: Sequence[TrialLike], *, by_name: bool) -> dict[_Key, list[TrialLike]]:
    grouped: dict[_Key, list[TrialLike]] = {}
    for trial in trials:
        source = "" if by_name else trial.source or ""
        grouped.setdefault((source, trial.task), []).append(trial)
    return grouped


def _counted(tasks: _Tasks) -> dict[_Key, list[TrialLike]]:
    counted = {
        key: [trial for trial in trials if trial.discarded is None] for key, trials in tasks.items()
    }
    return {key: trials for key, trials in counted.items() if trials}


def _side(
    trials: Sequence[TrialLike], counted: _Tasks, common: Sequence[_Key]
) -> dict[str, object]:
    reasons = Counter(trial.discarded for trial in trials if trial.discarded is not None)
    return {
        "trials": len(trials),
        "not_counted": dict(sorted(reasons.items())),
        "compared_trials": sum(len(counted[key]) for key in common),
        "tasks_with_one_trial": sum(len(counted[key]) == 1 for key in common),
    }


def _task(key: _Key) -> dict[str, object]:
    source, task = key
    return {"source": source or None, "task": task}


def _checksums(trials: Sequence[TrialLike]) -> set[str]:
    return {trial.task_checksum for trial in trials if trial.task_checksum is not None}


def _rounded(value: object) -> object:
    """Significant digits, not decimals: a p-value can be very small."""

    return float(f"{value:.{_PRECISION}g}") if isinstance(value, float) else value


def _seconds(trial: TrialLike) -> float | None:
    return None if trial.agent_ns is None else trial.agent_ns / _NS_PER_SECOND


def compare_trials(
    baseline: Sequence[TrialLike], candidate: Sequence[TrialLike], *, reward_key: str | None
) -> dict[str, object]:
    """Return the deterministic comparison payload for the trials of two jobs.

    ``reward_key`` names the reward that is the result; without one, there is no reward metric.
    """

    dataset_names = _dataset_names(baseline, candidate)
    by_name = dataset_names is not None
    all_tasks = (_by_task(baseline, by_name=by_name), _by_task(candidate, by_name=by_name))
    counted = (_counted(all_tasks[0]), _counted(all_tasks[1]))
    common = sorted(counted[0].keys() & counted[1].keys())
    left_out = sorted((all_tasks[0].keys() | all_tasks[1].keys()) - set(common))

    def metric(name: str, scale: str, value: Callable[[TrialLike], float | None]) -> Metric:
        return Metric(
            name,
            scale,
            [
                TaskRuns(
                    [value(trial) for trial in counted[0][key]],
                    [value(trial) for trial in counted[1][key]],
                )
                for key in common
            ],
        )

    metrics = [
        metric("cost_usd", RATIO, lambda t: None if t.cost_usd is None else float(t.cost_usd)),
        metric("agent_seconds", RATIO, _seconds),
        metric("tokens", RATIO, lambda t: None if t.tokens is None else float(t.tokens)),
    ]
    rewards: set[float] = set()
    if reward_key is not None:
        metrics.insert(0, metric("reward", DIFFERENCE, lambda t: t.rewards.get(reward_key)))
        rewards = {
            trial.rewards[reward_key]
            for side in counted
            for key in common
            for trial in side[key]
            if reward_key in trial.rewards
        }
    identities = [{trial.trial_id for trial in side} - {None} for side in (baseline, candidate)]
    return {
        "compare_schema_version": COMPARE_SCHEMA_VERSION,
        "reward": {
            "key": reward_key,
            # Pass or fail: the mean reward is then a success rate.
            "binary": bool(rewards) and rewards <= {0.0, 1.0},
        },
        "baseline": _side(baseline, counted[0], common),
        "candidate": _side(candidate, counted[1], common),
        "tasks": {
            "common": len(common),
            # Not null when the tasks were matched by name alone.
            "dataset_names": dataset_names,
            "left_out": [
                _task(key)
                | {
                    name: {"trials": len(tasks.get(key, ())), "counted": len(kept.get(key, ()))}
                    for name, tasks, kept in zip(
                        ("baseline", "candidate"), all_tasks, counted, strict=True
                    )
                }
                for key in left_out
            ],
            "changed": [
                _task(key)
                for key in common
                if len(_checksums(counted[0][key]) | _checksums(counted[1][key])) > 1
            ],
        },
        "shared_trials": len(identities[0] & identities[1]),
        "metrics": [
            {name: _rounded(value) for name, value in asdict(change).items()}
            | {"minimum_tasks": MINIMUM_TASKS[change.scale]}
            for change in compare_metrics(metrics)
        ],
    }
