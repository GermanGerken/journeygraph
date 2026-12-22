"""Experimental reader for Agent Trajectory Interchange Format (ATIF) files.

ATIF (RFC 0001 in harbor-framework/harbor) records one agent run as a root trajectory with
ordered steps. Each root trajectory becomes one trace: an ``agent`` root step, one ``llm`` step
per model inference, and one ``tool`` step per tool call. Message text, reasoning, tool
arguments, and observation content are never read.

When a trajectory sits in a Harbor trial directory (``<trial>/agent/trajectory.json`` next to
``<trial>/result.json``), the trial's verifier reward sets the trace outcome and the task name
becomes metadata ``workflow``.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from journeygraph.domain.models import Issue, SourceRecord
from journeygraph.exceptions import FileOperationError
from journeygraph.ingestion._errors import format_error

TRAJECTORY_FILE_NAME = "trajectory.json"
_VERSION = re.compile(r"ATIF-v1\.([0-8])")
_IDENTIFIER_INVALID = re.compile(r"[^A-Za-z0-9._:-]+")
_MAX_IDENTIFIER = 128
_NS_PER_MS = 1_000_000
_EXTRA_STATUSES = frozenset({"ok", "error"})
_LLM_COMPONENT = "chat"


# How agent steps map to events: one model inference each (the ATIF meaning), or one tool call
# each (writers such as the PLE competition kit).
ATIF_STEP_MODES = ("inference", "tool-call")
# The PLE competition kit writes this at the start of a trajectory's notes.
_KIT_NOTES_PREFIX = "serve stop condition:"

# Exceptions after which Harbor does not trust a trial's reward: the environment, the provider,
# or the verifier failed, not the agent. Names from ``has_valid_reward=False`` in Harbor's
# ``models/trial/error_policy.py`` (v0.31.0), used for results without ``reward_valid``. Harbor
# trusts the reward after any other exception, such as an agent timeout, and so does the import.
_UNGRADED_EXCEPTIONS = frozenset(
    {
        "EnvironmentStartTimeoutError",
        "SandboxBuildFailedError",
        "AgentSetupTimeoutError",
        "HealthcheckError",
        "SandboxLikelyOutOfMemoryError",
        "MemoryLimitExceededError",
        "SSHAccessError",
        "GKEExecStreamClosedError",
        "GKEPodNotFoundError",
        "RuntimeRequestError",
        "AddTestsDirError",
        "DownloadVerifierDirError",
        "ApiError",
        "ApiRateLimitError",
        "ApiInternalServerError",
        "ApiOverloadedError",
        "ApiConnectionClosedError",
        "ApiResponseStalledError",
        "UnknownApiError",
        "NetworkConnectionError",
        "ApiConnectionError",
        "ApiUsageLimitError",
        "RateLimitError",
        "InternalServerError",
        "ServiceUnavailableError",
        "APIConnectionError",
        "APIError",
        "Timeout",
        "UnsupportedModelParametersError",
        "BadRequestError",
        "UnprocessableEntityError",
        "UnsupportedParamsError",
        "APIResponseValidationError",
        "BudgetExceededError",
        "VerifierTimeoutError",
        "RewardFileNotFoundError",
        "RewardFileEmptyError",
        "VerifierOutputParseError",
        "AgentAuthenticationError",
        "ModelNotFoundError",
        "ApiProviderResourceNotFoundError",
        "AgentVersionTooOldError",
        "AuthenticationError",
        "PermissionDeniedError",
        "NotFoundError",
        "ServiceOperationsUnsupportedError",
        "VercelScopeError",
        "DspyImportError",
        "MissingExtraError",
        "RegradeError",
        "CancelledError",
    }
)


@dataclass(frozen=True, slots=True)
class TrialResult:
    """The parts of a Harbor trial ``result.json`` used for outcomes and anchoring."""

    task: str | None
    started_ns: int | None
    finished_ns: int | None
    reward: float | None


@dataclass(frozen=True, slots=True)
class AtifImport:
    """Decoded records plus importer warnings that canonical validation cannot see."""

    records: tuple[SourceRecord, ...]
    warnings: tuple[Issue, ...]


def _warning(code: str, location: str, message: str, hint: str) -> Issue:
    return Issue("warning", code, location, message, hint)


def _identifier(text: str) -> str:
    """Return a canonical identifier for ``text``, keeping it readable when possible."""

    cleaned = _IDENTIFIER_INVALID.sub("-", text).strip("-._:")
    if cleaned and len(cleaned) <= _MAX_IDENTIFIER and cleaned[0].isalnum():
        return cleaned
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    prefix = cleaned[: _MAX_IDENTIFIER - len(digest) - 1].strip("-._:")
    return f"{prefix}-{digest}" if prefix and prefix[0].isalnum() else f"t{digest}"


def _parse_time_ns(value: object) -> int | None:
    """Parse an ISO 8601 time to Unix nanoseconds; a time without offset is taken as UTC."""

    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    delta = parsed.astimezone(UTC) - datetime(1970, 1, 1, tzinfo=UTC)
    nanoseconds = (delta.days * 86_400 + delta.seconds) * 1_000_000_000 + delta.microseconds * 1_000
    return nanoseconds if nanoseconds >= 0 else None


def _render_time(nanoseconds: int) -> str:
    seconds, nanos = divmod(nanoseconds, 1_000_000_000)
    base = datetime.fromtimestamp(seconds, tz=UTC)
    return f"{base:%Y-%m-%dT%H:%M:%S}.{nanos:09d}Z"


def _whole(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _decimal(value: object) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        parsed = Decimal(str(value))
    except InvalidOperation:
        return None
    return parsed if parsed.is_finite() and parsed >= 0 else None


def _object(value: object) -> Mapping[str, object]:
    return value if isinstance(value, Mapping) else {}


def _list(value: object) -> Sequence[object]:
    return value if isinstance(value, list) else ()


def _string(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _extra_status(*holders: Mapping[str, object]) -> str:
    for holder in holders:
        status = _object(holder.get("extra")).get("status")
        if isinstance(status, str) and status.casefold() in _EXTRA_STATUSES:
            return status.casefold()
    return "unset"


def _reward_counts(data: Mapping[str, object]) -> bool:
    """Whether Harbor counts the trial's reward, by its ``reward_valid`` or its exceptions."""

    recorded = data.get("reward_valid")
    if isinstance(recorded, bool):
        return recorded
    for holder in (data, *map(_object, _list(data.get("step_results")))):
        exception = _object(holder.get("exception_info"))
        override = _object(exception.get("policy_override")).get("has_valid_reward")
        if isinstance(override, bool):
            if not override:
                return False
        elif _string(exception.get("exception_type")) in _UNGRADED_EXCEPTIONS:
            return False
    return True


