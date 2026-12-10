"""Pure deterministic analytics over normalized JourneyGraph datasets."""

from __future__ import annotations

import hashlib
import json
import statistics
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from itertools import pairwise

from journeygraph.graph import AggregateGraph, build_graph, stable_node_id, stable_path_id

from ._adapters import (
    DatasetLike,
    EventLike,
    TraceLike,
    issue_payload,
    issue_sort_key,
    json_number,
    json_scalar,
    scalar_identity,
    text,
)
from .findings import DEFAULT_MIN_SUPPORT, build_findings
from .metrics import summarize_metric
from .variants import path_variants, sequence_patterns

ANALYSIS_SCHEMA_VERSION = "1.5"
_STANDARD_OUTCOMES = ("success", "failure", "handoff", "dropoff", "unknown")


@dataclass(frozen=True, slots=True)
class _TraceView:
    trace: TraceLike
    events: tuple[EventLike, ...]
    node_ids: tuple[str, ...]
    labels: tuple[str, ...]
    outcome: str
    outcome_source: str
    path_id: str
    score: Decimal | None = None


def _rate(numerator: int, denominator: int) -> float:
    return 0.0 if denominator == 0 else round(numerator / denominator, 12)


def _ordered_outcomes(counter: Mapping[str, int]) -> tuple[str, ...]:
    extras = sorted(set(counter) - set(_STANDARD_OUTCOMES))
    return (*_STANDARD_OUTCOMES, *extras)


def _outcome_counts(counter: Mapping[str, int]) -> dict[str, int]:
    return {outcome: counter.get(outcome, 0) for outcome in _ordered_outcomes(counter)}


def _outcome_rates(counter: Mapping[str, int], denominator: int) -> dict[str, float]:
    return {
        outcome: _rate(counter.get(outcome, 0), denominator)
        for outcome in _ordered_outcomes(counter)
    }


def _outcome_payload(counter: Mapping[str, int], denominator: int) -> dict[str, object]:
    return {
        "counts": _outcome_counts(counter),
        "rates": _outcome_rates(counter, denominator),
    }


def _trace_score(events: Sequence[EventLike]) -> Decimal | None:
    """Return the last score supplied in a trace, as outcomes use the last explicit value."""

    scores = [event.score for event in events if event.score is not None]
    return scores[-1] if scores else None


def _summary_with_std(values: Iterable[Decimal | None]) -> dict[str, object]:
    """Summarize one value per trace, adding ``std`` (sample standard deviation).

    ``std`` is ``null`` below two present values; with ``mean`` and ``count`` it lets a stored
    ``analysis.json`` be compared with an interval.
    """

    observations = list(values)
    summary = summarize_metric(observations)
    present = [value for value in observations if value is not None]
    summary["std"] = json_number(statistics.stdev(present)) if len(present) >= 2 else None
    return summary


def _scores(views: Sequence[_TraceView]) -> dict[str, object]:
    """Summarize per-trace evaluation scores; traces without a score count as missing."""

    return _summary_with_std(view.score for view in views)


_NS_PER_MS = Decimal(1_000_000)


def _wall_ms(events: Sequence[EventLike]) -> Decimal | None:
    """Return the wall time of a trace: latest event end minus earliest event start.

    An event ends at its start plus ``duration_ms``. Overlapping events (parallel tool calls)
    count once, unlike the summed duration.
    """

    if not events:
        return None
    spans = [_span(event) for event in events]
    return (max(end for _, end in spans) - min(start for start, _ in spans)) / _NS_PER_MS


def _span(event: EventLike) -> tuple[Decimal, Decimal]:
    start = Decimal(event.sort_key[0])
    return start, start + event.duration_ms * _NS_PER_MS


def _covered(intervals: Iterable[tuple[Decimal, Decimal]]) -> Decimal:
    """Return the total length of the union of ``intervals``."""

    total, reach = Decimal(0), None
    for start, end in sorted(intervals):
        if reach is None or start > reach:
            total += end - start
            reach = end
        elif end > reach:
            total += end - reach
            reach = end
    return total


