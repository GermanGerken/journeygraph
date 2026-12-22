"""Unit tests for comparing two analysis payloads."""

from __future__ import annotations

from collections.abc import Mapping

import pytest

from journeygraph.analytics.compare import (
    MAX_CHANGES,
    compare_analyses,
    newcombe_interval,
    paired_interval,
    paired_ratio,
    student_t_quantile,
    welch_interval,
)


def _node(
    node_id: str, traces: int, events: int, errors: int = 0, success: int = 0, failure: int = 0
) -> dict[str, object]:
    return {
        "id": node_id,
        "label": f"step:{node_id}",
        "trace_count": traces,
        "event_count": events,
        "error_event_count": errors,
        "metrics": {"duration_ms": {"p95": 10}},
        "trace_outcomes": {"counts": {"success": success, "failure": failure, "unknown": 0}},
    }


def _report(
    traces: int,
    success: int,
    failure: int,
    nodes: list[dict[str, object]],
    *,
    unknown: int = 0,
    cost: tuple[int, float] = (0, 0.0),
    p95: float | None = 100,
    variants: list[dict[str, object]] | None = None,
    transitions: list[dict[str, object]] | None = None,
    cohorts: list[dict[str, object]] | None = None,
    scores: tuple[int, float | None] = (0, None),
    score_std: float | None = None,
) -> dict[str, object]:
    return {
        "schema_version": "1.2",
        "totals": {"traces": traces, "events": traces * 3},
        "outcomes": {"counts": {"success": success, "failure": failure, "unknown": unknown}},
        "nodes": nodes,
        "transitions": transitions or [],
        "path_variants": variants or [],
        "cohorts": {"key": "workflow", "items": cohorts or []},
        "scores": {"count": scores[0], "mean": scores[1], "std": score_std},
        "metrics": {
            "cost_usd": {"count": cost[0], "sum": cost[1]},
            "total_tokens": {"count": 0, "sum": 0},
            "duration_ms": {"count": traces * 3, "p50": 10, "p95": p95},
        },
    }


def _cohort(
    value: object,
    traces: int,
    success: int,
    failure: int,
    *,
    events: int = 0,
    cost: tuple[int, float] = (0, 0.0),
    scores: tuple[int, float | None] = (0, None),
    score_std: float | None = None,
) -> dict[str, object]:
    return {
        "cohort_id": f"id-{value}",
        "key": "workflow",
        "value": value,
        "trace_count": traces,
        "event_count": events,
        "outcomes": {"success": success, "failure": failure, "unknown": traces - success - failure},
        "metrics": {
            "cost_usd": {"count": cost[0], "sum": cost[1]},
            "total_tokens": {"count": 0, "sum": 0},
        },
        "scores": {"count": scores[0], "mean": scores[1], "std": score_std},
    }


def _cohort_kinds(diff: Mapping[str, object]) -> list[tuple[str, str, str]]:
    return [
        (str(item["kind"]), str(item["label"]), str(item["statement"]))
        for item in diff["changes"]  # type: ignore[union-attr]
        if str(item["kind"]).startswith("cohort_")
    ]


def _kinds(diff: Mapping[str, object]) -> list[tuple[str, str]]:
    return [(str(item["kind"]), str(item["label"])) for item in diff["changes"]]  # type: ignore[union-attr]


def test_newcombe_interval_matches_published_example() -> None:
    # Newcombe (1998), example (a): 56/70 versus 48/80 gives 0.0524 to 0.3339 for p1 - p2.
    interval = newcombe_interval(56, 70, 48, 80)
    assert interval is not None
    assert interval["low"] == pytest.approx(-0.3339, abs=5e-5)
    assert interval["high"] == pytest.approx(-0.0524, abs=5e-5)
    assert newcombe_interval(0, 0, 1, 2) is None