def parse_trial_result(document: object) -> TrialResult:
    """Read the task name, trial times, and verifier reward from a Harbor ``result.json``."""

    data = _object(document)
    task = _string(data.get("task_name"))
    rewards = _object(_object(data.get("verifier_result")).get("rewards"))
    reward_value = rewards.get("reward")
    reward = (
        float(reward_value)
        if isinstance(reward_value, (int, float)) and not isinstance(reward_value, bool)
        else None
    )
    if not _reward_counts(data):
        reward = None
    return TrialResult(
        task=task,
        started_ns=_parse_time_ns(data.get("started_at")),
        finished_ns=_parse_time_ns(data.get("finished_at")),
        reward=reward,
    )


@dataclass
class _Builder:
    trace_id: str
    synthetic: bool
    clock_ns: int
    records: list[SourceRecord]
    warnings: list[Issue]
    sequence: int
    final_metrics_on_root: bool = False

    def tick(self) -> int:
        self.clock_ns += _NS_PER_MS if self.synthetic else 1
        return self.clock_ns

    def add(self, data: dict[str, object], location: str, timestamp_ns: int) -> None:
        record = {
            "schema_version": "1.0",
            "trace_id": self.trace_id,
            "timestamp": _render_time(timestamp_ns),
            **data,
        }
        self.records.append(SourceRecord(record, location, self.sequence, timestamp_ns))
        self.sequence += 1


