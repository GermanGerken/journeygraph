"""Unit tests for comparing two analysis payloads."""

from __future__ import annotations

from collections.abc import Mapping

import pytest

from journeygraph.analytics.compare import MAX_CHANGES, compare_analyses, newcombe_interval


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
) -> dict[str, object]:
    return {
        "schema_version": "1.2",
        "totals": {"traces": traces, "events": traces * 3},
        "outcomes": {"counts": {"success": success, "failure": failure, "unknown": unknown}},
        "nodes": nodes,
        "transitions": transitions or [],
        "path_variants": variants or [],
        "cohorts": {"key": "workflow", "items": cohorts or []},
        "scores": {"count": scores[0], "mean": scores[1]},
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
        "scores": {"count": scores[0], "mean": scores[1]},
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
        "score_present": 0,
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
