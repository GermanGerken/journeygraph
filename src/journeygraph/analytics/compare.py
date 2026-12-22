"""Deterministic comparison of two analysis payloads (``journeygraph.diff``).

The comparison consumes two already-computed analysis payloads, so a stored ``analysis.json``
can be compared as well as a fresh one.  It reports observed differences between two samples;
it never claims that a change caused another.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Callable, Mapping, Sequence

from ._numbers import format_decimal
from ._payload import as_int, as_items, as_mapping
from .findings import DEFAULT_MIN_SUPPORT, wilson_bounds

DIFF_SCHEMA_VERSION = "1.4"
MAX_CHANGES = 15
SUCCESS_RATE_THRESHOLD = 0.05
SCORE_THRESHOLD = 0.05
SHARE_THRESHOLD = 0.10
ERROR_RATE_THRESHOLD = 0.10
RELATIVE_THRESHOLD = 0.20
_PRECISION = 12
_KIND_ORDER = (
    "success_rate_change",
    "score_change",
    "category_added",
    "category_removed",
    "category_share_change",
    "category_error_rate_change",
    "variant_share_change",
    "cost_per_trace_change",
    "duration_p95_change",
    "cohort_success_rate_change",
    "cohort_score_change",
    "cohort_cost_per_trace_change",
)

Payload = Mapping[str, object]
Bounds = tuple[float, float] | None
SCORE_BOUNDS: Bounds = (-1.0, 1.0)


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, _PRECISION)


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _ratio(numerator: float, denominator: float) -> float | None:
    return None if denominator == 0 else _round(numerator / denominator)


def _delta(baseline: float | None, candidate: float | None) -> float | None:
    if baseline is None or candidate is None:
        return None
    return _round(candidate - baseline)


def _relative(baseline: float | None, candidate: float | None) -> float | None:
    if baseline is None or candidate is None or baseline == 0:
        return None
    return _round((candidate - baseline) / baseline)


def _clip(value: float, bounds: Bounds) -> float | None:
    return _round(value if bounds is None else min(max(value, bounds[0]), bounds[1]))


def _percent(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.0%}"


def _decimal(value: object) -> str:
    """Format a metric value for a change statement, or a dash when it is missing."""

    number = _number(value)
    return "—" if number is None else format_decimal(number)


def _score(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.3f}"


def _signed_points(value: float) -> str:
    return f"{value * 100:+.0f} percentage points"


def _traces(report: Payload) -> int:
    return as_int(as_mapping(report.get("totals")).get("traces"))


def _known(counts: Mapping[str, object]) -> tuple[int, int]:
    known = sum(as_int(count) for outcome, count in counts.items() if outcome != "unknown")
    return as_int(counts.get("success")), known


def newcombe_interval(
    baseline_success: int, baseline_total: int, candidate_success: int, candidate_total: int
) -> dict[str, object] | None:
    """Return the 95% Newcombe hybrid score interval for ``candidate - baseline``."""

    if baseline_total <= 0 or candidate_total <= 0:
        return None
    p1 = baseline_success / baseline_total
    p2 = candidate_success / candidate_total
    low1, high1 = wilson_bounds(baseline_success, baseline_total)
    low2, high2 = wilson_bounds(candidate_success, candidate_total)
    difference = p2 - p1
    return {
        "method": "newcombe",
        "level": 0.95,
        "low": _round(max(-1.0, difference - math.hypot(p2 - low2, high1 - p1))),
        "high": _round(min(1.0, difference + math.hypot(high2 - p2, p1 - low1))),
    }


def _continued_fraction(a: float, b: float, x: float) -> float:
    """Evaluate the incomplete-beta continued fraction with the modified Lentz method."""

    tiny = 1e-300

    def guard(value: float) -> float:
        return tiny if abs(value) < tiny else value

    c, d = 1.0, 1.0 / guard(1.0 - (a + b) * x / (a + 1.0))
    result = d
    for m in range(1, 500):
        even = m * (b - m) * x / ((a - 1.0 + 2 * m) * (a + 2 * m))
        d = 1.0 / guard(1.0 + even * d)
        c = guard(1.0 + even / c)
        result *= d * c
        odd = -(a + m) * (a + b + m) * x / ((a + 2 * m) * (a + 1.0 + 2 * m))
        d = 1.0 / guard(1.0 + odd * d)
        c = guard(1.0 + odd / c)
        step = d * c
        result *= step
        if abs(step - 1.0) < 1e-15:
            break
    return result


def _regularized_beta(a: float, b: float, x: float) -> float:
    """Return the regularized incomplete beta function I_x(a, b)."""

    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    front = math.exp(
        math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log1p(-x)
    )
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _continued_fraction(a, b, x) / a
    return 1.0 - front * _continued_fraction(b, a, 1.0 - x) / b


def _student_t_cdf(value: float, df: float) -> float:
    tail = 0.5 * _regularized_beta(df / 2.0, 0.5, df / (df + value * value))
    return 1.0 - tail if value > 0 else tail


def student_t_quantile(probability: float, df: float) -> float:
    """Return the Student t quantile for ``0.5 < probability < 1`` and ``df > 0`` (any real df)."""

    if not 0.5 < probability < 1.0 or not df > 0:
        raise ValueError("probability must be in (0.5, 1) and df positive")
    low, high = 0.0, 1.0
    while _student_t_cdf(high, df) < probability:
        high *= 2.0
    for _ in range(200):
        middle = (low + high) / 2.0
        if _student_t_cdf(middle, df) < probability:
            low = middle
        else:
            high = middle
        if high - low < 1e-12:
            break
    return (low + high) / 2.0


def student_t_p_value(statistic: float, df: float) -> float:
    """Return the two-sided p-value of a Student t statistic, for ``df > 0`` (any real df)."""

    if not df > 0:
        raise ValueError("df must be positive")
    return _regularized_beta(df / 2.0, 0.5, df / (df + statistic * statistic))


def welch_interval(
    baseline: tuple[float | None, float | None, int],
    candidate: tuple[float | None, float | None, int],
    *,
    bounds: Bounds = SCORE_BOUNDS,
) -> dict[str, object] | None:
    """Return the 95% Welch interval for ``candidate - baseline`` mean, from (mean, std, n) pairs.

    ``None`` when a side has fewer than two values or neither side varies. Scores lie in [0, 1],
    so by default the bounds are clipped to [-1, 1]; pass ``bounds=None`` for unbounded values
    such as durations and costs.
    """

    (base_mean, base_std, base_n), (cand_mean, cand_std, cand_n) = baseline, candidate
    if base_mean is None or cand_mean is None or base_std is None or cand_std is None:
        return None
    if base_n < 2 or cand_n < 2:
        return None
    base_var, cand_var = base_std**2 / base_n, cand_std**2 / cand_n
    variance = base_var + cand_var
    if variance == 0:
        return None
    df = variance**2 / (base_var**2 / (base_n - 1) + cand_var**2 / (cand_n - 1))
    margin = student_t_quantile(0.975, df) * math.sqrt(variance)
    difference = cand_mean - base_mean
    return {
        "method": "welch",
        "level": 0.95,
        "df": _round(df),
        "low": _clip(difference - margin, bounds),
        "high": _clip(difference + margin, bounds),
    }


def paired_interval(
    differences: Sequence[float], *, bounds: Bounds = SCORE_BOUNDS
) -> dict[str, object] | None:
    """Return the 95% paired t-interval for the mean of per-pair differences.

    Used for the mean-score change over cohorts present on both sides (for example the same
    tasks run by two agent versions): pairing removes the spread between cohorts, which an
    unpaired interval counts as noise. ``None`` below two pairs or when every difference is the
    same. Each pair counts once, so the mean difference can differ from the overall delta when
    cohorts have different trace counts. Bounds are clipped as in :func:`welch_interval`.
    """

    if len(differences) < 2:
        return None
    spread = statistics.stdev(differences)
    if spread == 0:
        return None
    mean = statistics.fmean(differences)
    df = len(differences) - 1
    margin = student_t_quantile(0.975, df) * spread / math.sqrt(len(differences))
    return {
        "method": "paired_t",
        "level": 0.95,
        "pairs": len(differences),
        "df": df,
        "mean_difference": _round(mean),
        "low": _clip(mean - margin, bounds),
        "high": _clip(mean + margin, bounds),
    }


def paired_ratio(pairs: Sequence[tuple[float, float]]) -> dict[str, object] | None:
    """Return the 95% interval for the typical ``candidate / baseline`` ratio over pairs.

    Each pair is a (baseline mean, candidate mean) of one cohort present on both sides. The
    ratio is the geometric mean of the per-pair ratios, with a paired t-interval on their
    logarithms, so a change reads as a percentage (1.41 is 41% more). Pairs with a value of
    zero or below are skipped. ``None`` below two usable pairs or when every ratio is the same.
    """

    logs = [math.log(cand / base) for base, cand in pairs if base > 0 and cand > 0]
    if len(logs) < 2:
        return None
    spread = statistics.stdev(logs)
    if spread == 0:
        return None
    mean = statistics.fmean(logs)
    df = len(logs) - 1
    margin = student_t_quantile(0.975, df) * spread / math.sqrt(len(logs))
    return {
        "method": "paired_log_t",
        "level": 0.95,
        "pairs": len(logs),
        "df": df,
        "ratio": _round(math.exp(mean)),
        "low": _round(math.exp(mean - margin)),
        "high": _round(math.exp(mean + margin)),
    }


def _cohort_score_differences(cohorts: Mapping[str, object]) -> list[float]:
    """Per-cohort mean-score deltas for named cohorts present on both sides."""

    return [
        delta
        for item in as_items(cohorts.get("items"))
        if item.get("status") == "common"
        and item.get("value") is not None
        and (delta := _number(item.get("mean_score_delta"))) is not None
    ]


def _cohort_pairs(cohorts: Mapping[str, object], name: str) -> list[tuple[float, float]]:
    """Per-cohort (baseline, candidate) values of ``name`` for named cohorts on both sides.

    A cost pair needs a cost on every trace of the cohort on both sides.
    """

    pairs: list[tuple[float, float]] = []
    for item in as_items(cohorts.get("items")):
        if item.get("status") != "common" or item.get("value") is None:
            continue
        before, after = as_mapping(item.get("baseline")), as_mapping(item.get("candidate"))
        if name == "mean_cost_per_trace" and not (
            before.get("cost_complete") is True and after.get("cost_complete") is True
        ):
            continue
        base, cand = _number(before.get(name)), _number(after.get(name))
        if base is not None and cand is not None:
            pairs.append((base, cand))
    return pairs


def _outcomes(baseline: Payload, candidate: Payload) -> dict[str, object]:
    base_counts = as_mapping(as_mapping(baseline.get("outcomes")).get("counts"))
    cand_counts = as_mapping(as_mapping(candidate.get("outcomes")).get("counts"))
    base_traces, cand_traces = _traces(baseline), _traces(candidate)
    rates = {}
    for outcome in sorted(set(base_counts) | set(cand_counts)):
        base_rate = _ratio(as_int(base_counts.get(outcome)), base_traces)
        cand_rate = _ratio(as_int(cand_counts.get(outcome)), cand_traces)
        rates[outcome] = {
            "baseline": base_rate,
            "candidate": cand_rate,
            "delta": _delta(base_rate, cand_rate),
        }
    base_success, base_known = _known(base_counts)
    cand_success, cand_known = _known(cand_counts)
    base_rate = _ratio(base_success, base_known)
    cand_rate = _ratio(cand_success, cand_known)
    return {
        "rates": rates,
        "known_success": {
            "baseline": base_rate,
            "candidate": cand_rate,
            "baseline_known": base_known,
            "candidate_known": cand_known,
            "delta": _delta(base_rate, cand_rate),
            "interval": newcombe_interval(base_success, base_known, cand_success, cand_known),
        },
    }


def _status(baseline: object, candidate: object) -> str:
    if baseline is None:
        return "added"
    if candidate is None:
        return "removed"
    return "common"


def _category_side(node: Mapping[str, object] | None, traces: int) -> dict[str, object] | None:
    if node is None:
        return None
    events = as_int(node.get("event_count"))
    success, known = _known(as_mapping(as_mapping(node.get("trace_outcomes")).get("counts")))
    duration = as_mapping(as_mapping(node.get("metrics")).get("duration_ms"))
    return {
        "trace_count": as_int(node.get("trace_count")),
        "trace_share": _ratio(as_int(node.get("trace_count")), traces),
        "event_count": events,
        "error_rate": _ratio(as_int(node.get("error_event_count")), events),
        "p95_duration_ms": _number(duration.get("p95")),
        "known_success_rate": _ratio(success, known),
    }


def _categories(baseline: Payload, candidate: Payload) -> list[dict[str, object]]:
    base = {str(node.get("id")): node for node in as_items(baseline.get("nodes"))}
    cand = {str(node.get("id")): node for node in as_items(candidate.get("nodes"))}
    result: list[dict[str, object]] = []
    for node_id in sorted(set(base) | set(cand)):
        base_side = _category_side(base.get(node_id), _traces(baseline))
        cand_side = _category_side(cand.get(node_id), _traces(candidate))
        label = (cand.get(node_id) or base.get(node_id) or {}).get("label", node_id)
        both = base_side is not None and cand_side is not None
        result.append(
            {
                "node_id": node_id,
                "label": str(label),
                "status": _status(base_side, cand_side),
                "baseline": base_side,
                "candidate": cand_side,
                "trace_share_delta": _delta(
                    _number((base_side or {}).get("trace_share")) if both else None,
                    _number((cand_side or {}).get("trace_share")),
                ),
                "error_rate_delta": _delta(
                    _number((base_side or {}).get("error_rate")) if both else None,
                    _number((cand_side or {}).get("error_rate")),
                ),
            }
        )
    return result


def _shares(
    report: Payload, section: str, key: Callable[[Mapping[str, object]], str]
) -> dict[str, tuple[Mapping[str, object], float | None]]:
    traces = _traces(report)
    return {
        key(item): (item, _ratio(as_int(item.get("trace_count")), traces))
        for item in as_items(report.get(section))
    }


def _share_rows(
    baseline: Payload,
    candidate: Payload,
    section: str,
    key: Callable[[Mapping[str, object]], str],
    describe: Callable[[Mapping[str, object]], dict[str, object]],
    identity: str,
) -> list[dict[str, object]]:
    base = _shares(baseline, section, key)
    cand = _shares(candidate, section, key)
    rows: list[dict[str, object]] = []
    for item_key in sorted(set(base) | set(cand)):
        base_item, base_share = base.get(item_key, (None, None))
        cand_item, cand_share = cand.get(item_key, (None, None))
        reference = cand_item if cand_item is not None else (base_item or {})
        rows.append(
            {
                identity: item_key,
                **describe(reference),
                "status": _status(base_item, cand_item),
                "baseline_trace_count": as_int((base_item or {}).get("trace_count")),
                "candidate_trace_count": as_int((cand_item or {}).get("trace_count")),
                "baseline_share": base_share if base_item is not None else 0.0,
                "candidate_share": cand_share if cand_item is not None else 0.0,
                "share_delta": _round((cand_share or 0.0) - (base_share or 0.0)),
            }
        )
    return rows


def _transition_key(item: Mapping[str, object]) -> str:
    return f"{item.get('source', '')}>{item.get('target', '')}"


def _transition_description(item: Mapping[str, object]) -> dict[str, object]:
    return {
        "source": str(item.get("source", "")),
        "target": str(item.get("target", "")),
        "labels": [str(item.get("source_label", "")), str(item.get("target_label", ""))],
    }


def _variant_description(item: Mapping[str, object]) -> dict[str, object]:
    parts: list[str] = []
    for step in as_items(item.get("steps")):
        labels = [str(label) for label in step.get("labels", [])]  # type: ignore[attr-defined]
        text = " → ".join(labels)
        if step.get("repeated") is True:
            text = f"({text})+" if len(labels) > 1 else f"{text}+"
        parts.append(text)
    return {"label": " → ".join(parts)}


def _trace_metric(item: Payload, name: str) -> tuple[float | None, float | None, int, bool]:
    """Return (mean, std, count, complete) of a per-trace metric; absent before analysis 1.5.

    ``complete`` is true when every trace has the value, so the per-trace mean equals the
    sum divided by the trace count.
    """

    summary = as_mapping(as_mapping(item.get("trace_metrics")).get(name))
    count = as_int(summary.get("count"))
    complete = count > 0 and as_int(summary.get("missing_count")) == 0
    return _number(summary.get("mean")), _number(summary.get("std")), count, complete


def _metric_side(report: Payload) -> dict[str, float | int | None]:
    metrics = as_mapping(report.get("metrics"))
    traces = _traces(report)
    cost = as_mapping(metrics.get("cost_usd"))
    tokens = as_mapping(metrics.get("total_tokens"))
    duration = as_mapping(metrics.get("duration_ms"))
    cost_present = as_int(cost.get("count"))
    token_present = as_int(tokens.get("count"))
    wall_mean, wall_std, wall_present, _ = _trace_metric(report, "wall_ms")
    work_mean, work_std, work_present, _ = _trace_metric(report, "work_ms")
    _, cost_std, cost_traces, cost_complete = _trace_metric(report, "cost_usd")
    return {
        "mean_cost_per_trace": _ratio(_number(cost.get("sum")) or 0.0, traces)
        if cost_present
        else None,
        "mean_total_tokens_per_trace": _ratio(_number(tokens.get("sum")) or 0.0, traces)
        if token_present
        else None,
        "duration_p50_ms": _number(duration.get("p50")),
        "duration_p95_ms": _number(duration.get("p95")),
        "trace_wall_ms": wall_mean,
        "trace_work_ms": work_mean,
        "mean_score": _number(as_mapping(report.get("scores")).get("mean")),
        "score_std": _number(as_mapping(report.get("scores")).get("std")),
        "cost_present": cost_present,
        "duration_present": as_int(duration.get("count")),
        "score_present": as_int(as_mapping(report.get("scores")).get("count")),
        "trace_wall_ms_std": wall_std,
        "trace_wall_ms_present": wall_present,
        "trace_work_ms_std": work_std,
        "trace_work_ms_present": work_present,
        # A cost interval needs a cost on every trace: only then is the per-trace mean the
        # reported mean_cost_per_trace (cost sum divided by all traces).
        "mean_cost_per_trace_std": cost_std if cost_complete else None,
        "mean_cost_per_trace_present": cost_traces if cost_complete else 0,
    }


# Per-trace metrics that get Welch and paired intervals plus a paired ratio in ``metrics``.
_UNBOUNDED_INTERVAL_METRICS = ("mean_cost_per_trace", "trace_wall_ms", "trace_work_ms")


def _metrics(
    baseline: Payload, candidate: Payload, cohorts: Mapping[str, object]
) -> dict[str, object]:
    base, cand = _metric_side(baseline), _metric_side(candidate)
    result: dict[str, object] = {}
    for name in (
        "mean_cost_per_trace",
        "mean_total_tokens_per_trace",
        "duration_p50_ms",
        "duration_p95_ms",
        "trace_wall_ms",
        "trace_work_ms",
        "mean_score",
    ):
        base_value, cand_value = _number(base[name]), _number(cand[name])
        entry: dict[str, object] = {
            "baseline": base_value,
            "candidate": cand_value,
            "delta": _delta(base_value, cand_value),
            "relative_delta": _relative(base_value, cand_value),
        }
        if name == "mean_score":
            entry["interval"] = welch_interval(
                (base_value, _number(base["score_std"]), as_int(base["score_present"])),
                (cand_value, _number(cand["score_std"]), as_int(cand["score_present"])),
            )
            entry["paired_interval"] = paired_interval(_cohort_score_differences(cohorts))
        elif name in _UNBOUNDED_INTERVAL_METRICS:
            pairs = _cohort_pairs(cohorts, name)
            entry["interval"] = welch_interval(
                (base_value, _number(base[f"{name}_std"]), as_int(base[f"{name}_present"])),
                (cand_value, _number(cand[f"{name}_std"]), as_int(cand[f"{name}_present"])),
                bounds=None,
            )
            entry["paired_interval"] = paired_interval(
                [after - before for before, after in pairs], bounds=None
            )
            entry["paired_ratio"] = paired_ratio(pairs)
        result[name] = entry
    result["present_counts"] = {
        "baseline": {
            "cost": base["cost_present"],
            "duration": base["duration_present"],
            "score": base["score_present"],
        },
        "candidate": {
            "cost": cand["cost_present"],
            "duration": cand["duration_present"],
            "score": cand["score_present"],
        },
    }
    return result


def _cohort_side(item: Mapping[str, object] | None) -> dict[str, object] | None:
    if item is None:
        return None
    traces = as_int(item.get("trace_count"))
    success, known = _known(as_mapping(item.get("outcomes")))
    metrics = as_mapping(item.get("metrics"))
    cost = as_mapping(metrics.get("cost_usd"))
    tokens = as_mapping(metrics.get("total_tokens"))
    cost_present = as_int(cost.get("count"))
    wall_mean = _trace_metric(item, "wall_ms")[0]
    work_mean = _trace_metric(item, "work_ms")[0]
    cost_complete = _trace_metric(item, "cost_usd")[3]
    return {
        "trace_count": traces,
        "known_outcomes": known,
        "known_success_rate": _ratio(success, known),
        "mean_events_per_trace": _ratio(as_int(item.get("event_count")), traces),
        "mean_cost_per_trace": _ratio(_number(cost.get("sum")) or 0.0, traces)
        if cost_present
        else None,
        "mean_total_tokens_per_trace": _ratio(_number(tokens.get("sum")) or 0.0, traces)
        if as_int(tokens.get("count"))
        else None,
        "cost_present": cost_present,
        "mean_score": _number(as_mapping(item.get("scores")).get("mean")),
        "score_std": _number(as_mapping(item.get("scores")).get("std")),
        "score_present": as_int(as_mapping(item.get("scores")).get("count")),
        "cost_complete": cost_complete,
        "trace_wall_ms": wall_mean,
        "trace_work_ms": work_mean,
    }


def _cohorts(baseline: Payload, candidate: Payload) -> dict[str, object]:
    """Compare per-cohort outcomes, steps, tokens, and cost (for example, per task)."""

    base_section, cand_section = (
        as_mapping(baseline.get("cohorts")),
        as_mapping(candidate.get("cohorts")),
    )
    base = {str(item.get("cohort_id")): item for item in as_items(base_section.get("items"))}
    cand = {str(item.get("cohort_id")): item for item in as_items(cand_section.get("items"))}
    rows: list[dict[str, object]] = []
    for cohort_id in sorted(set(base) | set(cand)):
        base_side, cand_side = _cohort_side(base.get(cohort_id)), _cohort_side(cand.get(cohort_id))
        reference = cand.get(cohort_id) or base.get(cohort_id) or {}
        before, after = base_side or {}, cand_side or {}
        rows.append(
            {
                "cohort_id": cohort_id,
                "key": reference.get("key"),
                "value": reference.get("value"),
                "status": _status(base_side, cand_side),
                "baseline": base_side,
                "candidate": cand_side,
                "known_success_rate_delta": _delta(
                    _number(before.get("known_success_rate")),
                    _number(after.get("known_success_rate")),
                ),
                "mean_score_delta": _delta(
                    _number(before.get("mean_score")), _number(after.get("mean_score"))
                ),
                "mean_score_interval": welch_interval(
                    (
                        _number(before.get("mean_score")),
                        _number(before.get("score_std")),
                        as_int(before.get("score_present")),
                    ),
                    (
                        _number(after.get("mean_score")),
                        _number(after.get("score_std")),
                        as_int(after.get("score_present")),
                    ),
                ),
                "mean_events_per_trace_delta": _delta(
                    _number(before.get("mean_events_per_trace")),
                    _number(after.get("mean_events_per_trace")),
                ),
                "mean_cost_per_trace_relative_delta": _relative(
                    _number(before.get("mean_cost_per_trace")),
                    _number(after.get("mean_cost_per_trace")),
                ),
            }
        )
    return {"key": cand_section.get("key", base_section.get("key")), "items": rows}


def _cohort_name(cohort: Mapping[str, object]) -> str:
    return f"{cohort.get('key')}={cohort.get('value')}"


def _cohort_changes(diff: Mapping[str, object], min_support: int) -> list[dict[str, object]]:
    # Traces without the cohort key (value null) are not a cohort of their own, and a single
    # named cohort is (nearly) the whole sample, which the global changes already describe.
    named = [
        cohort
        for cohort in as_items(as_mapping(diff.get("cohorts")).get("items"))
        if cohort.get("value") is not None
    ]
    if len(named) < 2:
        return []
    changes: list[dict[str, object]] = []
    for cohort in named:
        if cohort.get("status") != "common":
            continue
        name = _cohort_name(cohort)
        base, cand = as_mapping(cohort.get("baseline")), as_mapping(cohort.get("candidate"))
        delta = _number(cohort.get("known_success_rate_delta"))
        if (
            delta is not None
            and abs(delta) >= SUCCESS_RATE_THRESHOLD
            and min(as_int(base.get("known_outcomes")), as_int(cand.get("known_outcomes")))
            >= min_support
        ):
            changes.append(
                _change(
                    "cohort_success_rate_change",
                    str(cohort["cohort_id"]),
                    name,
                    delta,
                    f"In cohort {name}, success among known outcomes moved from "
                    f"{_percent(_number(base.get('known_success_rate')))} to "
                    f"{_percent(_number(cand.get('known_success_rate')))} "
                    f"({_signed_points(delta)}).",
                )
            )
        score_delta = _number(cohort.get("mean_score_delta"))
        if (
            score_delta is not None
            and abs(score_delta) >= SCORE_THRESHOLD
            and min(as_int(base.get("score_present")), as_int(cand.get("score_present")))
            >= min_support
        ):
            changes.append(
                _change(
                    "cohort_score_change",
                    str(cohort["cohort_id"]),
                    name,
                    score_delta,
                    f"In cohort {name}, mean score moved from "
                    f"{_score(_number(base.get('mean_score')))} to "
                    f"{_score(_number(cand.get('mean_score')))} ({score_delta:+.3f}).",
                )
            )
        relative = _number(cohort.get("mean_cost_per_trace_relative_delta"))
        if (
            relative is not None
            and abs(relative) >= RELATIVE_THRESHOLD
            and min(as_int(base.get("trace_count")), as_int(cand.get("trace_count"))) >= min_support
        ):
            changes.append(
                _change(
                    "cohort_cost_per_trace_change",
                    str(cohort["cohort_id"]),
                    name,
                    relative,
                    f"In cohort {name}, mean supplied cost per trace moved from "
                    f"{_decimal(base.get('mean_cost_per_trace'))} to "
                    f"{_decimal(cand.get('mean_cost_per_trace'))} ({relative:+.0%}).",
                )
            )
    return changes


def _change(
    kind: str, subject: str, label: str, effect: float, statement: str
) -> dict[str, object]:
    return {
        "kind": kind,
        "subject": subject,
        "label": label,
        "effect": _round(abs(effect)),
        "statement": statement,
    }


def _changes(diff: Mapping[str, object], min_support: int) -> list[dict[str, object]]:
    changes: list[dict[str, object]] = []
    success = as_mapping(as_mapping(diff.get("outcomes")).get("known_success"))
    delta = _number(success.get("delta"))
    if (
        delta is not None
        and abs(delta) >= SUCCESS_RATE_THRESHOLD
        and as_int(success.get("baseline_known")) >= min_support
        and as_int(success.get("candidate_known")) >= min_support
    ):
        changes.append(
            _change(
                "success_rate_change",
                "outcomes",
                "success among known outcomes",
                delta,
                f"Success among known outcomes moved from "
                f"{_percent(_number(success.get('baseline')))} to "
                f"{_percent(_number(success.get('candidate')))} ({_signed_points(delta)}).",
            )
        )

    metrics = as_mapping(diff.get("metrics"))
    present = as_mapping(metrics.get("present_counts"))
    score = as_mapping(metrics.get("mean_score"))
    score_delta = _number(score.get("delta"))
    if (
        score_delta is not None
        and abs(score_delta) >= SCORE_THRESHOLD
        and min(
            as_int(as_mapping(present.get("baseline")).get("score")),
            as_int(as_mapping(present.get("candidate")).get("score")),
        )
        >= min_support
    ):
        changes.append(
            _change(
                "score_change",
                "scores",
                "mean score",
                score_delta,
                f"Mean score moved from {_score(_number(score.get('baseline')))} to "
                f"{_score(_number(score.get('candidate')))} ({score_delta:+.3f}).",
            )
        )

    for category in as_items(diff.get("categories")):
        node_id, label = str(category["node_id"]), str(category["label"])
        status = category["status"]
        base, cand = as_mapping(category.get("baseline")), as_mapping(category.get("candidate"))
        if status == "added" and as_int(cand.get("trace_count")) >= min_support:
            share = _number(cand.get("trace_share")) or 0.0
            changes.append(
                _change(
                    "category_added",
                    node_id,
                    label,
                    share,
                    f"{label} is new: it appears in {_percent(share)} of candidate traces "
                    f"({as_int(cand.get('trace_count'))}).",
                )
            )
        elif status == "removed" and as_int(base.get("trace_count")) >= min_support:
            share = _number(base.get("trace_share")) or 0.0
            changes.append(
                _change(
                    "category_removed",
                    node_id,
                    label,
                    share,
                    f"{label} no longer appears; it was in {_percent(share)} of baseline traces "
                    f"({as_int(base.get('trace_count'))}).",
                )
            )
        elif status == "common":
            share_delta = _number(category.get("trace_share_delta"))
            if (
                share_delta is not None
                and abs(share_delta) >= SHARE_THRESHOLD
                and max(as_int(base.get("trace_count")), as_int(cand.get("trace_count")))
                >= min_support
            ):
                changes.append(
                    _change(
                        "category_share_change",
                        node_id,
                        label,
                        share_delta,
                        f"{label} appears in {_percent(_number(cand.get('trace_share')))} of "
                        f"candidate traces versus {_percent(_number(base.get('trace_share')))} "
                        f"({_signed_points(share_delta)}).",
                    )
                )
            error_delta = _number(category.get("error_rate_delta"))
            if (
                error_delta is not None
                and abs(error_delta) >= ERROR_RATE_THRESHOLD
                and min(as_int(base.get("event_count")), as_int(cand.get("event_count")))
                >= min_support
            ):
                changes.append(
                    _change(
                        "category_error_rate_change",
                        node_id,
                        label,
                        error_delta,
                        f"{label} error-event rate moved from "
                        f"{_percent(_number(base.get('error_rate')))} to "
                        f"{_percent(_number(cand.get('error_rate')))} "
                        f"({_signed_points(error_delta)}).",
                    )
                )

    for variant in as_items(diff.get("variants")):
        share_delta = _number(variant.get("share_delta")) or 0.0
        support = max(
            as_int(variant.get("baseline_trace_count")),
            as_int(variant.get("candidate_trace_count")),
        )
        if abs(share_delta) >= SHARE_THRESHOLD and support >= min_support:
            label = str(variant.get("label", ""))
            changes.append(
                _change(
                    "variant_share_change",
                    str(variant["variant_id"]),
                    label,
                    share_delta,
                    f"Path variant {label} covers "
                    f"{_percent(_number(variant.get('candidate_share')))} of candidate traces "
                    f"versus {_percent(_number(variant.get('baseline_share')))} "
                    f"({_signed_points(share_delta)}).",
                )
            )

    base_present, cand_present = (
        as_mapping(present.get("baseline")),
        as_mapping(present.get("candidate")),
    )
    for kind, name, presence, describe in (
        ("cost_per_trace_change", "mean_cost_per_trace", "cost", "Mean supplied cost per trace"),
        ("duration_p95_change", "duration_p95_ms", "duration", "Event p95 duration (ms)"),
    ):
        metric = as_mapping(metrics.get(name))
        relative = _number(metric.get("relative_delta"))
        if (
            relative is not None
            and abs(relative) >= RELATIVE_THRESHOLD
            and min(as_int(base_present.get(presence)), as_int(cand_present.get(presence)))
            >= min_support
        ):
            changes.append(
                _change(
                    kind,
                    name,
                    describe,
                    relative,
                    f"{describe} moved from {_decimal(metric.get('baseline'))} to "
                    f"{_decimal(metric.get('candidate'))} ({relative:+.0%}).",
                )
            )

    changes.extend(_cohort_changes(diff, min_support))
    changes.sort(
        key=lambda change: (
            _KIND_ORDER.index(str(change["kind"])),
            -(_number(change["effect"]) or 0.0),
            str(change["subject"]),
        )
    )
    return changes[:MAX_CHANGES]


def compare_analyses(
    baseline: Payload, candidate: Payload, *, min_support: int = DEFAULT_MIN_SUPPORT
) -> dict[str, object]:
    """Return the deterministic ``journeygraph.diff`` payload for two analyses."""

    if isinstance(min_support, bool) or not isinstance(min_support, int) or min_support < 1:
        raise ValueError("min_support must be a positive integer")
    cohorts = _cohorts(baseline, candidate)
    diff: dict[str, object] = {
        "diff_schema_version": DIFF_SCHEMA_VERSION,
        "config": {
            "min_support": min_support,
            "baseline_schema_version": baseline.get("schema_version"),
            "candidate_schema_version": candidate.get("schema_version"),
        },
        "totals": {
            "baseline": {
                "traces": _traces(baseline),
                "events": as_int(as_mapping(baseline.get("totals")).get("events")),
            },
            "candidate": {
                "traces": _traces(candidate),
                "events": as_int(as_mapping(candidate.get("totals")).get("events")),
            },
        },
        "outcomes": _outcomes(baseline, candidate),
        "categories": _categories(baseline, candidate),
        "transitions": _share_rows(
            baseline,
            candidate,
            "transitions",
            _transition_key,
            _transition_description,
            "transition_id",
        ),
        "variants": _share_rows(
            baseline,
            candidate,
            "path_variants",
            lambda item: str(item.get("variant_id", "")),
            _variant_description,
            "variant_id",
        ),
        "metrics": _metrics(baseline, candidate, cohorts),
        "cohorts": cohorts,
    }
    diff["changes"] = _changes(diff, min_support)
    return diff
