"""Unit tests: changes over common tasks and their verdicts, against values computed by hand."""

from __future__ import annotations

import math
from collections.abc import Sequence

import pytest

from journeygraph.analytics.compare import student_t_p_value, student_t_quantile
from journeygraph.analytics.verdict import (
    ASSUMED,
    CANNOT_TELL,
    CHANGED,
    CORRECTED,
    DIFFERENCE,
    FEW_TASKS,
    MISSING_VALUES,
    POSSIBLE_CHANGE,
    RATIO,
    UNCORRECTED,
    ZERO_VALUES,
    Metric,
    MetricChange,
    TaskRuns,
    compare_metrics,
    holm,
)

# Student t quantiles from a printed table.
_T975_DF4, _T975_DF9 = 2.776445, 2.262157
_T80_DF9 = 0.883404


_Tasks = Sequence[tuple[Sequence[float | None], Sequence[float | None]]]


def _only(scale: str, tasks: _Tasks) -> MetricChange:
    metric = Metric("m", scale, [TaskRuns(*task) for task in tasks])
    return compare_metrics([metric])[0]


def _differences(values: Sequence[float]) -> Metric:
    return Metric("score", DIFFERENCE, [TaskRuns([0.5], [0.5 + value]) for value in values])


@pytest.mark.parametrize(
    ("statistic", "df", "expected"),
    [
        # Closed forms: 1 - 2 * atan(t) / pi for one degree of freedom, 1 - t / sqrt(t^2 + 2) for 2.
        (1.0, 1, 0.5),
        (2.0, 2, 1 - 2 / math.sqrt(6)),
        (_T975_DF4, 4, 0.05),
        (-_T975_DF9, 9, 0.05),
        (0.0, 9, 1.0),
    ],
)
def test_the_two_sided_p_value_matches_closed_forms_and_the_table(
    statistic: float, df: int, expected: float
) -> None:
    # Act / Assert
    assert student_t_p_value(statistic, df) == pytest.approx(expected, abs=1e-6)


def test_holm_adjusts_in_order_of_size_and_keeps_the_input_order() -> None:
    # Act: sorted 0.005 * 4, 0.01 * 3, 0.03 * 2, 0.04 * 1, never below the one before.
    adjusted = holm([0.01, 0.04, 0.03, 0.005])

    # Assert
    assert adjusted == pytest.approx([0.03, 0.06, 0.06, 0.02])
    assert holm([0.9, 0.8]) == pytest.approx([1.0, 1.0])
    assert holm([]) == []


def test_a_score_change_is_the_mean_difference_over_tasks() -> None:
    # Arrange: differences 0.1 and 0.3, five times each; their standard error is 1/30.
    change = compare_metrics([_differences([0.1, 0.3] * 5)])[0]

    # Assert
    assert (change.tasks, change.scale, change.bias) == (10, DIFFERENCE, None)
    assert (change.baseline, change.candidate) == pytest.approx((0.5, 0.7))
    assert change.change == pytest.approx(0.2)
    assert change.low == pytest.approx(0.2 - _T975_DF9 / 30, abs=1e-6)
    assert change.high == pytest.approx(0.2 + _T975_DF9 / 30, abs=1e-6)
    assert change.detectable == pytest.approx((_T975_DF9 + _T80_DF9) / 30, abs=1e-6)
    assert (change.verdict, change.reason) == (CHANGED, None)


def test_a_task_with_more_runs_has_no_extra_weight() -> None:
    # Arrange: nine tasks at 0 on both sides; the tenth has nine candidate runs, all successful.
    tasks: _Tasks = [([0.0], [0.0])] * 9 + [([0.0], [1.0] * 9)]

    # Act
    change = _only(DIFFERENCE, tasks)

    # Assert
    assert (change.candidate, change.change) == pytest.approx((0.1, 0.1))
    assert change.verdict == CANNOT_TELL


def test_score_bounds_are_clipped_only_for_scores_between_zero_and_one() -> None:
    # Arrange: nine tasks go from 0 to 1 and one the other way: 0.8 +/- 0.45.
    def tasks(full: float) -> _Tasks:
        return [([0.0], [full])] * 9 + [([full], [0.0])]

    # Act
    unit, points = _only(DIFFERENCE, tasks(1.0)), _only(DIFFERENCE, tasks(100.0))

    # Assert
    assert unit.high == 1.0
    assert unit.low == pytest.approx(0.8 - _T975_DF9 * 0.2, abs=1e-6)
    assert points.high == pytest.approx(100 * (0.8 + _T975_DF9 * 0.2), abs=1e-3)