def test_categories_report_status_shares_and_deltas() -> None:
    # Arrange
    baseline = _report(10, 8, 2, [_node("a", 10, 10, errors=2), _node("gone", 5, 5)])
    candidate = _report(20, 10, 10, [_node("a", 10, 20, errors=10), _node("new", 4, 4)])

    # Act
    diff = compare_analyses(baseline, candidate)

    # Assert
    categories = {item["node_id"]: item for item in diff["categories"]}  # type: ignore[union-attr]
    assert [item["status"] for item in diff["categories"]] == ["common", "removed", "added"]  # type: ignore[union-attr]
    common = categories["a"]
    assert common["trace_share_delta"] == -0.5
    assert common["error_rate_delta"] == pytest.approx(0.3)
    assert categories["new"]["trace_share_delta"] is None
    assert categories["gone"]["candidate"] is None
    success = diff["outcomes"]["known_success"]  # type: ignore[index]
    assert success["baseline"] == 0.8 and success["candidate"] == 0.5
    assert success["delta"] == pytest.approx(-0.3)


def test_changes_follow_thresholds_and_rank_by_kind_then_effect() -> None:
    # Arrange
    baseline = _report(
        10,
        8,
        2,
        [_node("a", 10, 10, errors=1), _node("b", 5, 5), _node("old", 3, 3)],
        cost=(10, 0.1),
        p95=100,
        variants=[
            {"variant_id": "v1", "trace_count": 10, "steps": [{"labels": ["x"], "repeated": True}]}
        ],
    )
    candidate = _report(
        10,
        5,
        5,
        [_node("a", 10, 10, errors=3), _node("b", 7, 7), _node("fresh", 3, 3)],
        cost=(10, 0.13),
        p95=119,
        variants=[
            {
                "variant_id": "v1",
                "trace_count": 9,
                "steps": [{"labels": ["x", "y"], "repeated": True}],
            }
        ],
    )

    # Act
    diff = compare_analyses(baseline, candidate)

    # Assert: cost +30% passes, p95 +19% and variant -10pp within the share threshold.
    assert _kinds(diff) == [
        ("success_rate_change", "success among known outcomes"),
        ("category_added", "step:fresh"),
        ("category_removed", "step:old"),
        ("category_share_change", "step:b"),
        ("category_error_rate_change", "step:a"),
        ("variant_share_change", "(x → y)+"),
        ("cost_per_trace_change", "Mean supplied cost per trace"),
    ]


def test_changes_respect_min_support_and_missing_values() -> None:
    # Arrange
    baseline = _report(2, 2, 0, [_node("a", 2, 2)], cost=(0, 0.0), p95=None)
    candidate = _report(2, 0, 2, [_node("a", 2, 2, errors=2), _node("z", 2, 2)], p95=None)

    # Act
    diff = compare_analyses(baseline, candidate)

    # Assert
    assert diff["changes"] == []
    metrics = diff["metrics"]  # type: ignore[index]
    assert metrics["mean_cost_per_trace"] == {
        "baseline": None,
        "candidate": None,
        "delta": None,
        "relative_delta": None,
        "interval": None,
        "paired_interval": None,
        "paired_ratio": None,
    }
    assert _kinds(compare_analyses(baseline, candidate, min_support=1))[0][0] == (
        "success_rate_change"
    )


def test_transitions_and_variants_use_union_with_zero_shares() -> None:
    # Arrange
    edge = {
        "source": "a",
        "target": "b",
        "source_label": "A",
        "target_label": "B",
        "trace_count": 4,
    }
    baseline = _report(4, 4, 0, [], transitions=[edge])
    candidate = _report(4, 4, 0, [])

    # Act
    diff = compare_analyses(baseline, candidate)

    # Assert
    assert diff["transitions"] == [
        {
            "transition_id": "a>b",
            "source": "a",
            "target": "b",
            "labels": ["A", "B"],
            "status": "removed",
            "baseline_trace_count": 4,
            "candidate_trace_count": 0,
            "baseline_share": 1.0,
            "candidate_share": 0.0,
            "share_delta": -1.0,
        }
    ]


