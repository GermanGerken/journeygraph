"""Unit tests: how a job comparison payload reads in the terminal and in Markdown."""

from __future__ import annotations

import re

import pytest

from journeygraph.reporting.compare_text import render_compare_markdown, render_compare_text


def _metric(name: str, **fields: object) -> dict[str, object]:
    scale = "difference" if name == "reward" else "ratio"
    return {
        "name": name,
        "scale": scale,
        "minimum_tasks": 10 if scale == "difference" else 5,
        "tasks": 12,
        "baseline": 0.5,
        "candidate": 0.6,
        "baseline_missing": 0,
        "candidate_missing": 0,
        "change": 0.1 if scale == "difference" else 1.2,
        "low": -0.2 if scale == "difference" else 1.1,
        "high": 0.4 if scale == "difference" else 1.3,
        "detectable": 0.47 if scale == "difference" else 1.08,
        "p_value": 0.5,
        "adjusted_p_value": 0.5,
        "bias": None if scale == "difference" else "corrected",
        "verdict": "can't tell",
        "reason": None,
        **fields,
    }


_MISSING: dict[str, object] = {"verdict": None, "reason": "missing_values"}


def _side(name: str, **fields: object) -> dict[str, object]:
    return {
        "name": name,
        "agent": "agent-x",
        "agent_versions": ["1.4"],
        "model": "lab/m-1",
        "trajectories": 0,
        "trials": 36,
        "not_counted": {},
        "compared_trials": 36,
        "tasks_with_one_trial": 0,
        **fields,
    }


def _payload(*metrics: dict[str, object], **fields: object) -> dict[str, object]:
    return {
        "compare_schema_version": "1.1",
        "tool_version": "0",
        "reward": {"key": "reward", "binary": True},
        "baseline": _side("old"),
        "candidate": _side("new"),
        "tasks": {"common": 12, "dataset_names": None, "left_out": [], "changed": []},
        "shared_trials": 0,
        "metrics": list(metrics),
        "warnings": [],
        **fields,
    }


def _text(*metrics: dict[str, object], **fields: object) -> str:
    """The rendered text with its line breaks removed, to look for sentences."""

    return " ".join(render_compare_text(_payload(*metrics, **fields)).split())


def test_the_table_gives_each_metric_in_its_unit() -> None:
    # Arrange
    changed = {"verdict": "changed", "adjusted_p_value": 0.001}
    metrics = [
        _metric("reward", baseline=0.53, candidate=0.56, change=0.03, low=-0.31, high=0.36),
        _metric("cost_usd", baseline=0.04567, candidate=1234.5, change=1.324, **changed),
        _metric("agent_seconds", baseline=59.94, candidate=1961.0, change=0.875, **changed),
        _metric("tokens", baseline=9_999.0, candidate=2_345_678.0, change=14.0, **changed),
    ]

    # Act
    text = render_compare_text(_payload(*metrics))

    # Assert
    assert text.splitlines()[:9] == [
        "baseline: old, 36 trials, agent agent-x 1.4, model lab/m-1",
        "candidate: new, 36 trials, agent agent-x 1.4, model lab/m-1",
        "12 common tasks",
        "",
        "             baseline   candidate    change     95% interval   verdict",
        "success          0.53        0.56     +0.03   -0.31 to +0.36   can't tell",
        "cost          $0.0457   $1,234.50      +32%     +10% to +30%   changed: higher",
        "agent time      59.9s      1,961s      -12%     +10% to +30%   changed: shorter",
        "tokens          9,999       2.35M   +1,300%     +10% to +30%   changed: higher",
    ]
    assert text.isascii()


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"verdict": "possible change"}, "possible change: higher"),
        ({"verdict": "changed", "change": 0.8}, "changed: lower"),
        ({"verdict": None, "reason": "few_tasks"}, "no verdict"),
        ({**_MISSING, "baseline_missing": 36, "candidate_missing": 35}, "no verdict"),
        ({**_MISSING, "baseline_missing": 36, "candidate_missing": 36}, "not recorded"),
    ],
)
def test_the_verdict_column_is_short(fields: dict[str, object], expected: str) -> None:
    # Act
    row = render_compare_text(_payload(_metric("cost_usd", **fields))).splitlines()[5]

    # Assert
    assert row.endswith(f"   {expected}")


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({"verdict": None, "reason": "few_tasks"}, "fewer than 5 common tasks"),
        ({"verdict": None, "reason": "zero_values"}, "zero on some tasks"),
        ({**_MISSING, "candidate_missing": 5}, "missing in 5 of 36 candidate trials"),
        (
            {**_MISSING, "baseline_missing": 36, "candidate_missing": 5},
            "not recorded in the baseline and missing in 5 of 36 candidate trials",
        ),
    ],
)
def test_a_note_says_why_there_is_no_verdict(fields: dict[str, object], reason: str) -> None:
    # Act / Assert: one note for the metrics that share a reason.
    assert f"- No verdict for cost: {reason}." in _text(_metric("cost_usd", **fields))
    assert f"- No verdict for cost and tokens: {reason}. -" in _text(
        _metric("cost_usd", **fields), _metric("agent_seconds"), _metric("tokens", **fields)
    )