def _duration_ms(start_ns: int, end_ns: int) -> Decimal:
    """Milliseconds with microsecond precision, never negative."""

    return (Decimal(max(end_ns - start_ns, 0)) / Decimal(_NS_PER_MS)).quantize(Decimal("0.001"))


def _step_end(
    synthetic: bool, later_times: Sequence[int | None], trial: TrialResult | None, step_ns: int
) -> int:
    """A step lasts until the next timed step, the last one until the trial finished."""

    if synthetic:
        return step_ns
    next_time = next((time for time in later_times if time is not None), None)
    if next_time is not None:
        return next_time
    if trial is not None and trial.finished_ns is not None:
        return trial.finished_ns
    return step_ns


def _check_version(document: Mapping[str, object], location: str) -> None:
    version = document.get("schema_version")
    if not isinstance(version, str) or _VERSION.fullmatch(version) is None:
        raise format_error(
            "unsupported_atif_version",
            f"{location}.schema_version",
            "schema_version must be ATIF-v1.0 through ATIF-v1.8",
            "export with a supported Harbor ATIF version",
        )
    if not isinstance(document.get("steps"), list) or not isinstance(
        document.get("agent"), Mapping
    ):
        raise format_error(
            "invalid_atif_trajectory",
            location,
            "a trajectory needs an agent object and a steps array",
            "pass ATIF trajectory files, one root trajectory per file",
        )


def _new_steps(steps: Sequence[object]) -> list[Mapping[str, object]]:
    """Steps of this trajectory scope: copied context was already read where it happened."""

    return [
        step
        for step in steps
        if isinstance(step, Mapping) and step.get("is_copied_context") is not True
    ]


def _agent_steps(steps: Sequence[object]) -> list[Mapping[str, object]]:
    return [step for step in _new_steps(steps) if step.get("source") == "agent"]