def test_changes_are_capped() -> None:
    nodes = [_node(f"n{index:02d}", 5, 5) for index in range(MAX_CHANGES + 5)]
    diff = compare_analyses(_report(10, 5, 5, []), _report(10, 5, 5, nodes))
    assert len(diff["changes"]) == MAX_CHANGES  # type: ignore[arg-type]


@pytest.mark.parametrize("invalid", [0, True])
def test_min_support_must_be_positive(invalid: object) -> None:
    with pytest.raises(ValueError):
        compare_analyses({}, {}, min_support=invalid)  # type: ignore[arg-type]


def test_cohorts_report_union_sides_and_deltas() -> None:
    # Arrange
    baseline = _report(
        6,
        4,
        2,
        [],
        cohorts=[
            _cohort("a", 4, 3, 1, events=40, cost=(4, 0.4)),
            _cohort("gone", 2, 1, 1, events=10),
        ],
    )
    candidate = _report(
        6,
        5,
        1,
        [],
        cohorts=[
            _cohort("a", 4, 4, 0, events=60, cost=(4, 0.6)),
            _cohort("new", 2, 1, 0, events=8),
        ],
    )

    # Act
    diff = compare_analyses(baseline, candidate)

    # Assert
    section = diff["cohorts"]
    cohorts = {item["value"]: item for item in section["items"]}  # type: ignore[index]
    assert section["key"] == "workflow"  # type: ignore[index]
    assert {value: item["status"] for value, item in cohorts.items()} == {
        "a": "common",
        "gone": "removed",
        "new": "added",
    }
    common = cohorts["a"]
    assert common["baseline"] == {
        "trace_count": 4,
        "known_outcomes": 4,
        "known_success_rate": 0.75,
        "mean_events_per_trace": 10.0,
        "mean_cost_per_trace": 0.1,
        "mean_total_tokens_per_trace": None,
        "cost_present": 4,
        "mean_score": None,
        "score_std": None,
        "score_present": 0,
        "cost_complete": False,
        "trace_wall_ms": None,
        "trace_work_ms": None,
    }
    assert common["known_success_rate_delta"] == 0.25
    assert common["mean_events_per_trace_delta"] == 5.0
    assert common["mean_cost_per_trace_relative_delta"] == pytest.approx(0.5)
    assert cohorts["new"]["baseline"] is None
    assert cohorts["new"]["candidate"]["known_outcomes"] == 1
    assert cohorts["new"]["candidate"]["mean_cost_per_trace"] is None
    assert cohorts["gone"]["known_success_rate_delta"] is None


def test_cohort_changes_follow_thresholds_and_support() -> None:
    # Arrange: cohort "a" moves success by 50 points and cost by +50%; "b" stays within the
    # thresholds; traces without the key (value None) change but are not a cohort.
    baseline = _report(
        9,
        6,
        3,
        [],
        cohorts=[
            _cohort("a", 4, 2, 2, cost=(4, 0.4)),
            _cohort("b", 3, 3, 0, cost=(3, 0.3)),
            _cohort(None, 2, 1, 1, cost=(2, 0.2)),
        ],
    )
    candidate = _report(
        9,
        8,
        1,
        [],
        cohorts=[
            _cohort("a", 4, 4, 0, cost=(4, 0.6)),
            _cohort("b", 3, 3, 0, cost=(3, 0.33)),
            _cohort(None, 2, 1, 1, cost=(2, 0.8)),
        ],
    )

    # Act
    diff = compare_analyses(baseline, candidate)
    strict = compare_analyses(baseline, candidate, min_support=5)

    # Assert
    assert _cohort_kinds(diff) == [
        (
            "cohort_success_rate_change",
            "workflow=a",
            "In cohort workflow=a, success among known outcomes moved from 50% to 100% "
            "(+50 percentage points).",
        ),
        (
            "cohort_cost_per_trace_change",
            "workflow=a",
            "In cohort workflow=a, mean supplied cost per trace moved from 0.1 to 0.15 (+50%).",
        ),
    ]
    assert _cohort_kinds(strict) == []


