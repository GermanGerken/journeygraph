"""Black-box acceptance tests for `journeygraph diff` and `journeygraph check`."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

import pytest

from tests_functional.helpers import (
    CommandResult,
    assert_no_traceback,
    inspect_static_html,
    read_json,
)

BASELINE = "release_baseline.jsonl"
CANDIDATE = "release_candidate.jsonl"


def test_diff_reports_hand_computed_release_changes(
    cli: Callable[..., CommandResult], fixture_dir: Path, tmp_path: Path
) -> None:
    # Arrange: baseline 8 successes and 2 model errors; candidate adds a reranker on 5
    # successful traces, has 5 failing model errors, doubles cost, and raises p95 to 1500 ms.
    output_dir = tmp_path / "diff"

    # Act
    result = cli(
        "diff", fixture_dir / BASELINE, fixture_dir / CANDIDATE, "--output-dir", output_dir
    )

    # Assert
    result.assert_exit(0)
    assert sorted(path.name for path in output_dir.iterdir()) == ["diff.html", "diff.json"]
    diff = read_json(output_dir / "diff.json")
    assert diff["diff_schema_version"] == "1.4"
    assert [(change["kind"], change["label"]) for change in diff["changes"]] == [
        ("success_rate_change", "success among known outcomes"),
        ("category_added", "tool:rerank"),
        ("category_error_rate_change", "model:llm"),
        ("variant_share_change", "request:user → retrieval:docs → tool:rerank → model:llm"),
        ("variant_share_change", "request:user → retrieval:docs → model:llm"),
        ("cost_per_trace_change", "Mean supplied cost per trace"),
        ("duration_p95_change", "Event p95 duration (ms)"),
    ]
    success = diff["outcomes"]["known_success"]
    assert (success["baseline"], success["candidate"]) == (0.8, 0.5)
    assert success["interval"]["method"] == "newcombe"
    # With 10 traces per side the 95% interval for the -0.3 change still includes zero.
    assert success["interval"]["low"] < -0.3 < 0 < success["interval"]["high"]
    assert diff["metrics"]["mean_cost_per_trace"]["relative_delta"] == 1.0
    assert diff["metrics"]["duration_p95_ms"] == {
        "baseline": 1000.0,
        "candidate": 1500.0,
        "delta": 500.0,
        "relative_delta": 0.5,
    }
    assert "change: Success among known outcomes moved from 80% to 50%" in result.stdout

    html = inspect_static_html(output_dir / "diff.html")
    assert "Notable changes" in html.text
    assert "tool:rerank is new" in html.text
    # Without cohorts on both sides nothing is paired, so the report names the Welch interval as
    # unpaired and shows no ratio.
    assert "Welch, unpaired" in html.text
    assert not re.search(r"paired over \d+ cohorts", html.text)


def test_diff_compares_cohorts_by_metadata_key(
    cli: Callable[..., CommandResult], fixture_dir: Path, tmp_path: Path
) -> None:
    # Arrange: task-a is unchanged (3 successes at 0.01 per trace); task-b goes from 2 of 3
    # successes at 0.02 per trace to 0 of 3 at 0.04.
    output_dir = tmp_path / "diff"

    # Act
    result = cli(
        "diff",
        fixture_dir / "cohort_baseline.jsonl",
        fixture_dir / "cohort_candidate.jsonl",
        "--cohort-key",
        "workflow",
        "--output-dir",
        output_dir,
    )

    # Assert
    result.assert_exit(0)
    diff = read_json(output_dir / "diff.json")
    cohorts = {item["value"]: item for item in diff["cohorts"]["items"]}
    assert diff["cohorts"]["key"] == "workflow"
    assert sorted(cohorts) == ["task-a", "task-b"]
    assert cohorts["task-a"]["known_success_rate_delta"] == 0.0
    assert cohorts["task-a"]["mean_cost_per_trace_relative_delta"] == 0.0
    task_b = cohorts["task-b"]
    assert task_b["status"] == "common"
    assert (task_b["baseline"]["trace_count"], task_b["candidate"]["trace_count"]) == (3, 3)
    assert task_b["baseline"]["mean_cost_per_trace"] == 0.02
    assert task_b["candidate"]["mean_cost_per_trace"] == 0.04
    assert task_b["mean_cost_per_trace_relative_delta"] == 1.0
    assert task_b["mean_events_per_trace_delta"] == 0.0
    assert [(change["kind"], change["label"]) for change in diff["changes"]] == [
        ("success_rate_change", "success among known outcomes"),
        ("cost_per_trace_change", "Mean supplied cost per trace"),
        ("cohort_success_rate_change", "workflow=task-b"),
        ("cohort_cost_per_trace_change", "workflow=task-b"),
    ]
    assert (
        "change: In cohort workflow=task-b, mean supplied cost per trace moved from 0.02 to "
        "0.04 (+100%)." in result.stdout
    )

    html = inspect_static_html(output_dir / "diff.html")
    assert "Cohorts" in html.text
    assert "task-b" in html.text


def test_diff_without_cohort_metadata_reports_no_cohort_changes(
    cli: Callable[..., CommandResult], fixture_dir: Path, tmp_path: Path
) -> None:
    # Arrange: the release fixtures carry no `cohort` metadata, so every trace lacks the key.
    output_dir = tmp_path / "diff"

    # Act
    result = cli(
        "diff", fixture_dir / BASELINE, fixture_dir / CANDIDATE, "--output-dir", output_dir
    )

    # Assert
    result.assert_exit(0)
    diff = read_json(output_dir / "diff.json")
    assert [item["value"] for item in diff["cohorts"]["items"]] == [None]
    assert not [change for change in diff["changes"] if change["kind"].startswith("cohort_")]


def test_diff_reports_mean_score_changes_that_outcomes_hide(
    cli: Callable[..., CommandResult], fixture_dir: Path, tmp_path: Path
) -> None:
    # Arrange: every trace keeps its outcome; task-b's score falls from 0.6 to 0.3 on all
    # three traces, so the overall mean falls from 0.75 to 0.6.
    output_dir = tmp_path / "diff"

    # Act
    result = cli(
        "diff",
        fixture_dir / "score_baseline.jsonl",
        fixture_dir / "score_candidate.jsonl",
        "--cohort-key",
        "workflow",
        "--output-dir",
        output_dir,
    )

    # Assert
    result.assert_exit(0)
    diff = read_json(output_dir / "diff.json")
    assert diff["metrics"]["mean_score"]["baseline"] == 0.75
    assert diff["metrics"]["mean_score"]["candidate"] == 0.6
    assert diff["metrics"]["present_counts"]["candidate"]["score"] == 6
    interval = diff["metrics"]["mean_score"]["interval"]
    assert interval["method"] == "welch"
    assert interval["low"] < -0.15 < interval["high"]
    paired = diff["metrics"]["mean_score"]["paired_interval"]
    assert (paired["method"], paired["pairs"]) == ("paired_t", 2)
    assert paired["mean_difference"] == -0.15
    cohorts = {item["value"]: item for item in diff["cohorts"]["items"]}
    assert cohorts["task-a"]["mean_score_delta"] == 0.0
    assert cohorts["task-b"]["mean_score_delta"] == -0.3
    assert [(change["kind"], change["label"]) for change in diff["changes"]] == [
        ("score_change", "mean score"),
        ("cohort_score_change", "workflow=task-b"),
    ]
    assert "change: Mean score moved from 0.750 to 0.600 (-0.150)." in result.stdout

    html = inspect_static_html(output_dir / "diff.html")
    assert "Candidate mean score" in html.text
    # The paired score interval rests on 2 workflows, which the report flags.
    assert "paired over 2 cohorts, too few to rely on" in html.text
    # With the same workflows on both sides the paired interval leads and the unpaired Welch
    # interval, which counts the spread between workflows as noise, comes after it.
    paired_at = html.text.index("paired over 2 cohorts, too few to rely on: -0.150")
    assert paired_at < html.text.index("95% Welch interval, unpaired")


def test_diff_separates_wall_time_from_summed_duration_for_parallel_calls(
    cli: Callable[..., CommandResult], fixture_dir: Path, tmp_path: Path
) -> None:
    # Arrange: three tasks, two runs each. Every run does plan (100 ms), three tool calls, and
    # summarize (100 ms). In the candidate the tool calls start together and each takes 15-25%
    # longer (shared CPU). Hand-computed per-task means (ms):
    #   wall: a 6250 -> 3860, b 6250 -> 3387.5, c 6250 -> 3707.5 (-2390, -2862.5, -2542.5)
    #   work: a 6250 -> 7460, b 6250 -> 7762.5, c 6250 -> 7157.5 (+1210, +1512.5, +907.5)
    # Paired over tasks (t(0.975, 2) = 4.3027): wall -2598.33 (-3197.4 to -1999.3),
    # work +1210 (458.5 to 1961.5).
    output_dir = tmp_path / "diff"

    # Act
    result = cli(
        "diff",
        fixture_dir / "wall_sequential.jsonl",
        fixture_dir / "wall_parallel.jsonl",
        "--cohort-key",
        "task",
        "--output-dir",
        output_dir,
    )

    # Assert
    result.assert_exit(0)
    metrics = read_json(output_dir / "diff.json")["metrics"]
    wall, work = metrics["trace_wall_ms"], metrics["trace_work_ms"]
    assert wall["baseline"] == 6250
    assert round(wall["candidate"], 3) == 3651.667
    assert work["candidate"] == 7460
    wall_paired, work_paired = wall["paired_interval"], work["paired_interval"]
    assert (wall_paired["method"], wall_paired["pairs"]) == ("paired_t", 3)
    assert round(wall_paired["mean_difference"], 2) == -2598.33
    assert round(wall_paired["low"], 1) == -3197.4
    assert round(wall_paired["high"], 1) == -1999.3
    assert round(work_paired["low"], 1) == 458.5
    assert round(work_paired["high"], 1) == 1961.5
    # Wall time shrinks and work grows: the ratios sit on opposite sides of 1.
    assert wall["paired_ratio"]["high"] < 1 < work["paired_ratio"]["low"]
    assert wall["interval"]["method"] == "welch"

    html = inspect_static_html(output_dir / "diff.html")
    assert "trace wall ms" in html.text
    assert "Change (95% interval)" in html.text
    assert "paired over 3 cohorts" in html.text
    assert "too few to rely on" not in html.text
    # The ratio leads; two runs per task are fewer than 3, so it carries the drift flag.
    assert re.search(
        r"ratio \d\.\d\d \(\d\.\d\d to \d\.\d\d, paired over 3 cohorts, fewer than 3 "
        r"traces per cohort, can drift for large changes\); change [+-]",
        html.text,
    )


def test_diff_is_deterministic_and_protects_inputs(
    cli: Callable[..., CommandResult], fixture_dir: Path, tmp_path: Path
) -> None:
    # Act
    cli(
        "diff", fixture_dir / BASELINE, fixture_dir / CANDIDATE, "--output-dir", tmp_path / "a"
    ).assert_exit(0)
    cli(
        "diff", fixture_dir / BASELINE, fixture_dir / CANDIDATE, "--output-dir", tmp_path / "b"
    ).assert_exit(0)
    occupied = cli(
        "diff", fixture_dir / BASELINE, fixture_dir / CANDIDATE, "--output-dir", tmp_path / "a"
    )

    # Assert
    for name in ("diff.json", "diff.html"):
        assert (tmp_path / "a" / name).read_bytes() == (tmp_path / "b" / name).read_bytes()
    occupied.assert_exit(4)
    assert_no_traceback(occupied)


def _rules(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "rules.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_check_passes_and_fails_with_documented_exit_codes(
    cli: Callable[..., CommandResult], fixture_dir: Path, tmp_path: Path
) -> None:
    # Arrange
    passing = _rules(
        tmp_path, "[thresholds]\nmin_success_rate = 0.5\nmax_error_event_rate = 0.15\n"
    )
    failing = tmp_path / "failing.toml"
    failing.write_text(
        "[thresholds]\nmin_success_rate = 0.6\n"
        "[regressions]\nmax_success_rate_drop = 0.1\nforbid_new_categories = true\n",
        encoding="utf-8",
    )
    summary = tmp_path / "summary.md"

    # Act
    ok = cli("check", fixture_dir / CANDIDATE, "--rules", passing)
    bad = cli(
        "check",
        fixture_dir / CANDIDATE,
        "--rules",
        failing,
        "--baseline",
        fixture_dir / BASELINE,
        "--summary-md",
        summary,
    )

    # Assert
    ok.assert_exit(0)
    assert "check: 2 of 2 rule(s) passed" in ok.stdout
    bad.assert_exit(5)
    assert "FAIL min_success_rate" in bad.stdout
    assert "FAIL max_success_rate_drop" in bad.stdout
    assert "FAIL forbid_new_categories: new categories: tool:rerank" in bad.stdout
    assert "check: 0 of 3 rule(s) passed" in bad.stdout
    text = summary.read_text(encoding="utf-8")
    assert "0 of 3 rule(s) passed." in text
    assert "| `max_success_rate_drop` | **fail** | 0.3 | 0.1 |" in text


@pytest.mark.parametrize(
    ("rules_text", "extra", "message"),
    [
        ("[thresholds]\nmystery = 1\n", (), "unknown rule"),
        ("[regressions]\nmax_success_rate_drop = 0.1\n", (), "require --baseline"),
        ("[thresholds\n", (), "invalid TOML"),
    ],
)
def test_check_usage_errors_exit_two(
    cli: Callable[..., CommandResult],
    fixture_dir: Path,
    tmp_path: Path,
    rules_text: str,
    extra: tuple[str, ...],
    message: str,
) -> None:
    # Act
    result = cli("check", fixture_dir / CANDIDATE, "--rules", _rules(tmp_path, rules_text), *extra)

    # Assert
    result.assert_exit(2)
    assert message in result.stderr
    assert_no_traceback(result)


def test_check_missing_rules_file_is_an_io_error(
    cli: Callable[..., CommandResult], fixture_dir: Path, tmp_path: Path
) -> None:
    result = cli("check", fixture_dir / CANDIDATE, "--rules", tmp_path / "missing.toml")
    result.assert_exit(3)
    assert_no_traceback(result)


def test_check_enforces_mean_score_rules(
    cli: Callable[..., CommandResult], fixture_dir: Path, tmp_path: Path
) -> None:
    # Arrange: the candidate's mean score is 0.6, the baseline's 0.75 (a drop of 0.15).
    strict = _rules(
        tmp_path, "[thresholds]\nmin_mean_score = 0.7\n[regressions]\nmax_mean_score_drop = 0.1\n"
    )
    loose = tmp_path / "loose.toml"
    loose.write_text(
        "[thresholds]\nmin_mean_score = 0.5\n[regressions]\nmax_mean_score_drop = 0.2\n",
        encoding="utf-8",
    )
    candidate, baseline = (
        fixture_dir / "score_candidate.jsonl",
        fixture_dir / "score_baseline.jsonl",
    )

    # Act
    failed = cli("check", candidate, "--rules", strict, "--baseline", baseline)
    passed = cli("check", candidate, "--rules", loose, "--baseline", baseline)

    # Assert
    failed.assert_exit(5)
    assert "FAIL min_mean_score: mean score is 0.6 (limit 0.7)" in failed.stdout
    assert "FAIL max_mean_score_drop: mean score dropped by 0.15 (limit 0.1)" in failed.stdout
    passed.assert_exit(0)
    assert "check: 2 of 2 rule(s) passed" in passed.stdout
