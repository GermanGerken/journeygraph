"""Verdicts on how an agent changed between two versions that ran the same tasks.

The unit is the task: its runs are averaged first, so a task with many runs has no extra weight.
Scores are compared by their difference. Cost, time, and tokens are compared by their ratio,
because a change of a few cents means little for one task and a lot for another. Several metrics
are tested at once, so ``changed`` must also hold after the Holm correction; without it, a
comparison of an agent with itself would report some change in up to one case in eight.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass, replace

from journeygraph.analytics.compare import student_t_p_value, student_t_quantile

DIFFERENCE = "difference"
RATIO = "ratio"

CHANGED = "changed"
POSSIBLE_CHANGE = "possible change"
CANNOT_TELL = "can't tell"

# Why a metric has no verdict.
FEW_TASKS = "few_tasks"
MISSING_VALUES = "missing_values"
ZERO_VALUES = "zero_values"

# How the bias of the log ratio was handled.
CORRECTED = "corrected"
ASSUMED = "assumed"
UNCORRECTED = "uncorrected"

# With fewer common tasks the 95% interval holds the true change clearly less often than 95%. A
# success rate needs more tasks than a ratio, because most of its per-task differences are zero.
MINIMUM_TASKS = {DIFFERENCE: 10, RATIO: 5}

_ALPHA = 0.05
_POWER = 0.80
_NO_SPREAD = 1e-12


@dataclass(frozen=True, slots=True)
class TaskRuns:
    """One task's values on each side, one per run. ``None`` is a run without the value."""

    baseline: Sequence[float | None]
    candidate: Sequence[float | None]


@dataclass(frozen=True, slots=True)
class Metric:
    """A named measurement of the tasks that both sides ran, on one of the two scales."""

    name: str
    scale: str
    tasks: Sequence[TaskRuns]


@dataclass(frozen=True, slots=True)
class MetricChange:
    """One metric's change and verdict.

    ``baseline`` and ``candidate`` are means over tasks. ``change``, ``low``, ``high``, and
    ``detectable`` are differences or ratios, by ``scale``; the interval is the 95% one, without
    the correction for several metrics. ``detectable`` is the size of a change that a comparison
    with this many tasks and this spread finds in 80% of cases. A ratio is the typical one, the
    geometric mean over tasks, so it can differ from ``candidate / baseline``.
    """

    name: str
    scale: str
    tasks: int
    baseline: float | None
    candidate: float | None
    baseline_missing: int = 0
    candidate_missing: int = 0
    change: float | None = None
    low: float | None = None
    high: float | None = None
    detectable: float | None = None
    p_value: float | None = None
    adjusted_p_value: float | None = None
    bias: str | None = None
    verdict: str | None = None
    reason: str | None = None


def holm(p_values: Sequence[float]) -> list[float]:
    """Return p-values adjusted for testing all of them at once (Holm's step-down method)."""

    adjusted = [0.0] * len(p_values)
    largest = 0.0
    for rank, index in enumerate(sorted(range(len(p_values)), key=lambda item: p_values[item])):
        largest = max(largest, min(1.0, (len(p_values) - rank) * p_values[index]))
        adjusted[index] = largest
    return adjusted


def _known(values: Sequence[float | None]) -> list[float]:
    return [value for value in values if value is not None]


def _squared_cv(values: Sequence[float]) -> float | None:
    """The squared coefficient of variation of a task's runs; ``None`` for a single run."""

    if len(values) < 2:
        return None
    return statistics.variance(values) / statistics.fmean(values) ** 2


def _log_ratios(tasks: Sequence[tuple[list[float], list[float]]]) -> tuple[list[float], str]:
    """Per-task ``log(candidate mean / baseline mean)``, corrected for its bias.

    The logarithm of a mean of ``n`` runs is too low by about ``cv**2 / (2 * n)`` on average
    (Lajeunesse 2015, doi:10.1890/14-2402.1). The two sides cancel only when they vary equally and
    have equally many runs. With one baseline run and three candidate runs per task, an unchanged
    agent looks more expensive. A task with a single run has no ``cv`` of its own: it gets the
    side's average over tasks, or the other side's when no task of the side was repeated.
    """

    own = [(_squared_cv(baseline), _squared_cv(candidate)) for baseline, candidate in tasks]
    known = [[pair[side] for pair in own if pair[side] is not None] for side in (0, 1)]
    averages = [statistics.fmean(_known(values)) if values else None for values in known]
    if averages[0] is None and averages[1] is None:
        bias = UNCORRECTED
    else:
        bias = CORRECTED if None not in averages else ASSUMED
    fallback = [
        average if average is not None else averages[1 - side] or 0.0
        for side, average in enumerate(averages)
    ]
    logs = []
    for (baseline, candidate), squares in zip(tasks, own, strict=True):
        base_square, cand_square = (
            square if square is not None else fallback[side] for side, square in enumerate(squares)
        )
        logs.append(
            math.log(statistics.fmean(candidate) / statistics.fmean(baseline))
            + cand_square / (2 * len(candidate))
            - base_square / (2 * len(baseline))
        )
    return logs, bias