def _emit_trajectory(
    builder: _Builder,
    document: Mapping[str, object],
    *,
    prefix: str,
    parent_step_id: str | None,
    trial: TrialResult | None,
    success_threshold: float,
    location: str,
    visited: set[str],
    step_mode: str,
    continuations: Sequence[tuple[Mapping[str, object], str]] = (),
) -> None:
    agent = _object(document.get("agent"))
    agent_model = _string(agent.get("model_name"))
    # A trajectory continued in other files is one run: the agent steps of every segment go
    # under one root, keyed by segment so that step ids stay unique.
    segments = [
        (prefix, document, location),
        *(
            (f"{prefix}cont-{number}.", segment, segment_location)
            for number, (segment, segment_location) in enumerate(continuations, start=1)
        ),
    ]
    # Agent steps become events. Other steps are read only for the subagents their observation
    # references, such as the summarization subagents a system step launches.
    entries = [
        (part, step)
        for part, (_, segment, _) in enumerate(segments)
        for step in _new_steps(_list(segment.get("steps")))
    ]
    agent_steps = [step for _, step in entries if step.get("source") == "agent"]
    step_times = [
        _parse_time_ns(step.get("timestamp")) if step.get("source") == "agent" else None
        for _, step in entries
    ]

    root_id = f"{prefix}agent"
    # A subagent starts strictly after the step that launched it.
    root_time = builder.clock_ns if parent_step_id is None else builder.tick()
    root: dict[str, object] = {
        "step_id": root_id,
        "operation_type": "agent",
        "component": _string(agent.get("name")) or "agent",
        "duration_ms": Decimal("0.000"),
        "status": "unset",
    }
    if parent_step_id is not None:
        root["parent_step_id"] = parent_step_id
    metadata: dict[str, object] = {}
    if agent_model is not None:
        metadata["model"] = agent_model
    if (version := _string(agent.get("version"))) is not None:
        metadata["version"] = version
    if trial is not None and parent_step_id is None:
        if trial.task is not None:
            metadata["workflow"] = trial.task
        if trial.reward is not None:
            root["outcome"] = "success" if trial.reward >= success_threshold else "failure"
            if 0 <= trial.reward <= 1:
                # Rewards such as 0.2666666666666667 exceed the 15-digit number contract.
                root["score"] = Decimal(str(round(trial.reward, 12)))
    if metadata:
        root["metadata"] = metadata

    has_step_metrics = any(isinstance(step.get("metrics"), Mapping) for step in agent_steps)
    if not has_step_metrics and parent_step_id is None and continuations:
        # The RFC defines final_metrics per trajectory, but a writer may count the run so far;
        # neither summing nor picking a segment is safe.
        if any(_object(segment.get("final_metrics")) for _, segment, _ in segments):
            builder.warnings.append(
                _warning(
                    "atif_continuation_totals",
                    f"trace[{builder.trace_id}]",
                    "the run continues in other files and no agent step carries metrics, so "
                    "the final_metrics token and cost totals were not imported",
                    "emit metrics on each ATIF agent step",
                )
            )
    elif not has_step_metrics and parent_step_id is None:
        final = _object(document.get("final_metrics"))
        if (tokens := _whole(final.get("total_prompt_tokens"))) is not None:
            root["input_tokens"] = tokens
        if (tokens := _whole(final.get("total_completion_tokens"))) is not None:
            root["output_tokens"] = tokens
        if (cost := _decimal(final.get("total_cost_usd"))) is not None:
            root["cost_usd"] = cost
    root_index = len(builder.records)
    builder.add(root, f"{location}.agent", root_time)

    embedded = [
        {
            trajectory_id: sub
            for sub in _list(segment.get("subagent_trajectories"))
            if isinstance(sub, Mapping)
            and (trajectory_id := _string(sub.get("trajectory_id"))) is not None
        }
        for _, segment, _ in segments
    ]
    referenced: list[set[str]] = [set() for _ in segments]
    last_time = root_time
    agent_number = 0
    for index, (part, step) in enumerate(entries):
        part_prefix, _, part_location = segments[part]
        results = [
            result
            for result in _list(_object(step.get("observation")).get("results"))
            if isinstance(result, Mapping)
        ]
        tool_parent = root_id
        call_ids: dict[str, str] = {}
        if step.get("source") == "agent":
            agent_number += 1
            step_location = f"{part_location}.steps[{step.get('step_id')}]"
            step_number = step.get("step_id")
            step_key = f"{part_prefix}step-{step_number}" if isinstance(step_number, int) else None
            step_key = step_key or f"{part_prefix}step-i{agent_number}"
            observed = step_times[index]
            if builder.synthetic or observed is None:
                step_time = builder.tick()
            else:
                step_time = max(observed, builder.clock_ns + 1)
                builder.clock_ns = step_time
            duration = _duration_ms(
                step_time, _step_end(builder.synthetic, step_times[index + 1 :], trial, step_time)
            )

            if step_mode == "tool-call":
                # One agent step per tool call: only a step without one is a model reply.
                inference = not any(
                    isinstance(call, Mapping) for call in _list(step.get("tool_calls"))
                )
            else:
                # llm_call_count == 0 marks a deterministic dispatch without a model inference.
                inference = _whole(step.get("llm_call_count")) != 0
            if inference:
                llm: dict[str, object] = {
                    "step_id": step_key,
                    "parent_step_id": root_id,
                    "operation_type": "llm",
                    "component": _LLM_COMPONENT,
                    "duration_ms": duration,
                    "status": "unset",
                }
                model = _string(step.get("model_name")) or agent_model
                if model is not None:
                    llm["metadata"] = {"model": model}
                metrics = _object(step.get("metrics"))
                if (tokens := _whole(metrics.get("prompt_tokens"))) is not None:
                    llm["input_tokens"] = tokens
                if (tokens := _whole(metrics.get("completion_tokens"))) is not None:
                    llm["output_tokens"] = tokens
                if (cost := _decimal(metrics.get("cost_usd"))) is not None:
                    llm["cost_usd"] = cost
                builder.add(llm, step_location, step_time)
                tool_parent = step_key

            by_call = {
                call_id: result
                for result in results
                if (call_id := _string(result.get("source_call_id"))) is not None
            }
            for call_index, call in enumerate(_list(step.get("tool_calls"))):
                if not isinstance(call, Mapping):
                    continue
                call_id = _string(call.get("tool_call_id"))
                call_key = f"{step_key}.call-{call_index + 1}"
                if call_id is not None:
                    call_ids[call_id] = call_key
                result = by_call.get(call_id, {}) if call_id is not None else {}
                builder.add(
                    {
                        "step_id": call_key,
                        "parent_step_id": tool_parent,
                        "operation_type": "tool",
                        "component": _string(call.get("function_name")) or "tool",
                        "duration_ms": Decimal(0),
                        "status": _extra_status(call, result),
                    },
                    f"{step_location}.tool_calls[{call_index}]",
                    builder.tick(),
                )

        for result in results:
            for reference in _list(result.get("subagent_trajectory_ref")):
                ref = _object(reference)
                trajectory_id = _string(ref.get("trajectory_id"))
                source_call = _string(result.get("source_call_id"))
                sub_parent = call_ids.get(source_call, tool_parent) if source_call else tool_parent
                if trajectory_id is not None and trajectory_id in embedded[part]:
                    if trajectory_id in visited or trajectory_id in referenced[part]:
                        continue
                    referenced[part].add(trajectory_id)
                    _emit_trajectory(
                        builder,
                        embedded[part][trajectory_id],
                        prefix=f"{part_prefix}sub.{_identifier(trajectory_id)}.",
                        parent_step_id=sub_parent,
                        trial=None,
                        success_threshold=success_threshold,
                        location=f"{part_location}.subagent_trajectories[{trajectory_id}]",
                        visited=visited | {trajectory_id},
                        step_mode=step_mode,
                    )
                else:
                    builder.warnings.append(
                        _warning(
                            "atif_external_subagent",
                            f"trace[{builder.trace_id}]",
                            "a subagent trajectory stored in another file was not imported",
                            "embed subagent trajectories, or import their files separately",
                        )
                    )
        last_time = builder.clock_ns

    for (part_prefix, _, part_location), subs, seen in zip(
        segments, embedded, referenced, strict=True
    ):
        for trajectory_id, sub in subs.items():
            if trajectory_id not in seen and trajectory_id not in visited:
                _emit_trajectory(
                    builder,
                    sub,
                    prefix=f"{part_prefix}sub.{_identifier(trajectory_id)}.",
                    parent_step_id=root_id,
                    trial=None,
                    success_threshold=success_threshold,
                    location=f"{part_location}.subagent_trajectories[{trajectory_id}]",
                    visited=visited | {trajectory_id},
                    step_mode=step_mode,
                )
                last_time = builder.clock_ns

    if not builder.synthetic:
        root_end = (
            trial.finished_ns
            if trial is not None and parent_step_id is None and trial.finished_ns is not None
            else last_time
        )
        root_record = dict(builder.records[root_index].data)
        root_record["duration_ms"] = _duration_ms(root_time, root_end)
        old = builder.records[root_index]
        builder.records[root_index] = SourceRecord(
            root_record, old.location, old.sequence, old.timestamp_ns
        )