def test_single_cohort_adds_no_cohort_changes() -> None:
    # Arrange: one cohort is the whole sample, which the global changes already cover.
    baseline = _report(4, 1, 3, [], cohorts=[_cohort("only", 4, 1, 3, cost=(4, 0.4))])
    candidate = _report(4, 4, 0, [], cohorts=[_cohort("only", 4, 4, 0, cost=(4, 0.8))])

    # Act
    diff = compare_analyses(baseline, candidate)

    # Assert
    assert ("success_rate_change", "success among known outcomes") in _kinds(diff)
    assert _cohort_kinds(diff) == []


def test_one_named_cohort_with_untagged_traces_adds_no_cohort_changes() -> None:
    # Arrange: "only" is nearly the whole sample; the untagged traces are not a cohort.
    baseline = _report(
        5,
        1,
        4,
        [],
        cohorts=[_cohort("only", 4, 1, 3, cost=(4, 0.4)), _cohort(None, 1, 0, 1)],
    )
    candidate = _report(
        5,
        4,
        1,
        [],
        cohorts=[_cohort("only", 4, 4, 0, cost=(4, 0.8)), _cohort(None, 1, 0, 1)],
    )

    # Act
    diff = compare_analyses(baseline, candidate)

    # Assert
    assert _cohort_kinds(diff) == []


def test_cohorts_missing_from_payloads_yield_an_empty_section() -> None:
    assert compare_analyses({}, {})["cohorts"] == {"key": None, "items": []}


def test_mean_score_change_follows_threshold_and_support() -> None:
    # Arrange
    baseline = _report(4, 4, 0, [], scores=(4, 0.70))
    moved = _report(4, 4, 0, [], scores=(4, 0.62))
    nearly = _report(4, 4, 0, [], scores=(4, 0.66))

    # Act
    diff = compare_analyses(baseline, moved)

    # Assert
    metric = diff["metrics"]["mean_score"]  # type: ignore[index]
    assert metric["delta"] == pytest.approx(-0.08)
    assert ("score_change", "mean score") in _kinds(diff)
    statement = next(c["statement"] for c in diff["changes"] if c["kind"] == "score_change")  # type: ignore[union-attr]
    assert statement == "Mean score moved from 0.700 to 0.620 (-0.080)."
    assert ("score_change", "mean score") not in _kinds(compare_analyses(baseline, nearly))
    assert ("score_change", "mean score") not in _kinds(
        compare_analyses(baseline, moved, min_support=5)
    )


def test_scores_missing_on_one_side_give_no_score_change() -> None:
    diff = compare_analyses(_report(4, 4, 0, []), _report(4, 4, 0, [], scores=(4, 0.5)))
    assert diff["metrics"]["mean_score"]["delta"] is None  # type: ignore[index]
    assert all(kind != "score_change" for kind, _ in _kinds(diff))


def test_cohort_score_change_is_reported_per_cohort() -> None:
    # Arrange: cohort a falls by 0.2; cohort b moves by 0.01.
    baseline = _report(
        6,
        6,
        0,
        [],
        cohorts=[_cohort("a", 3, 3, 0, scores=(3, 0.8)), _cohort("b", 3, 3, 0, scores=(3, 0.5))],
    )
    candidate = _report(
        6,
        6,
        0,
        [],
        cohorts=[_cohort("a", 3, 3, 0, scores=(3, 0.6)), _cohort("b", 3, 3, 0, scores=(3, 0.51))],
    )

    # Act
    diff = compare_analyses(baseline, candidate)

    # Assert
    cohorts = {item["value"]: item for item in diff["cohorts"]["items"]}  # type: ignore[index]
    assert cohorts["a"]["mean_score_delta"] == pytest.approx(-0.2)
    assert cohorts["a"]["baseline"]["score_present"] == 3
    assert [(kind, label) for kind, label, _ in _cohort_kinds(diff)] == [
        ("cohort_score_change", "workflow=a")
    ]


