"""Self-contained, escaped HTML analytical report."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from html import escape

from journeygraph.analytics.findings import LOW_SUPPORT_THRESHOLD
from journeygraph.reporting.serialize import serialize_embedded_analysis
from journeygraph.reporting.svg import render_svg


def _mapping_list(report: Mapping[str, object], key: str) -> list[Mapping[str, object]]:
    value = report.get(key, [])
    if not isinstance(value, Sequence):
        return []
    return [item for item in value if isinstance(item, Mapping)]


def _value(value: object) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:,.6g}"
    return str(value)


def _cell(value: object) -> str:
    return escape(_value(value), quote=True)


def _path_label(item: Mapping[str, object]) -> str:
    labels = item.get("labels", [])
    if isinstance(labels, Sequence) and not isinstance(labels, (str, bytes)):
        return " → ".join(str(label) for label in labels)
    return str(labels)


def _sort_number(value: object) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return 0.0


def _mean_score(section: Mapping[str, object]) -> str:
    """Format the mean per-trace score of an analysis or cohort, or a dash without scores."""

    scores = section.get("scores")
    mean = scores.get("mean") if isinstance(scores, Mapping) else None
    if isinstance(mean, bool) or not isinstance(mean, (int, float)):
        return "—"
    return f"{mean:.3f}"


def _table(headers: Sequence[str], rows: Sequence[Sequence[object]], empty: str) -> str:
    if not rows:
        return f'<p class="empty">{escape(empty)}</p>'
    head = "".join(f'<th scope="col">{escape(header)}</th>' for header in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{_cell(cell)}</td>" for cell in row) + "</tr>" for row in rows
    )
    return f'<div class="table-wrap"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _mapping(value: object) -> Mapping[str, object]:
    return value if isinstance(value, Mapping) else {}


def _count(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value


def _percent(value: object) -> str:
    """Format a rate as a whole percent that never rounds a partial rate to 0% or 100%."""

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "—"
    if 0 < value < 0.01:
        return "<1%"
    if 0.99 < value < 1:
        return ">99%"
    return f"{value:.0%}"


def _interval(value: object) -> str:
    interval = _mapping(value)
    if not interval:
        return "—"
    return f"{_percent(interval.get('low'))} to {_percent(interval.get('high'))}"


def _finding_section(report: Mapping[str, object]) -> str:
    findings = _mapping(report.get("findings"))
    min_support = _count(_mapping(findings.get("config")).get("min_support"))
    items = _mapping_list(findings, "items")
    rows = [
        (
            item.get("statement", ""),
            str(item.get("kind", "")).replace("_", " "),
            item.get("support", 0),
            _percent(item.get("baseline")) if item.get("baseline") is not None else "—",
            _interval(item.get("interval")),
            "low" if item.get("support_level") == "low" else "normal",
        )
        for item in items
    ]
    empty = (
        f"No observation met the minimum support of {min_support} trace(s) or event(s)."
        if min_support
        else "No findings are available in this analysis."
    )
    table = _table(
        ("Observation", "Kind", "Support", "Baseline", "95% interval", "Support level"),
        rows,
        empty,
    )
    return (
        '<section id="findings"><h2>Key findings</h2><p class="note">Ranked, reproducible '
        "observations computed from the fields in analysis.json. They describe associations "
        "and concentrations; they do not establish causes. Low support means fewer than "
        f"{LOW_SUPPORT_THRESHOLD} traces or events in a compared group.</p>{table}</section>"
    )


_OUTCOME_ORDER = ("success", "failure", "handoff", "dropoff", "unknown")


def _outcome_counts(value: object) -> Mapping[str, object]:
    """Return outcome counts given either the counts or an object with a ``counts`` field."""

    outcomes = _mapping(value)
    nested = outcomes.get("counts")
    return _mapping(nested) if isinstance(nested, Mapping) else outcomes


def _success_of_known(counts: Mapping[str, object]) -> str:
    """Format success among traces with a known outcome, as in "2 of 3 (67%)"."""

    known = sum(_count(count) for outcome, count in counts.items() if outcome != "unknown")
    success = _count(counts.get("success"))
    return f"{success} of {known} ({_percent(success / known)})" if known else "—"


def _outcome_text(counts: Mapping[str, object]) -> str:
    """List the non-zero outcome counts in the standard order, as in "success 2 · unknown 1"."""

    names = [name for name in _OUTCOME_ORDER if _count(counts.get(name))]
    names += sorted(
        str(name) for name in counts if name not in _OUTCOME_ORDER and _count(counts.get(name))
    )
    return " · ".join(f"{name} {_count(counts.get(name))}" for name in names) or "—"


def _known_success(item: Mapping[str, object]) -> tuple[str, int]:
    counts = _outcome_counts(item.get("trace_outcomes"))
    return _success_of_known(counts), _count(counts.get("unknown"))


def _variant_label(variant: Mapping[str, object]) -> str:
    parts: list[str] = []
    for step in _mapping_list(variant, "steps"):
        labels = step.get("labels", [])
        names = (
            [str(label) for label in labels]
            if isinstance(labels, Sequence) and not isinstance(labels, (str, bytes))
            else [str(labels)]
        )
        text = " → ".join(names)
        if step.get("repeated") is True:
            text = f"({text})+" if len(names) > 1 else f"{text}+"
        parts.append(text)
    return " → ".join(parts)


def _variant_rows(report: Mapping[str, object]) -> list[tuple[object, ...]]:
    variants = sorted(
        _mapping_list(report, "path_variants"),
        key=lambda item: (-_sort_number(item.get("trace_count", 0)), str(item.get("variant_id"))),
    )[:20]
    rows: list[tuple[object, ...]] = []
    for variant in variants:
        success, unknown = _known_success(variant)
        rows.append(
            (
                _variant_label(variant),
                variant.get("trace_count", 0),
                variant.get("path_count", 0),
                success,
                unknown,
            )
        )
    return rows


def _pattern_rows(report: Mapping[str, object]) -> list[tuple[object, ...]]:
    patterns = sorted(
        _mapping_list(report, "sequence_patterns"),
        key=lambda item: (
            -_sort_number(item.get("trace_count", 0)),
            -_sort_number(item.get("length", 0)),
            str(item.get("pattern_id")),
        ),
    )
    rows: list[tuple[object, ...]] = []
    for pattern in patterns:
        success, unknown = _known_success(pattern)
        rows.append((_path_label(pattern), pattern.get("trace_count", 0), success, unknown))
    return rows


def _filter_note(report: Mapping[str, object]) -> str:
    filters = _mapping(report.get("filters"))
    parts: list[str] = []
    outcomes = filters.get("outcomes")
    if isinstance(outcomes, Sequence) and not isinstance(outcomes, (str, bytes)) and outcomes:
        parts.append("outcomes " + ", ".join(str(outcome) for outcome in outcomes))
    if filters.get("since"):
        parts.append(f"first event at or after {filters['since']}")
    if filters.get("until"):
        parts.append(f"first event before {filters['until']}")
    if not parts:
        return ""
    retained = _count(filters.get("retained_trace_count"))
    total = _count(filters.get("input_trace_count"))
    text = f"Filtered to {'; '.join(parts)}: {retained} of {total} accepted trace(s) analyzed."
    return f'<p class="filter">{escape(text)}</p>'


def _category_rows(nodes: Sequence[Mapping[str, object]]) -> list[tuple[object, ...]]:
    rows: list[tuple[object, ...]] = []
    ordered = sorted(
        nodes, key=lambda node: (-_sort_number(node.get("trace_count", 0)), str(node.get("id")))
    )
    for node in ordered:
        metrics = _mapping(node.get("metrics"))
        duration = _mapping(metrics.get("duration_ms"))
        cost = _mapping(metrics.get("cost_usd"))
        success_text, unknown = _known_success(node)
        events = _count(node.get("event_count"))
        errors = _count(node.get("error_event_count"))
        rows.append(
            (
                node.get("label", node.get("id", "")),
                node.get("trace_count", 0),
                events,
                f"{errors} ({_percent(errors / events)})" if events else "—",
                duration.get("p50"),
                duration.get("p95"),
                cost.get("sum") if _count(cost.get("count")) else None,
                success_text,
                unknown,
            )
        )
    return rows


def render_html(report: Mapping[str, object]) -> str:
    """Render a local report with no executable script or remote dependency."""

    totals = report.get("totals", {})
    total_values = totals if isinstance(totals, Mapping) else {}
    outcomes = report.get("outcomes", {})
    outcome_values = outcomes.get("counts", outcomes) if isinstance(outcomes, Mapping) else {}
    if not isinstance(outcome_values, Mapping):
        outcome_values = {}
    paths = _mapping_list(report, "paths")
    transitions = _mapping_list(report, "transitions")
    retries = _mapping_list(report, "retries")
    loops = _mapping_list(report, "loops")
    failures = _mapping_list(report, "failure_points")
    dropoffs = _mapping_list(report, "dropoff_points")
    cohort_container = report.get("cohorts", {})
    cohort_items = (
        cohort_container.get("items", []) if isinstance(cohort_container, Mapping) else []
    )
    cohorts = (
        [item for item in cohort_items if isinstance(item, Mapping)]
        if isinstance(cohort_items, Sequence)
        else []
    )
    warnings = _mapping_list(report, "warnings")
    metrics = report.get("metrics", {})
    metric_values = metrics if isinstance(metrics, Mapping) else {}

    cards = "".join(
        f'<article class="card"><span>{escape(label)}</span><strong>{_cell(value)}</strong></article>'
        for label, value in (
            ("Traces", total_values.get("traces", 0)),
            ("Events", total_values.get("events", 0)),
            ("Success", outcome_values.get("success", 0)),
            ("Failure", outcome_values.get("failure", 0)),
            ("Handoff", outcome_values.get("handoff", 0)),
            ("Drop-off", outcome_values.get("dropoff", 0)),
            ("Unknown", outcome_values.get("unknown", 0)),
            *((("Mean score", _mean_score(report)),) if _mean_score(report) != "—" else ()),
        )
    )
    frequent_paths = sorted(
        paths,
        key=lambda path: (-_sort_number(path.get("count", 0)), str(path.get("path_id", ""))),
    )[:20]
    frequent_transitions = sorted(
        transitions,
        key=lambda transition: (
            -_sort_number(transition.get("weight", 0)),
            str(transition.get("source", "")),
            str(transition.get("target", "")),
        ),
    )[:30]
    path_rows = [
        (
            _path_label(path),
            path.get("count", 0),
            _success_of_known(_outcome_counts(path.get("outcomes"))),
            _outcome_text(_outcome_counts(path.get("outcomes"))),
        )
        for path in frequent_paths
    ]
    transition_rows = [
        (
            transition.get("source_label", transition.get("source", "")),
            transition.get("target_label", transition.get("target", "")),
            transition.get("weight", 0),
            transition.get("trace_count", 0),
        )
        for transition in frequent_transitions
    ]
    retry_rows = [
        (
            retry.get("label", _path_label(retry)),
            retry.get("count", retry.get("occurrence_count", 0)),
            retry.get("trace_count", 0),
        )
        for retry in retries
    ]
    loop_rows = [
        (
            _path_label(loop),
            loop.get("count", loop.get("occurrence_count", 0)),
            loop.get("trace_count", 0),
        )
        for loop in loops
    ]
    point_rows = [
        (
            point.get("label", point.get("node_id", point.get("id", ""))),
            point.get("error_event_count", 0),
            point.get("terminal_failure_count", 0),
            point.get("trace_count", 0),
        )
        for point in failures
    ]
    dropoff_rows = [
        (
            point.get("label", point.get("node_id", point.get("id", ""))),
            point.get("count", point.get("trace_count", 0)),
        )
        for point in dropoffs
    ]
    cohort_rows = [
        (
            cohort.get("value", cohort.get("cohort", "")),
            cohort.get("trace_count", cohort.get("traces", cohort.get("count", 0))),
            _success_of_known(_outcome_counts(cohort.get("outcomes"))),
            _mean_score(cohort),
            _outcome_text(_outcome_counts(cohort.get("outcomes"))),
        )
        for cohort in cohorts
    ]
    warning_rows = [
        (
            warning.get("code", ""),
            warning.get("location", ""),
            warning.get("message", ""),
            warning.get("hint", ""),
        )
        for warning in warnings
    ]
    metric_rows: list[tuple[object, ...]] = []
    for metric_name, summary in sorted(metric_values.items()):
        if isinstance(summary, Mapping):
            metric_rows.append(
                (
                    metric_name,
                    summary.get("count", 0),
                    summary.get("missing_count", summary.get("missing", 0)),
                    summary.get("sum", summary.get("total", "—")),
                    summary.get("mean", "—"),
                    summary.get("p95", "—"),
                )
            )

    category_rows = _category_rows(_mapping_list(report, "nodes"))
    variant_rows = _variant_rows(report)
    pattern_rows = _pattern_rows(report)
    filter_note = _filter_note(report)
    findings_section = _finding_section(report)
    embedded = serialize_embedded_analysis(report)
    svg = render_svg(report)
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:">
  <title>JourneyGraph analysis report</title>
  <style>
    :root {{ color-scheme: light; --ink:#18213a; --muted:#59647d; --line:#dce1ed; --accent:#3256a8; --paper:#fff; --wash:#f3f5fa; }}
    * {{ box-sizing:border-box; }} body {{ margin:0; background:var(--wash); color:var(--ink); font:15px/1.5 system-ui,-apple-system,sans-serif; }}
    main {{ width:min(1180px,calc(100% - 32px)); margin:32px auto 72px; }} header {{ padding:34px; border-radius:24px; background:#17254c; color:#fff; }}
    h1 {{ margin:0 0 8px; font-size:clamp(2rem,5vw,3.6rem); letter-spacing:-.04em; }} h2 {{ margin:0 0 18px; font-size:1.4rem; }}
    header p {{ max-width:780px; margin:0; color:#d9e2ff; }} section {{ margin-top:24px; padding:26px; border:1px solid var(--line); border-radius:20px; background:var(--paper); }}
    .cards {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(130px,1fr)); gap:12px; margin-top:22px; }} .card {{ padding:16px; border-radius:14px; background:#f7f8fc; }}
    .card span {{ display:block; color:var(--muted); font-size:.8rem; text-transform:uppercase; letter-spacing:.08em; }} .card strong {{ display:block; margin-top:4px; font-size:1.7rem; }}
    .graph {{ overflow:auto; }} .graph svg {{ display:block; width:100%; height:auto; min-width:760px; }} .table-wrap {{ overflow:auto; }}
    table {{ width:100%; border-collapse:collapse; }} th,td {{ padding:10px 12px; border-bottom:1px solid var(--line); text-align:left; vertical-align:top; }} th {{ color:var(--muted); font-size:.78rem; text-transform:uppercase; letter-spacing:.05em; }}
    td:first-child {{ max-width:620px; overflow-wrap:anywhere; }} .grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(360px,1fr)); gap:24px; }} .grid section {{ margin:0; }}
    .empty,.note {{ color:var(--muted); }} .filter {{ margin:12px 0 0; color:#ffe7a8; }} code {{ padding:.1rem .35rem; border-radius:5px; background:#edf0f7; }} footer {{ margin-top:28px; color:var(--muted); }}
  </style>
</head>
<body>
<main>
  <header><h1>JourneyGraph</h1><p>Cross-trace analysis of chronological paths, adjacency transitions, adjacent repetitions, return sequences, error events, and explicit outcomes. Associations shown here are descriptive and do not establish causation.</p>{filter_note}<div class="cards">{cards}</div></header>
  {findings_section}
  <section id="graph"><h2>Aggregate chronological-adjacency graph</h2><p class="note">Categories flow left to right. Edge width represents observed chronological adjacency; category color shows the error-event rate and edge color shows success among traces with a known outcome. For OTLP spans, adjacency does not establish parent-aware control flow.</p><div class="graph">{svg}</div></section>
  <section id="categories"><h2>Operation categories</h2>{_table(("Category", "Traces", "Events", "Error events", "P50 ms", "P95 ms", "Cost", "Success of known outcomes", "Unknown outcomes"), category_rows, "No operation categories available.")}</section>
  <section id="variants"><h2>Path variants</h2><p class="note">Traces are grouped after collapsing consecutive repeated blocks of up to four categories; <code>X+</code> and <code>(X → Y)+</code> mark repetition. Each variant lists the exact paths it merges in analysis.json.</p>{_table(("Variant", "Traces", "Exact paths", "Success of known outcomes", "Unknown outcomes"), variant_rows, "No path variants available.")}</section>
  <section id="sequences"><h2>Recurring sequences</h2><p class="note">Contiguous sequences of two or three categories (after merging adjacent repetitions) that appear in at least the minimum-support number of traces.</p>{_table(("Sequence", "Traces", "Success of known outcomes", "Unknown outcomes"), pattern_rows, "No sequence met the minimum support.")}</section>
  <section id="paths"><h2>Chronological paths</h2>{_table(("Path", "Traces", "Success of known outcomes", "Outcomes"), path_rows, "No paths available.")}</section>
  <section id="transitions"><h2>Chronological adjacency transitions</h2>{_table(("From", "To", "Weight", "Traces"), transition_rows, "No transitions available.")}</section>
  <div class="grid">
    <section id="retries"><h2>Adjacent repetitions</h2>{_table(("Category", "Occurrences", "Traces"), retry_rows, "No adjacent repetitions detected.")}</section>
    <section id="loops"><h2>Return sequences</h2>{_table(("Return sequence", "Occurrences", "Traces"), loop_rows, "No return sequences detected.")}</section>
    <section id="failures"><h2>Error and explicit-failure points</h2>{_table(("Category", "Error events", "Terminal failures", "Traces"), point_rows, "No error or explicit-failure points detected.")}</section>
    <section id="dropoffs"><h2>Drop-off points</h2>{_table(("Category", "Traces"), dropoff_rows, "No drop-off points detected.")}</section>
  </div>
  <section id="cohorts"><h2>Cohorts</h2>{_table(("Value", "Traces", "Success of known outcomes", "Mean score", "Outcomes"), cohort_rows, "No retained cohort values available.")}</section>
  <section id="metrics"><h2>Metrics</h2>{_table(("Metric", "Present", "Missing", "Total", "Mean", "P95"), metric_rows, "No metric summaries available.")}</section>
  <section id="quality"><h2>Data-quality and privacy warnings</h2>{_table(("Code", "Location", "Observation", "Correction"), warning_rows, "No warnings.")}</section>
  <section id="privacy"><h2>Privacy and sharing</h2><p>JourneyGraph excludes unknown and sensitive metadata by policy, but retained labels, identifiers, timestamps, cohorts, and rare paths may still be sensitive. Inspect this local file before sharing it. Redaction is not anonymization.</p></section>
  <script type="application/json" id="journeygraph-data">{embedded}</script>
  <footer>Generated locally by JourneyGraph {escape(str(report.get("tool_version", "0.1.0")))}. No trace data was transmitted.</footer>
</main>
</body>
</html>
"""