def map_trajectory(
    document: object,
    *,
    location: str,
    fallback_trace_id: str,
    trial: TrialResult | None = None,
    success_threshold: float = 1.0,
    step_mode: str = "inference",
    continuations: Sequence[tuple[object, str]] = (),
) -> AtifImport:
    """Map one decoded root trajectory to source records; pure, with no filesystem access.

    ``continuations`` are the decoded later segments of the same run with their locations, in
    ``continued_trajectory_ref`` order; their agent steps join the root trajectory's trace.

    ``step_mode`` ``"inference"`` (the ATIF meaning) maps each agent step to one model
    inference; ``"tool-call"`` is for writers that record one tool call per agent step, such as
    the PLE competition kit: steps with tool calls become tool steps only, and a step without a
    tool call is a model reply.
    """

    if step_mode not in ATIF_STEP_MODES:
        raise ValueError(f"step_mode must be one of {', '.join(ATIF_STEP_MODES)}")

    if not isinstance(document, Mapping):
        raise format_error(
            "invalid_atif_trajectory",
            location,
            "a trajectory file must contain one JSON object",
            "pass ATIF trajectory files, one root trajectory per file",
        )
    _check_version(document, location)
    segments: list[tuple[Mapping[str, object], str]] = []
    for segment, segment_location in continuations:
        if not isinstance(segment, Mapping):
            raise format_error(
                "invalid_atif_trajectory",
                segment_location,
                "a trajectory file must contain one JSON object",
                "pass ATIF trajectory files, one root trajectory per file",
            )
        _check_version(segment, segment_location)
        segments.append((segment, segment_location))
    trace_source = (
        _string(document.get("session_id"))
        or _string(document.get("trajectory_id"))
        or fallback_trace_id
    )
    trace_id = _identifier(trace_source)
    steps = [
        step
        for segment in (document, *(segment for segment, _ in segments))
        for step in _agent_steps(_list(segment.get("steps")))
    ]
    synthetic = any(_parse_time_ns(step.get("timestamp")) is None for step in steps)
    first_time = (
        None
        if synthetic
        else min(
            (t for step in steps if (t := _parse_time_ns(step.get("timestamp"))) is not None),
            default=None,
        )
    )
    if trial is not None and trial.started_ns is not None:
        anchor = trial.started_ns if first_time is None else min(trial.started_ns, first_time)
    else:
        anchor = first_time if first_time is not None else 0
    builder = _Builder(
        trace_id=trace_id,
        synthetic=synthetic,
        clock_ns=anchor,
        records=[],
        warnings=[],
        sequence=0,
    )
    if synthetic:
        builder.warnings.append(
            _warning(
                "atif_synthetic_time",
                f"trace[{trace_id}]",
                "steps have no timestamps; they are ordered by step_id with zero durations, "
                "so latency figures are unavailable",
                "emit an ISO 8601 timestamp on every ATIF step to analyze latency",
            )
        )
    notes = _string(document.get("notes")) or ""
    if step_mode == "inference" and notes.startswith(_KIT_NOTES_PREFIX):
        builder.warnings.append(
            _warning(
                "atif_tool_call_steps",
                f"trace[{trace_id}]",
                "this trajectory looks like one written by the PLE competition kit, which records "
                "one tool call per agent step, so each step was counted as a model inference",
                "import it with --atif-steps tool-call",
            )
        )
    _emit_trajectory(
        builder,
        document,
        prefix="",
        parent_step_id=None,
        trial=trial,
        success_threshold=success_threshold,
        location=location,
        visited=set(),
        step_mode=step_mode,
        continuations=segments,
    )
    return AtifImport(tuple(builder.records), tuple(builder.warnings))


