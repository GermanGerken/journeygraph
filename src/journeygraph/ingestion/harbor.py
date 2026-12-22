"""Reader for the results of Harbor jobs, with or without trajectories.

A Harbor job directory holds one directory per trial, one attempt of an agent at a task. The
trial's ``result.json`` records the verifier's rewards, the cost and tokens the agent reported,
the phase times, and the exception that ended the trial, if any. Only those fields, the names of
the task, dataset, agent, and model, and the exception type are used. Exception messages and
tracebacks, prompts, and agent output are not.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from journeygraph.domain.models import Issue
from journeygraph.exceptions import FileOperationError, UsageError
from journeygraph.ingestion._errors import format_error
from journeygraph.ingestion._values import (
    decimal_of,
    list_of,
    object_of,
    parse_time_ns,
    string_of,
    whole_of,
)

RESULT_FILE_NAME = "result.json"
_CONFIG_FILE_NAME = "config.json"
_DEFAULT_REWARD = "reward"
NO_REWARD = "no reward"
_UNKNOWN = "unknown"
_EXCEPTION_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.]{0,127}")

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
class HarborTrial:
    """One finished trial. A missing measurement is ``None``, never zero."""

    location: str
    trial_id: str | None
    source: str | None
    task: str
    task_checksum: str | None
    agent: str
    agent_version: str | None
    model: str
    rewards: Mapping[str, float]
    cost_usd: Decimal | None
    tokens: int | None
    agent_ns: int | None
    # Why Harbor does not count the trial: the exception type, followed by "without a reward" when
    # Harbor counts graded trials with that exception, or NO_REWARD. None when the trial counts.
    discarded: str | None
    has_trajectory: bool = False


@dataclass(frozen=True, slots=True)
class HarborJobs:
    """The trials of one agent and model, and which of their rewards is the result."""

    trials: tuple[HarborTrial, ...]
    agent: str
    model: str
    reward_key: str | None
    warnings: tuple[Issue, ...]


@dataclass(frozen=True, slots=True)
class TrialDirectories:
    """The trial directories below a directory, by the state of their ``result.json``."""

    finished: tuple[tuple[Path, Mapping[str, object]], ...]
    unfinished: tuple[Path, ...]
    unreadable: tuple[Path, ...]


def _load(path: Path) -> Mapping[str, object]:
    try:
        return object_of(json.loads(path.read_text(encoding="utf-8-sig")))
    except ValueError:
        return {}


def find_trials(root: Path) -> TrialDirectories:
    """Find trial directories, without looking inside them for more.

    A trial's ``result.json`` and ``config.json`` have a ``trial_name``; a job's own files, next to
    the trial directories, do not. Harbor writes the configuration when a trial starts and the
    result when it ends. What the agent left inside a trial directory is not searched.
    """

    finished: list[tuple[Path, Mapping[str, object]]] = []
    unfinished: list[Path] = []
    unreadable: list[Path] = []
    for name, subdirectories, files in os.walk(root):
        subdirectories.sort()
        directory = Path(name)
        has_result = RESULT_FILE_NAME in files
        result = _load(directory / RESULT_FILE_NAME) if has_result else {}
        if string_of(result.get("trial_name")) is not None:
            finished.append((directory, result))
        elif (
            _CONFIG_FILE_NAME in files
            and string_of(_load(directory / _CONFIG_FILE_NAME).get("trial_name")) is not None
        ):
            (unreadable if has_result else unfinished).append(directory)
        else:
            continue
        subdirectories.clear()
    return TrialDirectories(tuple(finished), tuple(unfinished), tuple(unreadable))


def _exceptions(data: Mapping[str, object]) -> list[Mapping[str, object]]:
    """The trial's exception, then those of its steps, as Harbor orders them."""

    holders = (data, *map(object_of, list_of(data.get("step_results"))))
    found = (object_of(holder.get("exception_info")) for holder in holders)
    return [exception for exception in found if exception]


def _exception_name(exception: Mapping[str, object]) -> str:
    name = string_of(exception.get("exception_type")) or ""
    return name if _EXCEPTION_NAME.fullmatch(name) else "unrecognized exception"


def _distrusted(exceptions: Iterable[Mapping[str, object]]) -> str | None:
    """The first exception after which Harbor does not trust a reward."""

    for exception in exceptions:
        override = object_of(exception.get("policy_override")).get("has_valid_reward")
        if isinstance(override, bool):
            if not override:
                return _exception_name(exception)
        elif string_of(exception.get("exception_type")) in _UNGRADED_EXCEPTIONS:
            return _exception_name(exception)
    return None


def discard_reason(data: Mapping[str, object]) -> str | None:
    """Why Harbor does not count the reward in a ``result.json``, or ``None`` when it does.

    Harbor's own ``reward_valid`` decides when the file has it, else the exception types.
    """

    exceptions = _exceptions(data)
    recorded = data.get("reward_valid")
    if recorded is True:
        return None
    if (name := _distrusted(exceptions)) is not None:
        return name
    if recorded is False:
        return _exception_name(exceptions[0]) if exceptions else NO_REWARD
    return None


