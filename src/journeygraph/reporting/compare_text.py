"""Terminal and Markdown views of a job comparison payload."""

from __future__ import annotations

import math
import textwrap
from collections.abc import Callable, Mapping, Sequence

from journeygraph.analytics._payload import as_int, as_items, as_mapping

_SIDES = ("baseline", "candidate")
_HEADERS = ("", *_SIDES, "change", "95% interval", "verdict")
_LABELS = {"cost_usd": "cost", "agent_seconds": "agent time", "tokens": "tokens"}
_LISTED_TASKS = 5
_WIDTH = 100
_NONE = "-"
_NO_VERDICT = "no verdict"
_NOT_RECORDED = "not recorded"
_Payload = Mapping[str, object]
_Quote = Callable[[str], str]


def _plain(text: str) -> str:
    """Names come from job files, so control characters must not reach the terminal."""

    return "".join(character if character.isprintable() else "?" for character in text)


def _code(text: str) -> str:
    """A Markdown code span, in which names cannot form markup, mentions, or table cells."""

    return f"`{_plain(text).replace('`', chr(39)).replace('|', '/')}`"


def _float(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) else None


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def _listed(items: Sequence[str], conjunction: str) -> str:
    if len(items) < 3:
        return f" {conjunction} ".join(items)
    return f"{', '.join(items[:-1])}, {conjunction} {items[-1]}"


def _amount(name: str, value: float | None) -> str:
    if value is None:
        return _NONE
    if name == "agent_seconds":
        return f"{value:.1f}s" if value < 100 else f"{value:,.0f}s"
    if name == "tokens":
        if value >= 1_000_000:
            return f"{value / 1_000_000:,.2f}M"
        return f"{value / 1000:.1f}k" if value >= 10_000 else f"{value:,.0f}"
    if name == "cost_usd":
        decimals = 2 - math.floor(math.log10(value)) if 0 < value < 1 else 2
        return f"${value:,.{decimals}f}"
    return f"{value:,.2f}"


def _size(scale: object, value: float, *, sign: str = "+") -> str:
    """A change as people read it: a difference, or a percentage for a ratio."""

    if scale == "ratio":
        percent = (value - 1) * 100
        # 9.96 is 10%, not 10.0%.
        decimals = 0 if abs(percent) >= 9.95 else 1
        text = f"{percent:{sign},.{decimals}f}%"
    else:
        text = f"{value:{sign}.3f}" if 0 < abs(value) < 0.01 else f"{value:{sign}.2f}"
    return text if any(digit in text for digit in "123456789") else text.lstrip("+-")


def _direction(metric: _Payload, change: float) -> str:
    grew = change > (1 if metric["scale"] == "ratio" else 0)
    if metric["name"] == "agent_seconds":
        return "longer" if grew else "shorter"
    return "higher" if grew else "lower"


def _missing(payload: _Payload, metric: _Payload) -> str:
    """How many of the compared trials lack the metric, and on which side."""

    missing = {name: as_int(metric[f"{name}_missing"]) for name in _SIDES}
    trials = {name: as_int(as_mapping(payload[name])["compared_trials"]) for name in _SIDES}
    if missing == trials:
        return _NOT_RECORDED
    return " and ".join(
        f"not recorded in the {name}"
        if missing[name] == trials[name]
        else f"missing in {missing[name]} of {_count(trials[name], f'{name} trial')}"
        for name in _SIDES
        if missing[name]
    )


def _obstacle(payload: _Payload, metric: _Payload) -> str | None:
    """Why a metric has no verdict, or ``None`` when it has one."""

    if metric["verdict"] is not None:
        return None
    if metric["reason"] == "few_tasks":
        return f"fewer than {metric['minimum_tasks']} common tasks"
    if metric["reason"] == "zero_values":
        return "zero on some tasks"
    return _missing(payload, metric)


def _verdict(payload: _Payload, metric: _Payload) -> str:
    """One or two words for the table; the notes give the reason when there is no verdict."""

    change, verdict = _float(metric["change"]), metric["verdict"]
    if verdict in ("changed", "possible change") and change is not None:
        return f"{verdict}: {_direction(metric, change)}"
    if isinstance(verdict, str):
        return verdict
    return _NOT_RECORDED if _obstacle(payload, metric) == _NOT_RECORDED else _NO_VERDICT


def _label(payload: _Payload, metric: _Payload, quote: _Quote) -> str:
    name = str(metric["name"])
    if name != "reward":
        return _LABELS[name]
    reward = as_mapping(payload["reward"])
    if reward["key"] != "reward":
        return quote(str(reward["key"]))
    return "success" if reward["binary"] else "reward"