def _work_ms(events: Sequence[EventLike]) -> Decimal | None:
    """Return the work done in a trace: the summed self time of its events.

    An event's self time is its duration minus the time its child events (those naming it as
    ``parent_step_id``) run inside it. A span that wraps its tool spans, as in OpenTelemetry
    traces, therefore counts once; a parent that only precedes its children, as a planning
    step often does, keeps its whole duration. Parallel events each count, so work can exceed
    wall time.
    """

    if not events:
        return None
    children: dict[str, list[EventLike]] = defaultdict(list)
    for event in events:
        if event.parent_step_id is not None:
            children[event.parent_step_id].append(event)
    total = Decimal(0)
    for event in events:
        start, end = _span(event)
        inside = (
            (max(child_start, start), min(child_end, end))
            for child_start, child_end in map(_span, children.get(event.step_id, ()))
            if child_start < end and child_end > start
        )
        total += max(Decimal(0), end - start - _covered(inside))
    return total / _NS_PER_MS


def _trace_cost(events: Sequence[EventLike]) -> Decimal | None:
    costs = [event.cost_usd for event in events if event.cost_usd is not None]
    return sum(costs, Decimal(0)) if costs else None


def _trace_metrics(views: Sequence[_TraceView]) -> dict[str, object]:
    """Summarize one value per trace: wall time, summed event duration, and cost."""

    return {
        "scope": "traces",
        "wall_ms": _summary_with_std(_wall_ms(view.events) for view in views),
        "work_ms": _summary_with_std(_work_ms(view.events) for view in views),
        "cost_usd": _summary_with_std(_trace_cost(view.events) for view in views),
    }


def _trace_views(dataset: DatasetLike) -> tuple[_TraceView, ...]:
    views: list[_TraceView] = []
    for trace in dataset.traces:
        events = tuple(trace.events)
        node_ids = tuple(stable_node_id(event.operation_type, event.component) for event in events)
        labels = tuple(f"{text(event.operation_type)}:{text(event.component)}" for event in events)
        views.append(
            _TraceView(
                trace=trace,
                events=events,
                node_ids=node_ids,
                labels=labels,
                outcome=text(trace.outcome),
                outcome_source=text(trace.outcome_source),
                path_id=stable_path_id(node_ids),
                score=_trace_score(events),
            )
        )
    return tuple(views)


def _point_payload(counts: Mapping[str, int], labels: Mapping[str, str]) -> list[dict[str, object]]:
    return [
        {"node_id": node_id, "label": labels[node_id], "count": counts[node_id]}
        for node_id in sorted(counts)
    ]


def _paths(views: Sequence[_TraceView]) -> list[dict[str, object]]:
    grouped: dict[str, list[_TraceView]] = defaultdict(list)
    for view in views:
        grouped[view.path_id].append(view)

    result: list[dict[str, object]] = []
    for path_id in sorted(grouped):
        path_views = grouped[path_id]
        first = path_views[0]
        outcomes = Counter(view.outcome for view in path_views)
        success_count = outcomes.get("success", 0)
        result.append(
            {
                "path_id": path_id,
                "node_ids": list(first.node_ids),
                "labels": list(first.labels),
                "count": len(path_views),
                "rate": _rate(len(path_views), len(views)),
                "outcomes": _outcome_counts(outcomes),
                "outcome_rates": _outcome_rates(outcomes, len(path_views)),
                "success_count": success_count,
                "non_success_count": len(path_views) - success_count,
                "success_rate": _rate(success_count, len(path_views)),
            }
        )
    return result


def _retries(views: Sequence[_TraceView]) -> list[dict[str, object]]:
    occurrences: Counter[str] = Counter()
    traces: dict[str, set[str]] = defaultdict(set)
    labels: dict[str, str] = {}
    for view in views:
        labels.update(zip(view.node_ids, view.labels, strict=True))
        seen: set[str] = set()
        for previous, current in pairwise(view.node_ids):
            if previous == current:
                occurrences[current] += 1
                seen.add(current)
        for node_id in seen:
            traces[node_id].add(view.trace.trace_id)
    return [
        {
            "node_id": node_id,
            "label": labels[node_id],
            "node_ids": [node_id],
            "labels": [labels[node_id]],
            "count": occurrences[node_id],
            "trace_count": len(traces[node_id]),
        }
        for node_id in sorted(occurrences)
    ]