def _trajectory_files(path: Path) -> list[Path]:
    if path.is_file():
        return [path]
    if path.is_dir():
        return sorted(
            candidate for candidate in path.rglob(TRAJECTORY_FILE_NAME) if candidate.is_file()
        )
    raise FileOperationError(f"input path does not exist: {path}")


def _read_json(path: Path, location: str) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as error:
        raise format_error(
            "malformed_atif_json",
            location,
            f"file is not valid JSON (line {error.lineno}, column {error.colno})",
            "pass complete ATIF trajectory JSON files",
        ) from error
    except ValueError as error:
        raise format_error(
            "malformed_atif_json",
            location,
            "JSON value exceeds decoder limits",
            "pass complete ATIF trajectory JSON files",
        ) from error


def _in_trial(trajectory: Path) -> bool:
    return (
        trajectory.parent.name == "agent" and (trajectory.parent.parent / "result.json").is_file()
    )


def _identical_copies(files: list[Path], root: Path) -> tuple[set[Path], list[Issue]]:
    """Find byte-identical trajectory files to import once.

    Tools that export runs, such as the PLE competition kit, copy each trial's trajectory to
    another folder of the same run. A copy carries the same ``session_id`` but no trial result,
    so of identical files the one in a Harbor trial directory is kept (else the first in path
    order) and the others are skipped with a warning. Identical files in two trial directories
    stay ambiguous and are left to the duplicate check.
    """

    groups: dict[str, list[Path]] = {}
    for file in files:
        groups.setdefault(hashlib.sha256(file.read_bytes()).hexdigest(), []).append(file)
    skipped: set[Path] = set()
    warnings: list[Issue] = []
    for group in groups.values():
        trials = [file for file in group if _in_trial(file)]
        if len(group) < 2 or len(trials) > 1:
            continue
        kept = trials[0] if trials else group[0]
        kept_location = kept.relative_to(root).as_posix()
        for file in group:
            if file == kept:
                continue
            skipped.add(file)
            warnings.append(
                _warning(
                    "atif_identical_copy",
                    f"file[{file.relative_to(root).as_posix()}]",
                    f"identical to file[{kept_location}]; imported once from there",
                    "no action needed; pass the trial directories alone to skip the check",
                )
            )
    return skipped, warnings