_SPREAD = (-0.2, -0.1, 0.0, 0.1, 0.2)
_SPREAD_ERROR = math.sqrt(0.1 / 4) / math.sqrt(5)


def _assert_ratio(change: MetricChange, log_ratio: float) -> None:
    margin = _T975_DF4 * _SPREAD_ERROR
    assert change.change == pytest.approx(math.exp(log_ratio))
    assert change.low == pytest.approx(math.exp(log_ratio - margin), rel=1e-6)
    assert change.high == pytest.approx(math.exp(log_ratio + margin), rel=1e-6)


def test_a_ratio_is_corrected_for_the_spread_of_repeated_runs() -> None:
    # Arrange: baseline runs 1 and 3 have mean 2 and squared CV 0.5, so the logarithm of their mean
    # is too low by about 0.5 / (2 * 2) = 0.125. The candidate runs of a task are equal.
    tasks = [([1.0, 3.0], [4 * math.exp(shift)] * 2) for shift in _SPREAD]

    # Act
    change = _only(RATIO, tasks)

    # Assert
    _assert_ratio(change, math.log(2) - 0.125)
    assert (change.bias, change.verdict) == (CORRECTED, CHANGED)


def test_a_side_without_repeated_runs_uses_the_spread_of_the_other_side() -> None:
    # Arrange: one baseline run per task, two candidate runs with squared CV 0.5.
    tasks = [([2.0], [math.exp(shift), 3 * math.exp(shift)]) for shift in _SPREAD]

    # Act
    change = _only(RATIO, tasks)

    # Assert: +0.5 / (2 * 2) for the candidate, -0.5 / (2 * 1) for the baseline.
    _assert_ratio(change, 0.125 - 0.25)
    assert change.bias == ASSUMED


def test_a_task_with_one_run_uses_the_average_spread_of_its_side() -> None:
    # Arrange: the last task lost one candidate run. Candidate squared CVs: 0.5, 0, 0.5, 0.
    pairs = ([1.0, 3.0], [2.0, 2.0], [1.0, 3.0], [2.0, 2.0], [2.0])
    tasks = [([2.0, 2.0], runs) for runs in pairs]

    # Act
    change = _only(RATIO, tasks)

    # Assert: per-task corrections 0.125, 0, 0.125, 0 and 0.25 / (2 * 1) for the last task.
    assert change.change == pytest.approx(math.exp(0.375 / 5))
    assert change.bias == CORRECTED


def test_single_runs_are_compared_without_a_correction_and_say_so() -> None:
    # Act
    change = _only(RATIO, [([2.0], [3 * math.exp(shift)]) for shift in _SPREAD])

    # Assert
    _assert_ratio(change, math.log(1.5))
    assert change.bias == UNCORRECTED


def test_an_unchanged_agent_with_more_candidate_runs_does_not_look_more_expensive() -> None:
    # Arrange: every task gives 1 or 3 equally often; the baseline has one run, the candidate two.
    tasks = [([low], [1.0, 3.0]) for low in (1.0, 3.0)] * 5
    uncorrected = (math.log(2 / 1) + math.log(2 / 3)) / 2

    # Act
    change = _only(RATIO, tasks)

    # Assert
    assert uncorrected == pytest.approx(0.144, abs=1e-3)
    assert change.change is not None
    assert math.log(change.change) == pytest.approx(uncorrected - 0.125)


def test_the_same_change_is_only_possible_when_more_metrics_are_tested() -> None:
    # Arrange: mean 0.1 and standard error 0.04 give t = 2.5 and p = 0.034 with ten tasks.
    offset = 0.04 * math.sqrt(9)
    borderline = _differences([0.1 - offset, 0.1 + offset] * 5)
    unclear = _differences([-0.1, 0.1] * 5)

    # Act
    alone = compare_metrics([borderline])[0]
    among = compare_metrics([unclear, borderline, unclear, unclear])

    # Assert: the interval does not depend on the other metrics.
    assert alone.p_value == pytest.approx(0.0339, abs=1e-4)
    assert alone.verdict == CHANGED
    assert [item.verdict for item in among] == [
        CANNOT_TELL,
        POSSIBLE_CHANGE,
        CANNOT_TELL,
        CANNOT_TELL,
    ]
    assert among[1].adjusted_p_value == pytest.approx(4 * 0.0339, abs=4e-4)
    assert (among[1].low, among[1].high) == (alone.low, alone.high)
    assert among[1].low is not None and among[1].low > 0


