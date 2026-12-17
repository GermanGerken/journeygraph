"""Static, escaped HTML rendering of a ``journeygraph.diff`` payload."""

from __future__ import annotations

from collections.abc import Mapping
from html import escape
from math import floor, isfinite, log10

from journeygraph.analytics._payload import as_items, as_mapping
from journeygraph.reporting._format import format_percent, render_table
from journeygraph.reporting.serialize import serialize_embedded_analysis


def _points(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "—"
    return f"{value * 100:+.0f} pp"


def _decimal(value: float, sign: bool = False) -> str:
    """Format a number for reading: four significant digits, never exponent notation.

    Whole numbers and values of 1,000 or more are shown to the unit with thousands separators
    (1,020,891 rather than 1.02089e+06); smaller values keep four significant digits (1.275).
    """

    plus = "+" if sign else ""
    if isinstance(value, int) or not isfinite(value) or abs(value) >= 1000:
        return f"{value:{plus},.0f}" if isfinite(value) else str(value)
    if value == 0 or abs(value) >= 1e-4:
        return f"{value:{plus},.4g}"
    places = 3 - floor(log10(abs(value)))
    return f"{value:{plus}.{places}f}".rstrip("0")


def _number(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "—"
    return _decimal(value)


def _relative(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "—"
    return f"{value:+.0%}"


def _size(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return abs(float(value))


def _score_change(delta: object, interval: object) -> str:
    """Format a mean-score change with the bounds of ``interval`` when it has them."""

    if isinstance(delta, bool) or not isinstance(delta, (int, float)):
        return "—"
    bounds = as_mapping(interval)
    low, high = bounds.get("low"), bounds.get("high")
    if isinstance(low, (int, float)) and isinstance(high, (int, float)):
        return f"{delta:+.3f} ({low:+.3f} to {high:+.3f})"
    return f"{delta:+.3f}"


# Below this many paired cohorts the t-interval rests on one degree of freedom or none, which a
# report would otherwise show as confidently as an interval over many pairs.
MIN_RELIABLE_PAIRS = 3


def _paired_label(paired: Mapping[str, object]) -> str:
    """Name a paired interval by its cohort count, and flag one that rests on too few pairs."""

    pairs = paired.get("pairs")
    label = f"paired over {pairs} cohorts"
    if isinstance(pairs, int) and pairs < MIN_RELIABLE_PAIRS:
        label += ", too few to rely on"
    return label


# Below this many traces per cohort on a side, the ratio of per-cohort means is taken over noisy
# one- or two-run means: for a large change the mean of their logs can drift from the log of the
# multi-run ratio (Jensen's inequality). The ratio still leads, since the paired difference of
# unequal costs fails more often, but the report flags it.
MIN_RATIO_RUNS = 3
FEW_RUNS_NOTE = "fewer than 3 traces per cohort, can drift for large changes"


def _median(values: list[int]) -> float:
    ordered = sorted(values)
    middle = len(ordered) // 2
    return (
        float(ordered[middle]) if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2
    )


def _few_runs_per_cohort(cohorts: Mapping[str, object]) -> bool:
    """Whether named cohorts on both sides have fewer than ``MIN_RATIO_RUNS`` traces (median)."""

    sides: tuple[list[int], list[int]] = ([], [])
    for item in as_items(cohorts.get("items")):
        if item.get("status") != "common" or item.get("value") is None:
            continue
        for side, key in zip(sides, ("baseline", "candidate"), strict=True):
            count = as_mapping(item.get(key)).get("trace_count")
            if isinstance(count, int) and not isinstance(count, bool):
                side.append(count)
    return any(side and _median(side) < MIN_RATIO_RUNS for side in sides)


def _score_note(delta: object, paired: Mapping[str, object], welch: Mapping[str, object]) -> str:
    """Describe the mean-score change, leading with the paired interval when one exists.

    When both runs cover the same cohorts, pairing removes the spread between cohorts that the
    unpaired Welch interval counts as noise, so the Welch interval is shown after it, labelled.
    """

    text = _score_change(delta, {})
    low, high = welch.get("low"), welch.get("high")
    welch_text = (
        f"95% Welch interval, unpaired: {low:+.3f} to {high:+.3f}"
        if isinstance(low, (int, float)) and isinstance(high, (int, float))
        else ""
    )
    if paired:
        text += (
            f"; {_paired_label(paired)}: {_score_change(paired.get('mean_difference'), paired)}"
            " (95% paired t-interval)"
        )
        return f"{text}; {welch_text}" if welch_text else text
    return f"{text} ({welch_text})" if welch_text else text


def _metric_change(values: Mapping[str, object], few_runs: bool = False) -> str:
    """Format a metric change with its 95% intervals, the best-calibrated one first.

    With a paired ratio (duration and cost over cohorts on both sides) the ratio leads: the paired
    difference of skewed values such as costs can be too narrow, while the ratio of per-cohort
    means stays calibrated. With ``few_runs`` (fewer than ``MIN_RATIO_RUNS`` traces per cohort)
    the ratio is flagged, because it can drift for large changes. Otherwise the paired difference
    leads, and an unpaired Welch interval is shown only when no paired one exists.
    """

    delta = values.get("delta")
    if isinstance(delta, bool) or not isinstance(delta, (int, float)):
        return "—"
    paired = as_mapping(values.get("paired_interval"))
    welch = as_mapping(values.get("interval"))
    bounds, label = (paired, _paired_label(paired)) if paired else (welch, "Welch, unpaired")
    low, high = bounds.get("low"), bounds.get("high")
    change = (
        f"{_decimal(delta, True)} ({_decimal(low, True)} to {_decimal(high, True)}, {label})"
        if isinstance(low, (int, float)) and isinstance(high, (int, float))
        else _decimal(delta, True)
    )
    ratio = as_mapping(values.get("paired_ratio"))
    middle, ratio_low, ratio_high = ratio.get("ratio"), ratio.get("low"), ratio.get("high")
    if all(isinstance(value, (int, float)) for value in (middle, ratio_low, ratio_high)):
        ratio_bounds = f"{ratio_low:.2f} to {ratio_high:.2f}"
        ratio_label = _paired_label(ratio) + (f", {FEW_RUNS_NOTE}" if few_runs else "")
        ratio_text = f"ratio {middle:.2f} ({ratio_bounds}, {ratio_label})"
        return f"{ratio_text}; change {change}"
    return change


def render_diff_html(diff: Mapping[str, object]) -> str:
    """Render a local comparison report with no executable script or remote dependency."""

    totals = as_mapping(diff.get("totals"))
    base_totals, cand_totals = (
        as_mapping(totals.get("baseline")),
        as_mapping(totals.get("candidate")),
    )
    outcomes = as_mapping(diff.get("outcomes"))
    success = as_mapping(outcomes.get("known_success"))
    interval = as_mapping(success.get("interval"))
    interval_text = (
        f"{_points(interval.get('low'))} to {_points(interval.get('high'))}" if interval else "—"
    )

    change_rows = [
        (change.get("statement", ""), str(change.get("kind", "")).replace("_", " "))
        for change in as_items(diff.get("changes"))
    ]
    outcome_rows = [
        (
            outcome,
            format_percent(as_mapping(values).get("baseline")),
            format_percent(as_mapping(values).get("candidate")),
            _points(as_mapping(values).get("delta")),
        )
        for outcome, values in as_mapping(outcomes.get("rates")).items()
    ]
    categories = sorted(
        as_items(diff.get("categories")),
        key=lambda item: (
            -_size(item.get("trace_share_delta"))
            if item.get("status") == "common"
            else -_size(
                as_mapping(item.get("candidate") or item.get("baseline")).get("trace_share")
            ),
            str(item.get("node_id")),
        ),
    )
    category_rows = [
        (
            item.get("label", ""),
            item.get("status", ""),
            format_percent(as_mapping(item.get("baseline")).get("trace_share")),
            format_percent(as_mapping(item.get("candidate")).get("trace_share")),
            format_percent(as_mapping(item.get("baseline")).get("error_rate")),
            format_percent(as_mapping(item.get("candidate")).get("error_rate")),
            format_percent(as_mapping(item.get("baseline")).get("known_success_rate")),
            format_percent(as_mapping(item.get("candidate")).get("known_success_rate")),
        )
        for item in categories
    ]
    variants = sorted(
        as_items(diff.get("variants")),
        key=lambda item: (-_size(item.get("share_delta")), str(item.get("variant_id"))),
    )[:25]
    variant_rows = [
        (
            item.get("label", ""),
            item.get("status", ""),
            format_percent(item.get("baseline_share")),
            format_percent(item.get("candidate_share")),
            _points(item.get("share_delta")),
        )
        for item in variants
    ]
    few_runs = _few_runs_per_cohort(as_mapping(diff.get("cohorts")))
    metric_rows = [
        (
            name.replace("_", " "),
            _number(as_mapping(values).get("baseline")),
            _number(as_mapping(values).get("candidate")),
            _relative(as_mapping(values).get("relative_delta")),
            _metric_change(as_mapping(values), few_runs),
        )
        for name, values in as_mapping(diff.get("metrics")).items()
        if name != "present_counts"
    ]
    cohort_section = as_mapping(diff.get("cohorts"))
    cohort_rows = [
        (
            "(missing)" if item.get("value") is None else str(item.get("value")),
            item.get("status", ""),
            _number(as_mapping(item.get("baseline")).get("trace_count")),
            _number(as_mapping(item.get("candidate")).get("trace_count")),
            format_percent(as_mapping(item.get("baseline")).get("known_success_rate")),
            format_percent(as_mapping(item.get("candidate")).get("known_success_rate")),
            _number(as_mapping(item.get("baseline")).get("mean_score")),
            _number(as_mapping(item.get("candidate")).get("mean_score")),
            _score_change(item.get("mean_score_delta"), item.get("mean_score_interval")),
            _number(as_mapping(item.get("baseline")).get("mean_events_per_trace")),
            _number(as_mapping(item.get("candidate")).get("mean_events_per_trace")),
            _number(as_mapping(item.get("baseline")).get("mean_cost_per_trace")),
            _number(as_mapping(item.get("candidate")).get("mean_cost_per_trace")),
            _relative(item.get("mean_cost_per_trace_relative_delta")),
        )
        for item in as_items(cohort_section.get("items"))
    ]
    cohort_key = cohort_section.get("key")
    cohort_note = (
        f"Traces grouped by metadata <code>{escape(str(cohort_key))}</code>."
        if cohort_key is not None
        else "No cohort key was set."
    )
    mean_score = as_mapping(as_mapping(diff.get("metrics")).get("mean_score"))
    score_interval = as_mapping(mean_score.get("interval"))
    paired = as_mapping(mean_score.get("paired_interval"))
    score_note = (
        '<p class="note">Change in mean score: '
        + escape(_score_note(mean_score.get("delta"), paired, score_interval))
        + ".</p>"
        if isinstance(mean_score.get("delta"), (int, float))
        else ""
    )
    cards = "".join(
        f'<article class="card"><span>{escape(label)}</span><strong>{escape(value)}</strong></article>'
        for label, value in (
            ("Baseline traces", str(base_totals.get("traces", 0))),
            ("Candidate traces", str(cand_totals.get("traces", 0))),
            ("Baseline success", format_percent(success.get("baseline"))),
            ("Candidate success", format_percent(success.get("candidate"))),
            ("Change", _points(success.get("delta"))),
            *(
                (
                    ("Baseline mean score", _number(mean_score.get("baseline"))),
                    ("Candidate mean score", _number(mean_score.get("candidate"))),
                )
                if mean_score.get("baseline") is not None or mean_score.get("candidate") is not None
                else ()
            ),
        )
    )
    embedded = serialize_embedded_analysis(diff)
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:">
  <title>JourneyGraph comparison report</title>
  <style>
    :root {{ color-scheme: light; --ink:#18213a; --muted:#59647d; --line:#dce1ed; --paper:#fff; --wash:#f3f5fa; }}
    * {{ box-sizing:border-box; }} body {{ margin:0; background:var(--wash); color:var(--ink); font:15px/1.5 system-ui,-apple-system,sans-serif; }}
    main {{ width:min(1180px,calc(100% - 32px)); margin:32px auto 72px; }} header {{ padding:34px; border-radius:24px; background:#17254c; color:#fff; }}
    h1 {{ margin:0 0 8px; font-size:clamp(2rem,5vw,3.2rem); letter-spacing:-.04em; }} h2 {{ margin:0 0 18px; font-size:1.4rem; }}
    header p {{ max-width:780px; margin:0; color:#d9e2ff; }} section {{ margin-top:24px; padding:26px; border:1px solid var(--line); border-radius:20px; background:var(--paper); }}
    .cards {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(130px,1fr)); gap:12px; margin-top:22px; }} .card {{ padding:16px; border-radius:14px; background:#f7f8fc; color:var(--ink); }}
    .card span {{ display:block; color:var(--muted); font-size:.8rem; text-transform:uppercase; letter-spacing:.08em; }} .card strong {{ display:block; margin-top:4px; font-size:1.5rem; }}
    .table-wrap {{ overflow:auto; }} table {{ width:100%; border-collapse:collapse; }} th,td {{ padding:10px 12px; border-bottom:1px solid var(--line); text-align:left; vertical-align:top; }}
    th {{ color:var(--muted); font-size:.78rem; text-transform:uppercase; letter-spacing:.05em; }} td:first-child {{ max-width:620px; overflow-wrap:anywhere; }}
    .empty,.note {{ color:var(--muted); }} footer {{ margin-top:28px; color:var(--muted); }}
  </style>
</head>
<body>
<main>
  <header><h1>JourneyGraph comparison</h1><p>Observed differences between a baseline and a candidate export. Differences between two samples are descriptive; they do not establish what caused them.</p><div class="cards">{cards}</div></header>
  <section id="changes"><h2>Notable changes</h2><p class="note">Change in success among known outcomes: {escape(_points(success.get("delta")))} (95% Newcombe interval {escape(interval_text)}).</p>{score_note}{render_table(("Change", "Kind"), change_rows, "No change met the thresholds and minimum support.")}</section>
  <section id="outcomes"><h2>Outcomes</h2>{render_table(("Outcome", "Baseline", "Candidate", "Change"), outcome_rows, "No outcomes available.")}</section>
  <section id="categories"><h2>Operation categories</h2>{render_table(("Category", "Status", "Baseline traces", "Candidate traces", "Baseline errors", "Candidate errors", "Baseline success", "Candidate success"), category_rows, "No categories available.")}</section>
  <section id="variants"><h2>Path variants</h2>{render_table(("Variant", "Status", "Baseline share", "Candidate share", "Change"), variant_rows, "No path variants available.")}</section>
  <section id="cohorts"><h2>Cohorts</h2><p class="note">{cohort_note}</p>{render_table(("Value", "Status", "Baseline traces", "Candidate traces", "Baseline success", "Candidate success", "Baseline mean score", "Candidate mean score", "Score change (95% interval)", "Baseline events per trace", "Candidate events per trace", "Baseline cost per trace", "Candidate cost per trace", "Cost change"), cohort_rows, "No cohorts available.")}</section>
  <section id="metrics"><h2>Metrics</h2><p class="note">Trace wall ms is the time from the first event start to the last event end of a trace; trace work ms is the summed self time of its events (an event's duration minus the time its child events run inside it), which counts parallel events each time. Paired intervals over fewer than 3 cohorts are flagged: they rest on one degree of freedom. Duration p50 and p95 are over events. Changes show 95% intervals. For duration and cost over cohorts on both sides, the ratio of per-cohort means comes first: the paired difference of very unequal costs can be too narrow. With fewer than 3 traces per cohort (median) the ratio is flagged: a ratio of one- or two-run means can drift from the ratio over many runs when the change is large. Otherwise the interval is paired over cohorts on both sides when available, else an unpaired Welch interval, which counts the spread between tasks as noise.</p>{render_table(("Metric", "Baseline", "Candidate", "Relative change", "Change (95% interval)"), metric_rows, "No metrics available.")}</section>
  <script type="application/json" id="journeygraph-diff">{embedded}</script>
  <footer>Generated locally by JourneyGraph. No trace data was transmitted.</footer>
</main>
</body>
</html>
"""