@pytest.mark.parametrize(
    ("df", "expected"),
    # two-sided 95% critical values from a published Student t table
    [
        (1, 12.7062),
        (2, 4.3027),
        (3, 3.1824),
        (5, 2.5706),
        (10, 2.2281),
        (30, 2.0423),
        (120, 1.9799),
    ],
)
def test_student_t_quantile_matches_published_table(df: float, expected: float) -> None:
    assert student_t_quantile(0.975, df) == pytest.approx(expected, abs=5e-4)


@pytest.mark.parametrize(("probability", "df"), [(0.5, 3), (1.0, 3), (0.975, 0)])
def test_student_t_quantile_rejects_invalid_arguments(probability: float, df: float) -> None:
    with pytest.raises(ValueError):
        student_t_quantile(probability, df)


def test_welch_interval_matches_a_hand_computation() -> None:
    # Arrange: means 0.75 and 0.60, standard deviations 0.05 and 0.10, six traces each.
    # se^2 = 0.0025/6 + 0.01/6; df = se^4 / ((0.0025/6)^2/5 + (0.01/6)^2/5) = 7.3529;
    # t(0.975, 7.3529) = 2.3423; margin = 2.3423 * sqrt(se^2) = 0.10689.

    # Act
    interval = welch_interval((0.75, 0.05, 6), (0.60, 0.10, 6))

    # Assert
    assert interval is not None
    assert interval["method"] == "welch"
    assert interval["df"] == pytest.approx(7.3529, abs=1e-4)
    assert interval["low"] == pytest.approx(-0.25689, abs=1e-4)
    assert interval["high"] == pytest.approx(-0.04311, abs=1e-4)


@pytest.mark.parametrize(
    ("baseline", "candidate"),
    [
        ((0.5, 0.0, 3), (0.5, 0.0, 3)),
        ((0.5, None, 1), (0.4, 0.1, 3)),
        ((None, None, 0), (0.4, 0.1, 3)),
    ],
)
def test_welch_interval_needs_two_values_and_some_spread(
    baseline: tuple[float | None, float | None, int],
    candidate: tuple[float | None, float | None, int],
) -> None:
    assert welch_interval(baseline, candidate) is None


def test_paired_interval_uses_named_cohorts_present_on_both_sides() -> None:
    # Arrange: a +0.10, b +0.20, c +0.15 (named, common); "gone" and the null cohort do not pair.
    baseline = _report(
        12,
        12,
        0,
        [],
        scores=(12, 0.5),
        score_std=0.2,
        cohorts=[
            _cohort("a", 3, 3, 0, scores=(3, 0.40)),
            _cohort("b", 3, 3, 0, scores=(3, 0.50)),
            _cohort("c", 3, 3, 0, scores=(3, 0.60)),
            _cohort("gone", 2, 2, 0, scores=(2, 0.9)),
            _cohort(None, 1, 1, 0, scores=(1, 0.1)),
        ],
    )
    candidate = _report(
        12,
        12,
        0,
        [],
        scores=(12, 0.65),
        score_std=0.2,
        cohorts=[
            _cohort("a", 3, 3, 0, scores=(3, 0.50)),
            _cohort("b", 3, 3, 0, scores=(3, 0.70)),
            _cohort("c", 3, 3, 0, scores=(3, 0.75)),
            _cohort(None, 1, 1, 0, scores=(1, 0.9)),
        ],
    )

    # Act
    metric = compare_analyses(baseline, candidate)["metrics"]["mean_score"]  # type: ignore[index]

    # Assert: differences 0.10, 0.20, 0.15 -> mean 0.15, sd 0.05, t(0.975, 2) = 4.3027
    paired = metric["paired_interval"]
    assert paired["method"] == "paired_t"
    assert (paired["pairs"], paired["df"]) == (3, 2)
    assert paired["mean_difference"] == pytest.approx(0.15)
    margin = 4.3027 * 0.05 / 3**0.5
    assert paired["low"] == pytest.approx(0.15 - margin, abs=1e-4)
    assert paired["high"] == pytest.approx(0.15 + margin, abs=1e-4)
    assert metric["interval"]["method"] == "welch"