def _rewards(data: Mapping[str, object]) -> dict[str, float]:
    recorded = object_of(object_of(data.get("verifier_result")).get("rewards"))
    return {
        key: float(value)
        for key, value in sorted(recorded.items())
        if isinstance(value, (int, float))
        and not isinstance(value, bool)
        and abs(value) <= sys.float_info.max
    }


def _discarded(data: Mapping[str, object], rewards: Mapping[str, float]) -> str | None:
    """Why the trial is left out of a comparison, or ``None`` when it counts."""

    if rewards:
        return discard_reason(data)
    exceptions = _exceptions(data)
    # A job that ran without a verifier has no rewards by design; Harbor calls its trials complete.
    verifier = object_of(object_of(data.get("config")).get("verifier"))
    graded = verifier.get("disable") is not True
    if not exceptions:
        return NO_REWARD if graded else None
    if (name := _distrusted(exceptions)) is not None:
        return name
    # An agent timeout, for example, counts when it was graded. This trial was not, and the name
    # alone would read as if no timeout counted.
    name = _exception_name(exceptions[0])
    return f"{name} without a reward" if graded else name


def _phases(data: Mapping[str, object], field: str) -> list[Mapping[str, object]]:
    """A trial's own record of ``field``, else those of its steps (multi-step trials)."""

    own = object_of(data.get(field))
    if own:
        return [own]
    steps = map(object_of, list_of(data.get("step_results")))
    return [phase for step in steps if (phase := object_of(step.get(field)))]


def _tokens(usage: Mapping[str, object]) -> int | None:
    """Input tokens, cached ones included, plus output tokens.

    Agents that do not report usage can leave zero input tokens, which no model call has.
    """

    read, written = whole_of(usage.get("n_input_tokens")), whole_of(usage.get("n_output_tokens"))
    return read + written if read and written is not None else None


def _duration_ns(phase: Mapping[str, object]) -> int | None:
    started, finished = (parse_time_ns(phase.get(key)) for key in ("started_at", "finished_at"))
    if started is None or finished is None or finished < started:
        return None
    return finished - started


def _model(data: Mapping[str, object]) -> str:
    info = object_of(object_of(data.get("agent_info")).get("model_info"))
    name, provider = string_of(info.get("name")), string_of(info.get("provider"))
    if name is None:
        configured = object_of(object_of(data.get("config")).get("agent")).get("model_name")
        return string_of(configured) or _UNKNOWN
    return f"{provider}/{name}" if provider else name


def parse_trial(document: object, *, location: str, has_trajectory: bool = False) -> HarborTrial:
    """Read one trial's ``result.json``. A total is ``None`` when any step lacks its part."""

    data = object_of(document)
    usage = _phases(data, "agent_result")
    costs = [decimal_of(item.get("cost_usd")) for item in usage]
    tokens = [_tokens(item) for item in usage]
    durations = [_duration_ns(item) for item in _phases(data, "agent_execution")]
    known_costs = [cost for cost in costs if cost is not None]
    known_tokens = [count for count in tokens if count is not None]
    known_durations = [duration for duration in durations if duration is not None]
    rewards = _rewards(data)
    agent_info = object_of(data.get("agent_info"))
    version = string_of(agent_info.get("version"))
    return HarborTrial(
        location=location,
        trial_id=string_of(data.get("id")),
        source=string_of(data.get("source")),
        task=string_of(data.get("task_name")) or Path(location).name.split("__", 1)[0],
        task_checksum=string_of(data.get("task_checksum")),
        agent=string_of(agent_info.get("name")) or _UNKNOWN,
        agent_version=None if version == _UNKNOWN else version,
        model=_model(data),
        rewards=rewards,
        cost_usd=sum(known_costs, Decimal(0)) if costs and known_costs == costs else None,
        tokens=sum(known_tokens) if tokens and known_tokens == tokens else None,
        agent_ns=sum(known_durations) if durations and known_durations == durations else None,
        discarded=_discarded(data, rewards),
        has_trajectory=has_trajectory,
    )


def _only(kind: str, found: Iterable[str], option: str) -> None:
    names = set(found)
    if len(names) > 1:
        raise UsageError(
            f"the Harbor trials are from {len(names)} {kind}s: {_join(names)}; "
            f"choose one with {option}"
        )


def _is_model(name: str, requested: str) -> bool:
    """Whether a model is the requested one; the provider prefix may be left out."""

    return name == requested or name.endswith(f"/{requested}")


