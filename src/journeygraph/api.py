"""Documented composition API for local validation, analysis, and reporting."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from journeygraph.analytics import DEFAULT_MIN_SUPPORT, analyze_dataset
from journeygraph.analytics._payload import as_int, as_items, as_mapping
from journeygraph.analytics.compare import compare_analyses
from journeygraph.analytics.jobs import compare_trials
from journeygraph.domain.models import Issue, NormalizedDataset
from journeygraph.exceptions import UsageError
from journeygraph.ingestion import read_records
from journeygraph.ingestion.atif import ATIF_STEP_MODES, read_atif
from journeygraph.ingestion.harbor import HarborJobs, check_selection, read_harbor_jobs
from journeygraph.ingestion.mapping import (
    FieldMapping,
    apply_mapping,
    ignored_fields_warning,
    load_mapping,
)
from journeygraph.ingestion.presets import load_preset
from journeygraph.normalization import normalize_records
from journeygraph.normalization.filters import TraceFilter, describe_filter, filter_dataset
from journeygraph.normalization.privacy import normalize_metadata_key
from journeygraph.reporting import AnalysisArtifacts, write_analysis_artifacts
from journeygraph.reporting.diff_html import render_diff_html
from journeygraph.reporting.serialize import serialize_analysis
from journeygraph.reporting.writer import write_artifact_set
from journeygraph.version import __version__


@dataclass(frozen=True, slots=True)
class Analysis:
    """One in-memory deterministic analysis and its normalized source dataset."""

    dataset: NormalizedDataset
    report: Mapping[str, object]
    input_path: Path


def _selected_format(input_path: str | Path, input_format: str) -> str:
    if input_format != "auto":
        return input_format
    suffix = Path(input_path).suffix.casefold()
    return {
        ".jsonl": "jsonl",
        ".ndjson": "jsonl",
        ".csv": "csv",
        ".parquet": "parquet",
        ".pq": "parquet",
    }.get(suffix, "auto")


def _resolve_mapping(mapping: FieldMapping | str | Path | None) -> FieldMapping | None:
    if mapping is None or isinstance(mapping, FieldMapping):
        return mapping
    return load_mapping(mapping)


def validate_file(
    input_path: str | Path,
    *,
    input_format: str = "auto",
    allow_metadata_keys: Iterable[str] = (),
    mapping: FieldMapping | str | Path | None = None,
    success_threshold: float | None = None,
    atif_steps: str | None = None,
) -> NormalizedDataset:
    """Read and validate a local input file without writing output.

    ``mapping`` (a :class:`FieldMapping` or the path of a TOML mapping file) converts arbitrary
    JSON Lines, CSV, or Parquet records to canonical events before validation.
    ``success_threshold`` applies to ``atif`` input only: a Harbor verifier reward at or above
    it is a success (default ``1.0``). ``atif_steps`` (``atif`` only) is ``"inference"`` (default)
    or ``"tool-call"`` for trajectories that record one tool call per agent step.
    """

    field_mapping = _resolve_mapping(mapping)
    selected_format = _selected_format(input_path, input_format)
    if field_mapping is not None and selected_format.startswith("otlp"):
        raise UsageError("--mapping cannot be combined with an OTLP input format")
    if field_mapping is not None and selected_format == "atif":
        raise UsageError("--mapping cannot be combined with an ATIF input format")
    if success_threshold is not None and selected_format != "atif":
        raise UsageError("--success-threshold applies only to --format atif")
    if atif_steps is not None and selected_format != "atif":
        raise UsageError("--atif-steps applies only to --format atif")
    if atif_steps is not None and atif_steps not in ATIF_STEP_MODES:
        raise UsageError(f"--atif-steps must be one of {', '.join(ATIF_STEP_MODES)}")
    importer_warnings: tuple[Issue, ...] = ()
    if selected_format == "atif":
        imported = read_atif(
            input_path,
            success_threshold=1.0 if success_threshold is None else success_threshold,
            step_mode=atif_steps or "inference",
        )
        records, importer_warnings = imported.records, imported.warnings
    else:
        records = read_records(input_path, input_format, canonical=field_mapping is None)
    ignored = 0
    if field_mapping is not None:
        mapped = apply_mapping(records, field_mapping)
        records, ignored = mapped.records, mapped.ignored_path_count
    dataset = normalize_records(
        records,
        input_format=selected_format,
        allow_metadata_keys=allow_metadata_keys,
    )
    extra_warnings = (*importer_warnings, *((ignored_fields_warning(ignored),) if ignored else ()))
    if extra_warnings:
        warnings = sorted(
            {*dataset.warnings, *extra_warnings},
            key=lambda issue: (
                issue.severity,
                issue.code,
                issue.location,
                issue.message,
                issue.hint,
            ),
        )
        dataset = replace(dataset, warnings=tuple(warnings))
    return dataset


def analyze_file(
    input_path: str | Path,
    *,
    input_format: str = "auto",
    cohort_key: str | None = "cohort",
    allow_metadata_keys: Iterable[str] = (),
    min_support: int = DEFAULT_MIN_SUPPORT,
    trace_filter: TraceFilter | None = None,
    mapping: FieldMapping | str | Path | None = None,
    success_threshold: float | None = None,
    atif_steps: str | None = None,
) -> Analysis:
    """Validate, optionally filter, and analyze one local file with no filesystem output."""

    resolved_input_path = Path(input_path).resolve()
    retained_keys = tuple(allow_metadata_keys)
    normalized_cohort_key = normalize_metadata_key(cohort_key) if cohort_key is not None else None
    if normalized_cohort_key is not None and normalized_cohort_key not in retained_keys:
        retained_keys = (*retained_keys, normalized_cohort_key)
    dataset = validate_file(
        resolved_input_path,
        input_format=input_format,
        allow_metadata_keys=retained_keys,
        mapping=mapping,
        success_threshold=success_threshold,
        atif_steps=atif_steps,
    )
    selected = trace_filter or TraceFilter()
    filters = describe_filter(selected, len(dataset.traces))
    dataset = filter_dataset(dataset, selected)
    report = analyze_dataset(
        dataset,
        cohort_key=normalized_cohort_key,
        tool_version=__version__,
        min_support=min_support,
        filters=filters,
    )
    return Analysis(dataset=dataset, report=report, input_path=resolved_input_path)


def write_analysis(
    analysis: Analysis,
    output_dir: str | Path,
    *,
    force: bool = False,
    extra_files: Mapping[str, str] | None = None,
) -> AnalysisArtifacts:
    """Publish JSON, canonical JSONL, HTML, SVG, and optional fixed-name artifacts."""

    return write_analysis_artifacts(
        analysis.report,
        analysis.dataset,
        output_dir,
        force=force,
        extra_files=extra_files,
        input_path=analysis.input_path,
    )


__all__ = [
    "DEFAULT_MIN_SUPPORT",
    "Analysis",
    "Comparison",
    "FieldMapping",
    "TraceFilter",
    "analyze_file",
    "compare_files",
    "compare_jobs",
    "load_mapping",
    "load_preset",
    "validate_file",
    "write_analysis",
    "write_comparison",
]


@dataclass(frozen=True, slots=True)
class Comparison:
    """Two analyses produced with identical options and their comparison payload."""

    baseline: Analysis
    candidate: Analysis
    diff: Mapping[str, object]


def compare_files(
    baseline_path: str | Path,
    candidate_path: str | Path,
    *,
    input_format: str = "auto",
    cohort_key: str | None = "cohort",
    allow_metadata_keys: Iterable[str] = (),
    min_support: int = DEFAULT_MIN_SUPPORT,
    trace_filter: TraceFilter | None = None,
    mapping: FieldMapping | str | Path | None = None,
    success_threshold: float | None = None,
    atif_steps: str | None = None,
) -> Comparison:
    """Analyze two local files with the same options and compare them."""

    options: dict[str, Any] = {
        "input_format": input_format,
        "cohort_key": cohort_key,
        "allow_metadata_keys": tuple(allow_metadata_keys),
        "min_support": min_support,
        "trace_filter": trace_filter,
        "mapping": _resolve_mapping(mapping),
        "success_threshold": success_threshold,
        "atif_steps": atif_steps,
    }
    baseline = analyze_file(baseline_path, **options)
    candidate = analyze_file(candidate_path, **options)
    diff = compare_analyses(baseline.report, candidate.report, min_support=min_support)
    return Comparison(baseline=baseline, candidate=candidate, diff=diff)


def write_comparison(
    comparison: Comparison, output_dir: str | Path, *, force: bool = False
) -> tuple[Path, ...]:
    """Publish ``diff.json`` and ``diff.html``."""

    rendered = {
        "diff.json": serialize_analysis(comparison.diff),
        "diff.html": render_diff_html(comparison.diff),
    }
    return write_artifact_set(
        rendered,
        output_dir,
        force=force,
        input_paths=(comparison.baseline.input_path, comparison.candidate.input_path),
    )


def _job_names(*paths: str | Path) -> list[str]:
    """Directory names of the jobs, with their parent's when they are the same."""

    absolute = [Path(path).resolve() for path in paths]
    names = [path.name or str(path) for path in absolute]
    if len(set(names)) < len(names):
        names = [f"{path.parent.name}/{path.name}" for path in absolute]
    return names