def test_metrics_with_a_verdict_or_without_any_record_need_no_note() -> None:
    # Arrange
    nowhere = _metric("tokens", **_MISSING, baseline_missing=36, candidate_missing=36)

    # Act / Assert
    assert "No verdict" not in _text(_metric("cost_usd"), nowhere)


def test_the_output_fits_the_terminal_when_no_metric_has_a_verdict() -> None:
    # Arrange: the longest reason.
    gaps = {**_MISSING, "baseline_missing": 36, "candidate_missing": 5}
    metrics = [_metric(name, **gaps) for name in ("reward", "cost_usd", "agent_seconds", "tokens")]

    # Act
    lines = render_compare_text(_payload(*metrics)).splitlines()

    # Assert
    assert max(map(len, lines)) <= 100


def test_a_metric_without_numbers_has_dashes_and_a_zero_change_has_no_sign() -> None:
    # Arrange
    empty = dict.fromkeys(("baseline", "candidate", "change", "low", "high", "detectable"))
    unchanged = {"change": 1.0, "low": 0.9999999, "high": 1.0000001}

    # Act
    text = render_compare_text(
        _payload(
            _metric("reward", change=0.0, low=-0.004, high=0.004),
            _metric("cost_usd", **empty, verdict=None, reason="missing_values"),
            _metric("tokens", **unchanged),
        )
    )

    # Assert
    rows = [line.split() for line in text.splitlines()[5:8]]
    assert rows[0][3:7] == ["0.00", "-0.004", "to", "+0.004"]
    assert rows[1][1:5] == ["-", "-", "-", "-"]
    assert rows[2][3:7] == ["0.0%", "0.0%", "to", "0.0%"]


def test_a_percentage_has_a_decimal_only_below_ten() -> None:
    # Arrange: both ends of the interval round to 10.
    metric = _metric("tokens", change=1.0994, low=0.9004, high=1.0996)

    # Act
    row = render_compare_text(_payload(metric)).splitlines()[5]

    # Assert
    assert row.split()[3:7] == ["+9.9%", "-10%", "to", "+10%"]


def test_trials_that_do_not_count_are_reported_per_side() -> None:
    # Arrange
    broken = _side("new", not_counted={"ApiError": 3, "no reward": 1})
    one = _side("old", not_counted={"ApiError": 1}, trials=1)

    # Act / Assert
    assert "- Every finished trial counts." in _text()
    assert (
        "- Not counted: 4 of 36 candidate trials (ApiError: 3, no reward: 1). Every finished "
        "baseline trial counts." in _text(candidate=broken)
    )
    assert (
        "- Not counted: 1 of 1 baseline trial (ApiError: 1); 4 of 36 candidate trials "
        "(ApiError: 3, no reward: 1). -" in _text(_metric("tokens"), baseline=one, candidate=broken)
    )


def test_tasks_left_out_and_changed_tasks_are_named_up_to_five() -> None:
    # Arrange
    names = [{"source": None, "task": f"t{index}"} for index in range(7)]
    tasks = {"common": 1, "dataset_names": None, "left_out": names, "changed": names[:1]}

    # Act
    text = _text(tasks=tasks)

    # Assert
    assert (
        "Left out: 7 tasks without a trial that counts on both sides (t0, t1, t2, t3, t4, and 2 "
        "more)." in text
    )
    assert "Warning: 1 common task with different content in the two jobs (t0)." in text


def test_tasks_matched_by_name_alone_are_a_warning_with_both_dataset_names() -> None:
    # Arrange
    def tasks(baseline: str | None, candidate: str | None) -> dict[str, object]:
        names = {"baseline": baseline, "candidate": candidate}
        return {"common": 12, "dataset_names": names, "left_out": [], "changed": []}

    # Act / Assert
    assert (
        "Warning: the dataset is called folder in the baseline and is called registry/bench in the "
        "candidate, so tasks were matched by name alone. Check that both jobs ran the same dataset."
    ) in _text(_metric("reward"), tasks=tasks("folder", "registry/bench"))
    assert "the dataset has no name in the baseline and is called folder in the candidate" in _text(
        _metric("reward"), tasks=tasks(None, "folder")
    )
    assert "matched by name" not in _text(_metric("reward"))