def _sequence_digest(namespace: str, sequence: Iterable[str]) -> str:
    encoded = json.dumps([namespace, *sequence], ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()


def _loops(views: Sequence[_TraceView]) -> list[dict[str, object]]:
    """Count minimal non-adjacent returns to an exact event category.

    The most recent earlier visit starts the exact loop sequence.  An adjacent repeat is a
    retry and is intentionally excluded from loops, keeping the two measures distinct.
    """

    occurrences: Counter[tuple[str, ...]] = Counter()
    traces: dict[tuple[str, ...], set[str]] = defaultdict(set)
    labels: dict[str, str] = {}
    for view in views:
        labels.update(zip(view.node_ids, view.labels, strict=True))
        last_index: dict[str, int] = {}
        for index, node_id in enumerate(view.node_ids):
            previous_index = last_index.get(node_id)
            if previous_index is not None and index - previous_index > 1:
                sequence = tuple(view.node_ids[previous_index : index + 1])
                occurrences[sequence] += 1
                traces[sequence].add(view.trace.trace_id)
            last_index[node_id] = index

    payloads = [
        {
            "loop_id": _sequence_digest("journeygraph.loop/v1", sequence),
            "node_ids": list(sequence),
            "labels": [labels[node_id] for node_id in sequence],
            "count": occurrences[sequence],
            "trace_count": len(traces[sequence]),
        }
        for sequence in occurrences
    ]
    return sorted(payloads, key=lambda payload: str(payload["loop_id"]))


def _failure_points(
    views: Sequence[_TraceView], labels: Mapping[str, str]
) -> list[dict[str, object]]:
    occurrences: Counter[str] = Counter()
    error_events: Counter[str] = Counter()
    terminal_failures: Counter[str] = Counter()
    traces: dict[str, set[str]] = defaultdict(set)

    for view in views:
        for node_id, event in zip(view.node_ids, view.events, strict=True):
            if text(event.status) == "error":
                occurrences[node_id] += 1
                error_events[node_id] += 1
                traces[node_id].add(view.trace.trace_id)

        if view.outcome == "failure" and view.node_ids:
            terminal_node = view.node_ids[-1]
            terminal_failures[terminal_node] += 1
            traces[terminal_node].add(view.trace.trace_id)
            if text(view.events[-1].status) != "error":
                occurrences[terminal_node] += 1

    node_ids = sorted(set(occurrences) | set(terminal_failures))
    return [
        {
            "node_id": node_id,
            "label": labels[node_id],
            "count": occurrences[node_id],
            "trace_count": len(traces[node_id]),
            "error_event_count": error_events[node_id],
            "terminal_failure_count": terminal_failures[node_id],
        }
        for node_id in node_ids
    ]


def _dropoff_points(
    views: Sequence[_TraceView], labels: Mapping[str, str]
) -> list[dict[str, object]]:
    counts: Counter[str] = Counter()
    source_counts: dict[str, Counter[str]] = defaultdict(Counter)
    for view in views:
        if view.outcome == "dropoff" and view.node_ids:
            terminal_node = view.node_ids[-1]
            counts[terminal_node] += 1
            source_counts[terminal_node][view.outcome_source] += 1

    return [
        {
            "node_id": node_id,
            "label": labels[node_id],
            "count": counts[node_id],
            "explicit_count": source_counts[node_id].get("explicit", 0),
            "inferred_count": counts[node_id] - source_counts[node_id].get("explicit", 0),
            "outcome_sources": [
                {"source": source, "count": count}
                for source, count in sorted(source_counts[node_id].items())
            ],
        }
        for node_id in sorted(counts)
    ]


def _path_comparison(views: Sequence[_TraceView]) -> list[dict[str, object]]:
    successful = [view for view in views if view.outcome == "success"]
    non_successful = [view for view in views if view.outcome != "success"]
    non_success_outcomes = Counter(view.outcome for view in non_successful)
    return [
        {
            "group": "success",
            "trace_count": len(successful),
            "path_count": len({view.path_id for view in successful}),
        },
        {
            "group": "non_success",
            "trace_count": len(non_successful),
            "path_count": len({view.path_id for view in non_successful}),
            "outcomes": _outcome_counts(non_success_outcomes),
            "outcome_rates": _outcome_rates(non_success_outcomes, len(non_successful)),
        },
    ]


def _total_tokens(event: EventLike) -> int | None:
    if event.input_tokens is None and event.output_tokens is None:
        return None
    return (event.input_tokens or 0) + (event.output_tokens or 0)


def _metrics(events: Sequence[EventLike]) -> dict[str, object]:
    total_tokens = [_total_tokens(event) for event in events]
    return {
        "scope": "events",
        "duration_ms": summarize_metric(event.duration_ms for event in events),
        "input_tokens": summarize_metric((event.input_tokens for event in events), integral=True),
        "output_tokens": summarize_metric((event.output_tokens for event in events), integral=True),
        "total_tokens": summarize_metric(total_tokens, integral=True),
        "cost_usd": summarize_metric(event.cost_usd for event in events),
    }


def _node_payloads(graph: AggregateGraph, views: Sequence[_TraceView]) -> list[dict[str, object]]:
    """Attach per-category event metrics and visiting-trace outcomes to graph nodes."""

    events_by_node: dict[str, list[EventLike]] = defaultdict(list)
    outcomes_by_node: dict[str, Counter[str]] = defaultdict(Counter)
    for view in views:
        for node_id, event in zip(view.node_ids, view.events, strict=True):
            events_by_node[node_id].append(event)
        for node_id in set(view.node_ids):
            outcomes_by_node[node_id][view.outcome] += 1

    payloads: list[dict[str, object]] = []
    for node in graph.nodes:
        events = events_by_node[node.node_id]
        payload = node.to_payload()
        payload["error_event_count"] = sum(1 for event in events if text(event.status) == "error")
        payload["metrics"] = {
            "duration_ms": summarize_metric(event.duration_ms for event in events),
            "total_tokens": summarize_metric(
                (_total_tokens(event) for event in events), integral=True
            ),
            "cost_usd": summarize_metric(event.cost_usd for event in events),
        }
        payload["trace_outcomes"] = _outcome_payload(
            outcomes_by_node[node.node_id], node.trace_count
        )
        payloads.append(payload)
    return payloads


def _transition_payloads(
    graph: AggregateGraph, views: Sequence[_TraceView]
) -> list[dict[str, object]]:
    """Attach the outcomes of traces containing each transition at least once."""

    outcomes_by_edge: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    for view in views:
        for pair in set(pairwise(view.node_ids)):
            outcomes_by_edge[pair][view.outcome] += 1

    payloads: list[dict[str, object]] = []
    for edge in graph.edges:
        payload = edge.to_payload()
        payload["trace_outcomes"] = _outcome_payload(
            outcomes_by_edge[(edge.source, edge.target)], edge.trace_count
        )
        payloads.append(payload)
    return payloads


def _cohort_value(view: _TraceView, cohort_key: str) -> tuple[object, bool, bool]:
    values: list[object] = []
    identities: set[str] = set()
    for event in view.events:
        if cohort_key in event.metadata:
            value = event.metadata[cohort_key]
            identity = scalar_identity(value)
            if identity not in identities:
                identities.add(identity)
                values.append(value)
    if not values:
        return None, True, False
    return values[0], False, len(values) > 1


def _cohorts(views: Sequence[_TraceView], cohort_key: str | None) -> dict[str, object]:
    if cohort_key is None:
        return {
            "key": None,
            "missing_trace_count": len(views),
            "conflicting_trace_count": 0,
            "items": [],
        }

    grouped: dict[str, list[_TraceView]] = defaultdict(list)
    values: dict[str, object] = {}
    missing_count = 0
    conflicting_count = 0
    for view in views:
        value, missing, conflicting = _cohort_value(view, cohort_key)
        identity = scalar_identity(value)
        values[identity] = value
        grouped[identity].append(view)
        missing_count += int(missing)
        conflicting_count += int(conflicting)

    items: list[dict[str, object]] = []
    for identity in sorted(grouped):
        cohort_views = grouped[identity]
        cohort_outcomes = Counter(view.outcome for view in cohort_views)
        events = tuple(event for view in cohort_views for event in view.events)
        scalar = json_scalar(values[identity])
        cohort_id = _sequence_digest("journeygraph.cohort/v1", (cohort_key, identity))
        items.append(
            {
                "cohort_id": cohort_id,
                "key": cohort_key,
                "value": scalar,
                "trace_count": len(cohort_views),
                "event_count": len(events),
                "path_count": len({view.path_id for view in cohort_views}),
                "outcomes": _outcome_counts(cohort_outcomes),
                "outcome_rates": _outcome_rates(cohort_outcomes, len(cohort_views)),
                "metrics": _metrics(events),
                "scores": _scores(cohort_views),
                "trace_metrics": _trace_metrics(cohort_views),
            }
        )
    items.sort(key=lambda item: str(item["cohort_id"]))
    return {
        "key": cohort_key,
        "missing_trace_count": missing_count,
        "conflicting_trace_count": conflicting_count,
        "items": items,
    }


def _warnings(dataset: DatasetLike) -> list[dict[str, object]]:
    payloads = [issue_payload(issue) for issue in dataset.warnings]
    return sorted(payloads, key=issue_sort_key)


def _filters_payload(filters: Mapping[str, object] | None, trace_count: int) -> dict[str, object]:
    supplied = filters or {}
    return {
        "outcomes": supplied.get("outcomes"),
        "since": supplied.get("since"),
        "until": supplied.get("until"),
        "input_trace_count": supplied.get("input_trace_count", trace_count),
        "retained_trace_count": trace_count,
    }


def analyze_dataset(
    dataset: DatasetLike,
    cohort_key: str | None = "cohort",
    tool_version: str = "0.1.0",
    *,
    min_support: int = DEFAULT_MIN_SUPPORT,
    filters: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Return the complete deterministic ``journeygraph.analysis/v1`` payload.

    The function consumes only an accepted normalized dataset.  It performs no I/O and does
    not mutate the dataset or its metadata.
    """

    if isinstance(min_support, bool) or not isinstance(min_support, int) or min_support < 1:
        raise ValueError("min_support must be a positive integer")
    graph: AggregateGraph = build_graph(dataset)
    views = _trace_views(dataset)
    labels = {node.node_id: node.label for node in graph.nodes}
    paths = _paths(views)
    outcomes = Counter(view.outcome for view in views)

    entries: Counter[str] = Counter(view.node_ids[0] for view in views if view.node_ids)
    terminals: Counter[str] = Counter(view.node_ids[-1] for view in views if view.node_ids)
    transition_count = sum(edge.weight for edge in graph.edges)
    traced_event_count = sum(len(view.events) for view in views)

    report: dict[str, object] = {
        "schema_version": ANALYSIS_SCHEMA_VERSION,
        "tool_version": tool_version,
        "config": {"cohort_key": cohort_key},
        "totals": {
            "input_records": int(getattr(dataset, "input_record_count", traced_event_count)),
            "events": traced_event_count,
            "traces": len(views),
            "nodes": len(graph.nodes),
            "transitions": transition_count,
            "unique_transitions": len(graph.edges),
            "paths": len(paths),
            "warnings": len(dataset.warnings),
        },
        "outcomes": _outcome_payload(outcomes, len(views)),
        "scores": _scores(views),
        "nodes": _node_payloads(graph, views),
        "transitions": _transition_payloads(graph, views),
        "entries": _point_payload(entries, labels),
        "terminals": _point_payload(terminals, labels),
        "paths": paths,
        "path_variants": path_variants(views, labels, _outcome_payload),
        "sequence_patterns": sequence_patterns(
            views, labels, _outcome_payload, min_support=min_support
        ),
        "retries": _retries(views),
        "loops": _loops(views),
        "failure_points": _failure_points(views, labels),
        "dropoff_points": _dropoff_points(views, labels),
        "path_comparison": _path_comparison(views),
        "cohorts": _cohorts(views, cohort_key),
        "metrics": _metrics(tuple(event for view in views for event in view.events)),
        "trace_metrics": _trace_metrics(views),
        "warnings": _warnings(dataset),
        "filters": _filters_payload(filters, len(views)),
    }
    report["findings"] = build_findings(report, min_support=min_support)
    return report