def _shared_reward(baseline: HarborJobs, candidate: HarborJobs) -> str | None:
    keys = {side.reward_key for side in (baseline, candidate)} - {None}
    if len(keys) > 1:
        raise UsageError(
            "the two jobs have different rewards; choose one that both have with --reward"
        )
    return next(iter(keys), None)


def _nothing_to_compare(compared: Mapping[str, object]) -> UsageError:
    """Every task is on one side only, or has no trial that counts on one of them."""

    left_out = as_items(as_mapping(compared["tasks"])["left_out"])
    sides = []
    for name in ("baseline", "candidate"):
        ran = [task for task in left_out if as_int(as_mapping(task[name])["trials"])]
        counted = sum(as_int(as_mapping(task[name])["counted"]) > 0 for task in ran)
        sides.append(f"the {name} has {len(ran)} task(s), {counted} with a trial that counts")
    return UsageError(
        f"no task has a trial that counts in both jobs: {'; '.join(sides)}. Compare jobs that ran "
        "the same tasks of the same dataset, and check why trials do not count"
    )


def compare_jobs(
    baseline_path: str | Path,
    candidate_path: str | Path,
    *,
    agent: str | None = None,
    model: str | None = None,
    reward: str | None = None,
) -> dict[str, object]:
    """Compare the trials of two Harbor job directories and return the comparison payload.

    ``agent`` and ``model`` choose the trials of a job that holds several; ``reward`` names the
    verifier's reward that is the result.
    """

    paths = (baseline_path, candidate_path)
    baseline, candidate = (
        read_harbor_jobs(path, agent=agent, model=model, reward=reward) for path in paths
    )
    check_selection((baseline, candidate), agent, model)
    compared = compare_trials(
        baseline.trials, candidate.trials, reward_key=_shared_reward(baseline, candidate)
    )
    if not as_mapping(compared["tasks"])["common"]:
        raise _nothing_to_compare(compared)
    sides = {"baseline": baseline, "candidate": candidate}
    described = {
        name: {
            **as_mapping(compared[name]),
            "name": job_name,
            "agent": side.agent,
            "agent_versions": sorted(
                {trial.agent_version for trial in side.trials if trial.agent_version is not None}
            ),
            "model": side.model,
            "trajectories": sum(trial.has_trajectory for trial in side.trials),
        }
        for (name, side), job_name in zip(sides.items(), _job_names(*paths), strict=True)
    }
    return {
        **compared,
        **described,
        "tool_version": __version__,
        "warnings": [
            {"side": name, "code": issue.code, "message": issue.message, "hint": issue.hint}
            for name, side in sides.items()
            for issue in side.warnings
        ],
    }