def test_an_average_that_disagrees_with_the_typical_task_is_explained() -> None:
    # Arrange: the bill grew by 47%, the typical task's cost by 14% with an interval up to 32%.
    apart = _metric("cost_usd", baseline=1.0, candidate=1.47, change=1.14, low=0.99, high=1.32)
    close = _metric("tokens", baseline=100.0, candidate=120.0)

    # Act / Assert
    text = _text(apart, close)
    assert "the change is that of a typical task (geometric mean)" in text
    assert "The average changed by +47% in cost, unlike the typical task" in text
    assert "unlike the typical task" not in _text(close)
    assert "geometric mean" not in _text(_metric("reward"))


def test_the_size_a_comparison_finds_is_given_for_undecided_metrics_only() -> None:
    # Arrange
    success, cost = _metric("reward"), _metric("cost_usd", verdict="changed")
    time, tokens = _metric("agent_seconds"), _metric("tokens", detectable=1.25)

    # Act / Assert
    assert "finds a change of 47 points in success in 4 of 5 cases." in _text(success, cost)
    assert (
        "finds a change of 47 points in success, 8.0% in agent time, or 25% in tokens in 4 of 5"
        in _text(success, cost, time, tokens)
    )
    assert "4 of 5 cases" not in _text(cost)
    partial = {"key": "reward", "binary": False}
    assert "finds a change of 0.47 in reward in 4 of 5" in _text(success, reward=partial)


def test_no_note_calls_an_undecided_metric_unchanged_or_asks_for_more_runs() -> None:
    # Act
    text = _text(_metric("reward"), _metric("cost_usd")).lower()

    # Assert
    assert "no change" not in text
    assert "plan a larger comparison and run it once" in text


def test_single_runs_are_named_with_what_was_assumed() -> None:
    # Arrange
    assumed, uncorrected = _metric("tokens", bias="assumed"), _metric("tokens", bias="uncorrected")
    single = {"tasks_with_one_trial": 12}

    # Act / Assert
    assert "The candidate ran each task once, so its cost" in _text(
        assumed, candidate=_side("new", **single)
    )
    assert "The baseline ran each task once, so its cost" in _text(
        assumed, baseline=_side("old", **single)
    )
    assert "Each task ran once per side." in _text(uncorrected)
    assert "once" not in _text(_metric("tokens", verdict="changed"))


def test_the_same_trials_a_missing_reward_and_reader_warnings_are_reported() -> None:
    # Arrange
    warning = {"side": "candidate", "code": "c", "message": "2 trial(s) wait", "hint": "resume it"}

    # Act
    text = _text(shared_trials=2, reward={"key": None, "binary": False}, warnings=[warning])

    # Assert
    assert "Warning: 2 trials with the same id in both jobs." in text
    assert "Neither job has a reward, so success is not compared." in text
    assert "Warning: candidate: 2 trial(s) wait. Fix: resume it." in text


def test_names_from_the_files_cannot_control_the_terminal_or_form_markup() -> None:
    # Arrange
    name = "a\x1b[31m|`@team`\n<b>"
    side = _side(name, agent=name, agent_versions=[name], model=name)
    payload = _payload(
        _metric("reward"),
        reward={"key": name, "binary": False},
        candidate=side,
        tasks={
            "common": 1,
            "dataset_names": {"baseline": name, "candidate": "bench"},
            "left_out": [{"source": None, "task": name}],
            "changed": [],
        },
    )

    # Act
    text, markdown = render_compare_text(payload), render_compare_markdown(payload)

    # Assert
    assert "a?[31m|`@team`?<b>" in text
    assert "`a?[31m/'@team'?<b>`" in markdown
    outside_code = re.sub(r"`[^`\n]*`", "", markdown)
    assert not any(part in outside_code for part in ("[31m", "@team", "<b>"))
    assert "\x1b" not in text + markdown


def test_markdown_has_the_same_table_and_notes() -> None:
    # Arrange
    payload = _payload(_metric("reward"), candidate=_side("new", not_counted={"ApiError": 3}))

    # Act
    lines = render_compare_markdown(payload).splitlines()

    # Assert
    assert lines[:9] == [
        "## JourneyGraph compare",
        "",
        "- baseline: `old`, 36 trials, agent `agent-x 1.4`, model `lab/m-1`",
        "- candidate: `new`, 36 trials, agent `agent-x 1.4`, model `lab/m-1`",
        "- 12 common tasks",
        "",
        "|  | baseline | candidate | change | 95% interval | verdict |",
        "| --- | ---: | ---: | ---: | ---: | --- |",
        "| success | 0.50 | 0.60 | +0.10 | -0.20 to +0.40 | can't tell |",
    ]
    assert lines[10] == (
        "- Not counted: 3 of 36 candidate trials (`ApiError`: 3). Every finished baseline trial "
        "counts."
    )