def _rows(payload: _Payload, quote: _Quote) -> list[tuple[str, ...]]:
    rows = []
    for metric in as_items(payload["metrics"]):
        name, scale = str(metric["name"]), metric["scale"]
        change, low, high = (_float(metric[key]) for key in ("change", "low", "high"))
        interval = _NONE
        if low is not None and high is not None:
            interval = f"{_size(scale, low)} to {_size(scale, high)}"
        rows.append(
            (
                _label(payload, metric, quote),
                *(_amount(name, _float(metric[side])) for side in _SIDES),
                _NONE if change is None else _size(scale, change),
                interval,
                _verdict(payload, metric),
            )
        )
    return rows


def _jobs(payload: _Payload, quote: _Quote) -> list[str]:
    lines = []
    for name in _SIDES:
        side = as_mapping(payload[name])
        versions = side["agent_versions"]
        agent = [str(side["agent"]), *(versions if isinstance(versions, list) else [])]
        lines.append(
            f"{name}: {quote(str(side['name']))}, {_count(as_int(side['trials']), 'trial')}, "
            f"agent {quote(' '.join(agent))}, model {quote(str(side['model']))}"
        )
    return [*lines, _count(as_int(as_mapping(payload["tasks"])["common"]), "common task")]


def _names(tasks: Sequence[_Payload], quote: _Quote) -> str:
    listed = ", ".join(quote(str(task["task"])) for task in tasks[:_LISTED_TASKS])
    rest = len(tasks) - _LISTED_TASKS
    return f"{listed}, and {rest} more" if rest > 0 else listed


def _not_counted(payload: _Payload, quote: _Quote) -> str:
    parts, complete = [], []
    for name in _SIDES:
        side = as_mapping(payload[name])
        reasons = as_mapping(side["not_counted"])
        if not reasons:
            complete.append(name)
            continue
        detail = ", ".join(f"{quote(reason)}: {count}" for reason, count in reasons.items())
        total = sum(as_int(count) for count in reasons.values())
        parts.append(f"{total} of {_count(as_int(side['trials']), f'{name} trial')} ({detail})")
    if not parts:
        return "Every finished trial counts."
    rest = f" Every finished {complete[0]} trial counts." if complete else ""
    return f"Not counted: {'; '.join(parts)}.{rest}"


def _obstacle_notes(payload: _Payload, quote: _Quote) -> list[str]:
    """Why metrics have no verdict, one note per reason."""

    reasons: dict[str, list[str]] = {}
    for metric in as_items(payload["metrics"]):
        reason = _obstacle(payload, metric)
        if reason is not None and reason != _NOT_RECORDED:
            reasons.setdefault(reason, []).append(_label(payload, metric, quote))
    return [
        f"No verdict for {_listed(labels, 'and')}: {reason}." for reason, labels in reasons.items()
    ]


def _average_notes(payload: _Payload, quote: _Quote) -> list[str]:
    """Keep the averages apart from the change, which is the typical task's ratio."""

    ratios = [
        metric
        for metric in as_items(payload["metrics"])
        if metric["scale"] == "ratio" and metric["change"] is not None
    ]
    if not ratios:
        return []
    notes = [
        "Baseline and candidate are averages over the common tasks. For cost, time, and tokens, "
        "the change is that of a typical task (geometric mean)."
    ]
    apart = []
    for metric in ratios:
        before, after = _float(metric["baseline"]), _float(metric["candidate"])
        low, high = _float(metric["low"]), _float(metric["high"])
        if not before or after is None or low is None or high is None:
            continue
        if not low <= after / before <= high:
            apart.append(f"{_size('ratio', after / before)} in {_label(payload, metric, quote)}")
    if apart:
        notes.append(
            f"The average changed by {_listed(apart, 'and')}, unlike the typical task: large tasks "
            "weigh more in the average. The verdict is for the typical task."
        )
    return notes


def _spread_note(payload: _Payload) -> str | None:
    """What a ratio assumed where tasks were run once."""

    handled = {metric["bias"] for metric in as_items(payload["metrics"])}
    if "assumed" in handled:
        single, other = _SIDES
        common = as_mapping(payload["tasks"])["common"]
        if as_mapping(payload[single])["tasks_with_one_trial"] != common:
            single, other = other, single
        return (
            f"The {single} ran each task once, so its cost, time, and tokens are assumed to vary "
            f"from run to run as much as those of the {other}."
        )
    if "uncorrected" in handled:
        return (
            "Each task ran once per side. A version that varies more from run to run can then look "
            "cheaper or faster than it is; several attempts per task remove most of this error."
        )
    return None