def _select(trials: list[HarborTrial], agent: str | None, model: str | None) -> list[HarborTrial]:
    """Keep one agent and model; averaging over several would answer no question.

    Trials that are all from one agent stay, whatever its name: the other job of a comparison may
    be the one that needs the choice. ``check_selection`` reports a name that no job has.
    """

    found = {trial.agent for trial in trials}
    if agent is not None and len(found) > 1:
        trials = [trial for trial in trials if trial.agent == agent]
        if not trials:
            raise UsageError(f"no Harbor trial is from agent {agent}; found: {_join(found)}")
    _only("agent", (trial.agent for trial in trials), "--agent")
    found = {trial.model for trial in trials}
    if model is not None and len(found) > 1:
        trials = [trial for trial in trials if _is_model(trial.model, model)]
        if not trials:
            raise UsageError(f"no Harbor trial is from model {model}; found: {_join(found)}")
    _only("model", (trial.model for trial in trials), "--model")
    return trials


def check_selection(jobs: Sequence[HarborJobs], agent: str | None, model: str | None) -> None:
    """Fail when a requested agent or model is in none of the jobs."""

    if agent is not None and all(side.agent != agent for side in jobs):
        found = {side.agent for side in jobs}
        raise UsageError(f"no Harbor trial is from agent {agent}; found: {_join(found)}")
    if model is not None and not any(_is_model(side.model, model) for side in jobs):
        found = {side.model for side in jobs}
        raise UsageError(f"no Harbor trial is from model {model}; found: {_join(found)}")


def _join(names: Iterable[str]) -> str:
    """Names from the files for an error message, without control characters."""

    return ", ".join(
        "".join(character if character.isprintable() else "?" for character in name)
        for name in sorted(names)
    )


def _reward_key(trials: list[HarborTrial], requested: str | None) -> str | None:
    """The requested reward, else ``reward``, else the only one."""

    found = {key for trial in trials for key in trial.rewards}
    if requested is not None:
        if requested not in found:
            raise UsageError(
                f"no Harbor trial has the reward {requested}; found: {_join(found) or 'none'}"
            )
        return requested
    if _DEFAULT_REWARD in found or not found:
        return _DEFAULT_REWARD if found else None
    if len(found) > 1:
        raise UsageError(
            f"the Harbor trials have {len(found)} rewards: {_join(found)}; choose one with --reward"
        )
    return next(iter(found))


def _warning(code: str, message: str, hint: str) -> Issue:
    return Issue("warning", code, "input", message, hint)


def read_harbor_jobs(
    path: str | Path,
    *,
    agent: str | None = None,
    model: str | None = None,
    reward: str | None = None,
) -> HarborJobs:
    """Read every trial below a Harbor job directory, or a directory of several jobs.

    Trials that did not finish, or whose result cannot be read, are counted in warnings, so that
    each trial directory is either in ``trials`` or named.
    """

    root = Path(path)
    if root.is_file():
        raise format_error(
            "not_a_harbor_job",
            "input",
            "the input is a file, not a Harbor job directory",
            "pass the job directory, such as jobs/2026-12-01__10-00-00",
        )
    if not root.is_dir():
        raise FileOperationError(f"input path does not exist: {path}")
    directories = find_trials(root)
    if not directories.finished:
        raise format_error(
            "no_harbor_trials",
            "input",
            f"no finished Harbor trial was found below the directory "
            f"({len(directories.unfinished)} unfinished, "
            f"{len(directories.unreadable)} unreadable)",
            "pass a Harbor job directory, which holds one directory per trial",
        )
    trials: list[HarborTrial] = []
    seen: set[str] = set()
    copies = 0
    for directory, document in directories.finished:
        identity = string_of(document.get("id"))
        if identity is not None and identity in seen:
            copies += 1
            continue
        if identity is not None:
            seen.add(identity)
        relative = directory.relative_to(root).as_posix()
        trials.append(
            parse_trial(
                document,
                location=directory.name if relative == "." else relative,
                has_trajectory=(directory / "agent" / "trajectory.json").is_file(),
            )
        )
    warnings: list[Issue] = []
    if directories.unfinished:
        warnings.append(
            _warning(
                "harbor_unfinished_trial",
                f"{len(directories.unfinished)} trial(s) have no {RESULT_FILE_NAME} and are not "
                "in the results",
                "wait for the job to finish, or resume it",
            )
        )
    if directories.unreadable:
        warnings.append(
            _warning(
                "harbor_unreadable_result",
                f"{len(directories.unreadable)} trial(s) have a {RESULT_FILE_NAME} that is not a "
                "Harbor trial result and are not in the results",
                "restore the files or run these trials again",
            )
        )
    if copies:
        warnings.append(
            _warning(
                "harbor_duplicate_trial",
                f"{copies} trial(s) repeat the id of another trial and are counted once",
                "pass each job once",
            )
        )
    trials = _select(trials, agent, model)
    return HarborJobs(
        trials=tuple(trials),
        agent=trials[0].agent,
        model=trials[0].model,
        reward_key=_reward_key(trials, reward),
        warnings=tuple(warnings),
    )