@pytest.mark.parametrize(("scale", "minimum"), [(DIFFERENCE, 10), (RATIO, 5)])
def test_below_the_minimum_number_of_tasks_there_is_a_change_but_no_verdict(
    scale: str, minimum: int
) -> None:
    # Arrange
    tasks = [([1.0], [2.0 + index / 10]) for index in range(minimum)]

    # Act
    enough, few = _only(scale, tasks), _only(scale, tasks[1:])

    # Assert
    assert (enough.verdict, enough.reason) == (CHANGED, None)
    assert (few.verdict, few.reason) == (None, FEW_TASKS)
    assert few.change is not None
    assert (few.low, few.high, few.detectable, few.p_value) == (None, None, None, None)


def test_a_missing_value_removes_the_verdict_and_the_test_of_that_metric_only() -> None:
    # Arrange: p = 0.034 stays below 0.05 only while no other metric is tested.
    offset = 0.04 * math.sqrt(9)
    score = _differences([0.1 - offset, 0.1 + offset] * 5)
    tasks = [TaskRuns([1.0, 1.0], [2.0, None])] + [TaskRuns([1.0, 3.0], [2.0, 2.0])] * 9
    cost = Metric("cost", RATIO, [*tasks, TaskRuns([None], [9.0])])

    # Act
    score_change, cost_change = compare_metrics([score, cost])

    # Assert: means are over tasks with a value on both sides.
    assert score_change.verdict == CHANGED
    assert (cost_change.verdict, cost_change.reason) == (None, MISSING_VALUES)
    assert (cost_change.baseline_missing, cost_change.candidate_missing) == (1, 1)
    assert (cost_change.baseline, cost_change.candidate) == pytest.approx((1.9, 2.0))
    assert (cost_change.change, cost_change.p_value) == (None, None)


def test_a_ratio_needs_positive_means() -> None:
    # Arrange: one run without cost is fine, a task without any cost has no ratio.
    usable = [([0.0, 2.0], [2.0, 2.0])] + [([1.0, 1.0], [2.0, 2.0])] * 5

    # Act
    some_zero, all_zero = _only(RATIO, usable), _only(RATIO, [*usable, ([0.0], [1.0])])

    # Assert
    assert some_zero.verdict is not None
    assert (all_zero.verdict, all_zero.reason, all_zero.change) == (None, ZERO_VALUES, None)


def test_equal_changes_on_every_task_have_a_verdict_without_an_interval() -> None:
    # Act
    all_lost = _only(DIFFERENCE, [([1.0], [0.0])] * 10)
    identical = _only(DIFFERENCE, [([1.0], [1.0])] * 10)
    copied = _only(RATIO, [([1.0, 3.0], [3.0, 1.0])] * 5)

    # Assert
    assert (all_lost.change, all_lost.verdict, all_lost.low) == (-1.0, CHANGED, None)
    assert (identical.change, identical.verdict, identical.low) == (0.0, CANNOT_TELL, None)
    assert (copied.change, copied.verdict, copied.p_value) == (1.0, CANNOT_TELL, 1.0)


def test_no_tasks_and_no_metrics_are_not_errors() -> None:
    # Act / Assert
    assert compare_metrics([]) == ()
    empty = _only(RATIO, [])
    assert (empty.tasks, empty.baseline, empty.reason) == (0, None, FEW_TASKS)


@pytest.mark.parametrize(
    ("metric", "message"),
    [
        (Metric("m", "percent", []), "unknown scale: percent"),
        (Metric("m", RATIO, [TaskRuns([1.0], [])]), "every task needs a run on both sides"),
    ],
)
def test_a_metric_that_cannot_be_compared_is_a_programming_error(
    metric: Metric, message: str
) -> None:
    # Act / Assert
    with pytest.raises(ValueError, match=message):
        compare_metrics([metric])


def test_the_table_values_used_here_agree_with_the_quantile_function() -> None:
    # Act / Assert
    assert student_t_quantile(0.975, 4) == pytest.approx(_T975_DF4, abs=1e-6)
    assert student_t_quantile(0.975, 9) == pytest.approx(_T975_DF9, abs=1e-6)
    assert student_t_quantile(0.80, 9) == pytest.approx(_T80_DF9, abs=1e-6)