def _measure(metric: Metric) -> MetricChange:
    """Everything about one metric except the verdict, which depends on the other metrics."""

    if metric.scale not in MINIMUM_TASKS:
        raise ValueError(f"unknown scale: {metric.scale}")
    if any(not task.baseline or not task.candidate for task in metric.tasks):
        raise ValueError("every task needs a run on both sides")
    runs = [(_known(task.baseline), _known(task.candidate)) for task in metric.tasks]
    shared = [(baseline, candidate) for baseline, candidate in runs if baseline and candidate]
    result = MetricChange(
        name=metric.name,
        scale=metric.scale,
        tasks=len(metric.tasks),
        baseline=statistics.fmean(statistics.fmean(item[0]) for item in shared) if shared else None,
        candidate=statistics.fmean(statistics.fmean(item[1]) for item in shared)
        if shared
        else None,
        baseline_missing=sum(value is None for task in metric.tasks for value in task.baseline),
        candidate_missing=sum(value is None for task in metric.tasks for value in task.candidate),
    )
    if result.baseline_missing or result.candidate_missing:
        # Values are not missing at random: runs that break or time out lose theirs more often.
        return replace(result, reason=MISSING_VALUES)
    if not runs:
        return replace(result, reason=FEW_TASKS)
    bias = None
    if metric.scale == RATIO:
        if any(statistics.fmean(side) <= 0 for item in runs for side in item):
            return replace(result, reason=ZERO_VALUES)
        values, bias = _log_ratios(runs)
    else:
        values = [statistics.fmean(item[1]) - statistics.fmean(item[0]) for item in runs]
    mean = statistics.fmean(values)
    result = replace(result, change=_shown(mean, metric.scale), bias=bias)
    if len(values) < MINIMUM_TASKS[metric.scale]:
        return replace(result, reason=FEW_TASKS)
    spread = statistics.stdev(values)
    if spread <= _NO_SPREAD:
        # Every task moved by the same amount, or none did: there is no interval to give.
        return replace(result, p_value=1.0 if abs(mean) <= _NO_SPREAD else 0.0)
    df = len(values) - 1
    error = spread / math.sqrt(len(values))
    margin = student_t_quantile(1 - _ALPHA / 2, df) * error
    low, high = mean - margin, mean + margin
    if metric.scale == DIFFERENCE and all(
        0 <= value <= 1 for item in runs for side in item for value in side
    ):
        low, high = max(low, -1.0), min(high, 1.0)
    return replace(
        result,
        low=_shown(low, metric.scale),
        high=_shown(high, metric.scale),
        detectable=_shown(margin + student_t_quantile(_POWER, df) * error, metric.scale),
        p_value=student_t_p_value(mean / error, df),
    )


def _shown(value: float, scale: str) -> float:
    return math.exp(value) if scale == RATIO else value


def compare_metrics(metrics: Sequence[Metric]) -> tuple[MetricChange, ...]:
    """Compare every metric over the tasks both sides ran, and give each a verdict.

    A metric has no verdict, but a ``reason``, when it has too few tasks, a run without a value,
    or, for a ratio, a task whose mean is not positive. Such a metric is not tested, so it does
    not make the correction for the others stricter.
    """

    results = [_measure(metric) for metric in metrics]
    tested = [index for index, result in enumerate(results) if result.p_value is not None]
    p_values = [value for result in results if (value := result.p_value) is not None]
    for index, p_value, adjusted in zip(tested, p_values, holm(p_values), strict=True):
        verdict = CANNOT_TELL
        if adjusted < _ALPHA:
            verdict = CHANGED
        elif p_value < _ALPHA:
            verdict = POSSIBLE_CHANGE
        results[index] = replace(results[index], adjusted_p_value=adjusted, verdict=verdict)
    return tuple(results)
