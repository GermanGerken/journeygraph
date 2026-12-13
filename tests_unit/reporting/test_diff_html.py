"""How the diff report orders and labels the duration and cost intervals."""

from __future__ import annotations

from journeygraph.reporting.diff_html import render_diff_html


def _diff(
    baseline_traces: list[int],
    candidate_traces: list[int],
    extra_cohorts: tuple[dict[str, object], ...] = (),
) -> dict[str, object]:
    cohorts: list[dict[str, object]] = [
        {
            "value": f"task-{index}",
            "status": "common",
            "baseline": {"trace_count": before},
            "candidate": {"trace_count": after},
        }
        for index, (before, after) in enumerate(zip(baseline_traces, candidate_traces, strict=True))
    ]
    pairs = len(cohorts)
    return {
        "cohorts": {"key": "task", "items": [*cohorts, *extra_cohorts]},
        "metrics": {
            "mean_cost_per_trace": {
                "baseline": 0.1,
                "candidate": 0.2,
                "relative_delta": 1.0,
                "delta": 0.1,
                "paired_interval": {"low": 0.05, "high": 0.15, "pairs": pairs},
                "paired_ratio": {"ratio": 2.0, "low": 1.5, "high": 2.5, "pairs": pairs},
            }
        },
    }


RATIO = "ratio 2.00 (1.50 to 2.50, paired over 3 cohorts)"
FLAGGED_RATIO = (
    "ratio 2.00 (1.50 to 2.50, paired over 3 cohorts, fewer than 3 traces per cohort, "
    "can drift for large changes)"
)
CHANGE = "+0.1 (+0.05 to +0.15, paired over 3 cohorts)"


def test_ratio_leads_unflagged_with_three_runs_per_cohort() -> None:
    # Arrange
    diff = _diff([3, 3, 4], [3, 5, 3])

    # Act
    html = render_diff_html(diff)

    # Assert
    assert f"{RATIO}; change {CHANGE}" in html
    assert "traces per cohort, can drift" not in html


def test_ratio_leads_flagged_when_one_side_has_single_runs() -> None:
    # Arrange: the baseline has three runs per task, the candidate one (median 1 < 3).
    diff = _diff([3, 3, 3], [1, 1, 3])

    # Act
    html = render_diff_html(diff)

    # Assert
    assert f"{FLAGGED_RATIO}; change {CHANGE}" in html


def test_threshold_uses_the_median_of_named_common_cohorts() -> None:
    # Arrange: two-run cohorts are below the threshold; the added and unnamed cohorts with many
    # traces do not count, so the median stays at 2.
    diff = _diff(
        [2, 2, 2],
        [2, 2, 2],
        (
            {"value": "task-new", "status": "added", "candidate": {"trace_count": 50}},
            {
                "value": None,
                "status": "common",
                "baseline": {"trace_count": 50},
                "candidate": {"trace_count": 50},
            },
        ),
    )

    # Act
    html = render_diff_html(diff)

    # Assert
    assert f"{FLAGGED_RATIO}; change {CHANGE}" in html