def test_paired_interval_needs_two_pairs_that_differ() -> None:
    assert paired_interval([0.1]) is None
    assert paired_interval([0.2, 0.2, 0.2]) is None
    assert paired_interval([0.0, 0.3])["low"] == -1.0  # type: ignore[index]  # clipped


def test_intervals_for_durations_are_not_clipped() -> None:
    # Arrange: millisecond values far outside the score range [-1, 1].
    # Act
    welch = welch_interval((1000.0, 100.0, 5), (1500.0, 100.0, 5), bounds=None)
    paired = paired_interval([400.0, 500.0, 600.0], bounds=None)

    # Assert
    assert welch is not None and paired is not None
    assert float(welch["low"]) > 1.0  # type: ignore[arg-type]
    assert paired["mean_difference"] == 500.0
    assert float(paired["high"]) > 600.0  # type: ignore[arg-type]


def test_paired_ratio_is_the_geometric_mean_of_cohort_ratios() -> None:
    # Arrange: ratios 2, 4, and 1.5 -> geometric mean 12 ** (1/3) = 2.28943; the interval is a
    # t-interval on the logarithms (df 2, t = 4.3027) mapped back: 0.6543 to 8.0107.
    pairs = [(100.0, 200.0), (50.0, 200.0), (10.0, 15.0)]

    # Act
    ratio = paired_ratio(pairs)

    # Assert
    assert ratio is not None
    assert (ratio["method"], ratio["pairs"], ratio["df"]) == ("paired_log_t", 3, 2)
    assert ratio["ratio"] == pytest.approx(12 ** (1 / 3))
    assert ratio["low"] == pytest.approx(0.6543, abs=1e-4)
    assert ratio["high"] == pytest.approx(8.0107, abs=1e-4)


@pytest.mark.parametrize(
    "pairs",
    [
        [(100.0, 200.0)],
        [(100.0, 200.0), (0.0, 50.0)],
        [(100.0, 150.0), (10.0, 15.0)],
    ],
)
def test_paired_ratio_needs_two_positive_pairs_that_differ(
    pairs: list[tuple[float, float]],
) -> None:
    assert paired_ratio(pairs) is None


def _with_trace_metrics(
    item: dict[str, object],
    wall: tuple[float, float | None, int],
    *,
    cost: tuple[float | None, float | None, int, int] = (None, None, 0, 0),
) -> dict[str, object]:
    """Attach analysis 1.5 trace_metrics.

    ``wall`` is (mean, std, count) and is reused for work; ``cost`` is (mean, std, count, missing).
    """

    def summary(mean: float | None, std: float | None, count: int, missing: int = 0) -> object:
        return {"count": count, "missing_count": missing, "mean": mean, "std": std}

    item["trace_metrics"] = {
        "scope": "traces",
        "wall_ms": summary(*wall),
        "work_ms": summary(*wall),
        "cost_usd": summary(*cost),
    }
    return item