def _missing_trajectories(files: list[Path], root: Path) -> list[Issue]:
    """Warn about Harbor trials that left a result but no trajectory to import.

    An agent without ATIF support, or a trial that broke before the agent ran, has only a
    ``result.json``. Leaving such trials out silently would make the side that breaks more look
    better. A job's own ``result.json`` has no ``trial_name``.
    """

    covered = {parent for file in files for parent in file.parents}
    trials: set[Path] = set()
    missing = 0
    # Outer directories first, so a result.json that a trial's own output contains is skipped.
    for result in sorted(root.rglob("result.json"), key=lambda path: len(path.parts)):
        directory = result.parent
        if not trials.isdisjoint(directory.parents):
            continue
        try:
            document = _object(json.loads(result.read_text(encoding="utf-8-sig")))
        except ValueError:
            continue
        if _string(document.get("trial_name")) is None:
            continue
        trials.add(directory)
        missing += directory not in covered
    if not missing:
        return []
    return [
        _warning(
            "atif_missing_trajectory",
            "input",
            f"{missing} of {len(trials)} Harbor trial(s) have a result.json but no "
            f"{TRAJECTORY_FILE_NAME}, so they are not in the results",
            "check why these trials left no trajectory before you compare runs",
        )
    ]


def _file_key(path: Path) -> tuple[int, int]:
    info = path.stat()
    return info.st_dev, info.st_ino