def _reach_note(payload: _Payload, quote: _Quote) -> str | None:
    """The size of change that the undecided metrics would have shown."""

    sizes = []
    for metric in as_items(payload["metrics"]):
        size = _float(metric["detectable"])
        if size is None or metric["verdict"] == "changed":
            continue
        shown = _size(metric["scale"], size, sign="")
        if metric["scale"] == "difference" and as_mapping(payload["reward"])["binary"]:
            shown = f"{size * 100:.0f} points"
        sizes.append(f"{shown} in {_label(payload, metric, quote)}")
    if not sizes:
        return None
    return (
        f"A comparison of this size finds a change of {_listed(sizes, 'or')} in 4 of 5 cases. To "
        "check for a smaller change, plan a larger comparison and run it once. Adding runs until "
        "something shows up finds changes that are not there."
    )


def _dataset_note(payload: _Payload, quote: _Quote) -> str | None:
    """That the tasks were matched by name, because the jobs name their datasets differently."""

    names = as_mapping(as_mapping(payload["tasks"])["dataset_names"])
    if not names:
        return None
    before, after = (
        "has no name" if names[side] is None else f"is called {quote(str(names[side]))}"
        for side in _SIDES
    )
    return (
        f"Warning: the dataset {before} in the baseline and {after} in the candidate, so tasks "
        "were matched by name alone. Check that both jobs ran the same dataset."
    )


def _notes(payload: _Payload, quote: _Quote) -> list[str]:
    tasks = as_mapping(payload["tasks"])
    left_out, changed = as_items(tasks["left_out"]), as_items(tasks["changed"])
    notes: list[str | None] = [_not_counted(payload, quote)]
    if as_mapping(payload["reward"])["key"] is None:
        notes.append("Neither job has a reward, so success is not compared.")
    if left_out:
        notes.append(
            f"Left out: {_count(len(left_out), 'task')} without a trial that counts on both sides "
            f"({_names(left_out, quote)})."
        )
    notes += [
        *_obstacle_notes(payload, quote),
        *_average_notes(payload, quote),
        _spread_note(payload),
        _reach_note(payload, quote),
        _dataset_note(payload, quote),
    ]
    if changed:
        notes.append(
            f"Warning: {_count(len(changed), 'common task')} with different content in the two "
            f"jobs ({_names(changed, quote)}). A change can come from the task."
        )
    if shared := as_int(payload["shared_trials"]):
        notes.append(
            f"Warning: {_count(shared, 'trial')} with the same id in both jobs. A run compared "
            "with itself shows no change."
        )
    notes += [
        f"Warning: {item['side']}: {item['message']}. Fix: {item['hint']}."
        for item in as_items(payload["warnings"])
    ]
    return [note for note in notes if note is not None]


def render_compare_text(payload: _Payload) -> str:
    """Render the comparison for a terminal: the two jobs, one row per metric, and notes."""

    rows = [_HEADERS, *_rows(payload, _plain)]
    widths = [max(len(row[column]) for row in rows) for column in range(len(_HEADERS))]
    # Names and verdicts read from the left, numbers line up on the right.
    table = [
        "   ".join(
            cell.ljust(width) if column in (0, len(widths) - 1) else cell.rjust(width)
            for column, (cell, width) in enumerate(zip(row, widths, strict=True))
        ).rstrip()
        for row in rows
    ]
    notes = [
        textwrap.fill(
            f"- {note}",
            _WIDTH,
            subsequent_indent="  ",
            break_long_words=False,
            break_on_hyphens=False,
        )
        for note in _notes(payload, _plain)
    ]
    return "\n".join([*_jobs(payload, _plain), "", *table, "", *notes]) + "\n"


def render_compare_markdown(payload: _Payload) -> str:
    """Render the comparison as Markdown, for a job summary or a pull request."""

    header, *rows = [f"| {' | '.join(row)} |" for row in [_HEADERS, *_rows(payload, _code)]]
    lines = [
        "## JourneyGraph compare",
        "",
        *(f"- {line}" for line in _jobs(payload, _code)),
        "",
        header,
        "| --- | ---: | ---: | ---: | ---: | --- |",
        *rows,
        "",
        *(f"- {note}" for note in _notes(payload, _code)),
    ]
    return "\n".join(lines) + "\n"