def test_diff_reports_paired_wall_time_and_ratio_over_common_cohorts() -> None:
    # Arrange: cohorts a, b, c get slower by 100, 200, 600 ms on wall time (2 traces each);
    # "gone" exists only in the baseline and does not pair.
    def side(walls: dict[str, float], mean: float) -> dict[str, object]:
        cohorts = [
            _with_trace_metrics(_cohort(name, 2, 2, 0), (wall, 10.0, 2))
            for name, wall in walls.items()
        ]
        return _with_trace_metrics(_report(6, 6, 0, [], cohorts=cohorts), (mean, 100.0, 6))

    baseline = side({"a": 1000.0, "b": 2000.0, "c": 3000.0, "gone": 50.0}, 2000.0)
    candidate = side({"a": 1100.0, "b": 2200.0, "c": 3600.0}, 2300.0)

    # Act
    metrics = compare_analyses(baseline, candidate)["metrics"]
    wall = metrics["trace_wall_ms"]  # type: ignore[index]

    # Assert: differences 100, 200, 600 -> mean 300, sd sqrt(70000) = 264.575, df 2;
    # ratios 1.1, 1.1, 1.2 -> geometric mean (1.1 * 1.1 * 1.2) ** (1/3) = 1.13277.
    assert (wall["baseline"], wall["candidate"], wall["delta"]) == (2000.0, 2300.0, 300.0)
    paired = wall["paired_interval"]
    assert (paired["pairs"], paired["mean_difference"]) == (3, 300.0)
    margin = 4.3027 * 70000**0.5 / 3**0.5
    assert paired["low"] == pytest.approx(300 - margin, abs=0.1)
    assert paired["high"] == pytest.approx(300 + margin, abs=0.1)
    assert wall["paired_ratio"]["ratio"] == pytest.approx((1.1 * 1.1 * 1.2) ** (1 / 3))
    assert wall["interval"]["method"] == "welch"
    assert wall["interval"]["high"] > 1.0
    # Without supplied costs the cost intervals stay null.
    cost = metrics["mean_cost_per_trace"]  # type: ignore[index]
    assert (cost["interval"], cost["paired_interval"], cost["paired_ratio"]) == (None, None, None)


def test_cost_intervals_need_a_cost_on_every_trace() -> None:
    # Arrange: cost is supplied on 4 of 6 baseline traces, so the per-trace mean is not the
    # reported mean cost per trace; cohort a is complete on both sides, cohort b is not.
    def side(total: float, missing: int, cohort_b_missing: int) -> dict[str, object]:
        cohorts = [
            _with_trace_metrics(
                _cohort("a", 3, 3, 0, cost=(3, total / 2)),
                (1.0, 0.1, 3),
                cost=(total / 6, 0.01, 3, 0),
            ),
            _with_trace_metrics(
                _cohort("b", 3, 3, 0, cost=(3, total / 2)),
                (1.0, 0.1, 3),
                cost=(total / 6, 0.01, 3 - cohort_b_missing, cohort_b_missing),
            ),
        ]
        report = _report(6, 6, 0, [], cost=(6, total), cohorts=cohorts)
        cost = (total / 6, 0.02, 6 - missing, missing)
        return _with_trace_metrics(report, (1.0, 0.1, 6), cost=cost)

    # Act
    incomplete = compare_analyses(side(0.6, 2, 1), side(0.9, 0, 0))["metrics"]
    complete = compare_analyses(side(0.6, 0, 0), side(0.9, 0, 0))["metrics"]

    # Assert
    assert incomplete["mean_cost_per_trace"]["interval"] is None  # type: ignore[index]
    assert incomplete["mean_cost_per_trace"]["paired_interval"] is None  # type: ignore[index]
    assert complete["mean_cost_per_trace"]["interval"]["method"] == "welch"  # type: ignore[index]
    # Both cohorts move by the same 0.05, so the paired interval has no spread.
    assert complete["mean_cost_per_trace"]["paired_interval"] is None  # type: ignore[index]


def test_change_statements_write_large_values_without_exponents() -> None:
    # Arrange: event p95 durations in milliseconds, as real agent runs produce them.
    baseline = _report(10, 8, 2, [_node("a", 10, 10)], cost=(10, 12.7535), p95=1020890.7)
    candidate = _report(10, 8, 2, [_node("a", 10, 10)], cost=(10, 8.02884), p95=649491.0)

    # Act
    diff = compare_analyses(baseline, candidate)

    # Assert
    statements = [str(item["statement"]) for item in diff["changes"]]  # type: ignore[union-attr]
    assert "Mean supplied cost per trace moved from 1.275 to 0.8029 (-37%)." in statements
    assert "Event p95 duration (ms) moved from 1,020,891 to 649,491 (-36%)." in statements
    assert not any("e+0" in statement for statement in statements)