def _continuations(
    file: Path, document: object, location: str, root: Path
) -> tuple[list[tuple[object, str]], list[Issue]]:
    """Follow ``continued_trajectory_ref`` from a trajectory to the later segments of its run.

    Harbor's Terminus-2 agent with ``linear_history`` starts a new file after each context
    summarization: ``trajectory.json`` names ``trajectory.cont-1.json``, which names
    ``trajectory.cont-2.json``, and so on. Only a plain file name next to the referencing file
    is followed, so a reference cannot leave the run's directory or reach another trial's
    ``trajectory.json``, which the directory import reads as a root of its own.
    """

    segments: list[tuple[object, str]] = []
    warnings: list[Issue] = []
    # Compared by file identity, so another spelling of a file read before (on a
    # case-insensitive file system, say) cannot count its steps twice.
    seen = {_file_key(file)}
    current, current_location = document, location
    while isinstance(current, Mapping):
        reference = _string(current.get("continued_trajectory_ref"))
        if reference is None:
            break
        name = reference.removeprefix("./")
        path = file.parent / name
        if "/" in name or "\\" in name or name in {"", ".", ".."}:
            problem = "is not a file name next to this trajectory"
        elif not path.is_file():
            problem = "names a file that was not found next to this trajectory"
        elif (key := _file_key(path)) in seen:
            problem = "returns to a file already read for this run"
        else:
            seen.add(key)
            current_location = f"file[{path.relative_to(root).as_posix()}]"
            current = _read_json(path, current_location)
            segments.append((current, current_location))
            continue
        warnings.append(
            _warning(
                "atif_continuation_not_followed",
                f"{current_location}.continued_trajectory_ref",
                f"continued_trajectory_ref {problem}, so later steps of this run are missing",
                "keep each continuation file next to the trajectory that references it",
            )
        )
        break
    return segments, warnings


def _trial_for(trajectory: Path) -> TrialResult | None:
    if not _in_trial(trajectory):
        return None
    result_path = trajectory.parent.parent / "result.json"
    result = parse_trial_result(_read_json(result_path, "result.json"))
    if result.task is None:
        task = trajectory.parent.parent.name.split("__", 1)[0]
        result = TrialResult(task or None, result.started_ns, result.finished_ns, result.reward)
    return result


def read_atif(
    path: str | Path, *, success_threshold: float = 1.0, step_mode: str = "inference"
) -> AtifImport:
    """Read one ATIF trajectory file, or every ``trajectory.json`` below a directory."""

    input_path = Path(path)
    files = _trajectory_files(input_path)
    if not files:
        raise format_error(
            "no_atif_trajectories",
            "input",
            f"no {TRAJECTORY_FILE_NAME} files were found below the directory",
            "pass an ATIF trajectory file or a Harbor job directory",
        )
    root = input_path if input_path.is_dir() else input_path.parent
    skipped, copy_warnings = _identical_copies(files, root)
    records: list[SourceRecord] = []
    warnings: list[Issue] = list(copy_warnings)
    if input_path.is_dir():
        warnings.extend(_missing_trajectories(files, root))
    seen: dict[str, str] = {}
    for file in (file for file in files if file not in skipped):
        relative = file.relative_to(root).as_posix()
        location = f"file[{relative}]"
        document = _read_json(file, location)
        continuations, chain_warnings = _continuations(file, document, location, root)
        imported = map_trajectory(
            document,
            location=location,
            fallback_trace_id=relative.removesuffix(f"/{TRAJECTORY_FILE_NAME}"),
            trial=_trial_for(file),
            success_threshold=success_threshold,
            step_mode=step_mode,
            continuations=continuations,
        )
        trace_id = str(imported.records[0].data["trace_id"])
        if trace_id in seen:
            raise format_error(
                "duplicate_atif_trace",
                location,
                f"session_id is also used by file[{seen[trace_id]}]",
                "import runs that reuse a session_id separately",
            )
        seen[trace_id] = relative
        offset = len(records)
        records.extend(
            SourceRecord(
                record.data, record.location, offset + record.sequence, record.timestamp_ns
            )
            for record in imported.records
        )
        warnings.extend(imported.warnings)
        warnings.extend(chain_warnings)
    return AtifImport(tuple(records), tuple(warnings))
