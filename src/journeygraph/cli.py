"""Thin command-line orchestration for JourneyGraph."""

from __future__ import annotations

import argparse
import shlex
import sys
import tempfile
from datetime import datetime
from importlib.resources import files
from pathlib import Path
from typing import Any, NoReturn

from journeygraph.analytics._payload import as_mapping
from journeygraph.analytics.rules import RulesError, evaluate_rules, parse_rules, summary_markdown
from journeygraph.api import (
    DEFAULT_MIN_SUPPORT,
    analyze_file,
    compare_files,
    compare_jobs,
    validate_file,
    write_analysis,
    write_comparison,
)
from journeygraph.exceptions import (
    CHECK_FAILED_EXIT_CODE,
    FileOperationError,
    JourneyGraphError,
    UsageError,
)
from journeygraph.ingestion import read_records
from journeygraph.ingestion.inspection import (
    DEFAULT_SAMPLE,
    inspect_records,
    render_draft,
    render_report,
)
from journeygraph.ingestion.mapping import FieldMapping
from journeygraph.ingestion.presets import describe_presets, load_preset, preset_text
from journeygraph.normalization import serialize_normalized_jsonl
from journeygraph.normalization.filters import TraceFilter, parse_outcomes, parse_timestamp
from journeygraph.reporting.compare_text import render_compare_markdown, render_compare_text
from journeygraph.reporting.serialize import serialize_analysis
from journeygraph.reporting.writer import write_text_file
from journeygraph.version import __version__

_FORMATS = (
    "auto",
    "jsonl",
    "csv",
    "parquet",
    "otlp-json",
    "otlp-jsonl",
    "otlp-proto",
    "otlp-proto-file",
    "atif",
)


def _add_format(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--format",
        dest="input_format",
        choices=_FORMATS,
        default="auto",
        help=(
            "input format (OTLP and ATIF formats must be selected explicitly; "
            "default: infer by extension)"
        ),
    )
    parser.add_argument(
        "--success-threshold",
        type=_reward_threshold,
        default=None,
        metavar="REWARD",
        help=(
            "atif only: a Harbor verifier reward at or above this value is a success (default: 1.0)"
        ),
    )
    parser.add_argument(
        "--atif-steps",
        choices=("inference", "tool-call"),
        default=None,
        help=(
            "atif only: an agent step is one model inference (default) or one tool call, as the "
            "PLE competition kit writes them"
        ),
    )


def _reward_threshold(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a number, got {value!r}") from None
    if parsed != parsed or parsed in (float("inf"), float("-inf")):
        raise argparse.ArgumentTypeError(f"expected a finite number, got {value!r}")
    return parsed


def _add_mapping(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--mapping",
        type=Path,
        metavar="FILE",
        help="TOML field mapping that converts JSONL, CSV, or Parquet records to canonical events",
    )
    group.add_argument(
        "--preset",
        metavar="NAME",
        help="packaged experimental field mapping (see `journeygraph presets`)",
    )


def _selected_mapping(args: argparse.Namespace) -> FieldMapping | Path | None:
    if args.preset is not None:
        return load_preset(args.preset)
    mapping: Path | None = args.mapping
    return mapping


def _add_metadata(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--allow-metadata-key",
        action="append",
        default=[],
        metavar="KEY",
        help="retain an additional safe operational metadata key (repeatable)",
    )


def _positive_int(value: str) -> int:
    try:
        parsed = int(value, 10)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a positive integer, got {value!r}") from None
    if parsed < 1:
        raise argparse.ArgumentTypeError(f"expected a positive integer, got {value!r}")
    return parsed


def _timestamp(value: str) -> datetime:
    try:
        return parse_timestamp(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def _trace_filter(parser: argparse.ArgumentParser, args: argparse.Namespace) -> TraceFilter:
    outcomes = None
    if args.outcome:
        try:
            outcomes = parse_outcomes(args.outcome)
        except ValueError as error:
            parser.error(f"argument --outcome: {error}")
    return TraceFilter(outcomes=outcomes, since=args.since, until=args.until)


def _add_analysis_options(parser: argparse.ArgumentParser) -> None:
    parser.set_defaults(analysis_parser=parser)
    _add_format(parser)
    _add_mapping(parser)
    _add_metadata(parser)
    parser.add_argument(
        "--cohort-key",
        default="cohort",
        metavar="KEY",
        help="allowlisted metadata key used to segment traces (default: cohort)",
    )
    parser.add_argument(
        "--min-support",
        type=_positive_int,
        default=DEFAULT_MIN_SUPPORT,
        metavar="N",
        help=(
            "minimum traces or events behind a ranked finding "
            f"(positive integer; default: {DEFAULT_MIN_SUPPORT})"
        ),
    )
    parser.add_argument(
        "--outcome",
        action="append",
        default=[],
        metavar="OUTCOMES",
        help=(
            "keep only traces with these reconciled outcomes, comma-separated or repeated "
            "(success, failure, handoff, dropoff, unknown)"
        ),
    )
    parser.add_argument(
        "--since",
        type=_timestamp,
        metavar="TIMESTAMP",
        help="keep traces whose first event is at or after this ISO 8601 time (with offset or Z)",
    )
    parser.add_argument(
        "--until",
        type=_timestamp,
        metavar="TIMESTAMP",
        help="keep traces whose first event is before this ISO 8601 time (with offset or Z)",
    )


def build_parser() -> argparse.ArgumentParser:
    """Build the complete public CLI parser."""

    parser = argparse.ArgumentParser(
        prog="journeygraph",
        description=(
            "Compare AI agent runs between versions: what changed in paths, tool calls, "
            "errors, cost, and outcomes. Local-first graph analytics for agent traces and "
            "event data."
        ),
        epilog=(
            "Formats: jsonl, csv, parquet, otlp-json, otlp-jsonl, otlp-proto, otlp-proto-file, "
            "atif. "
            "Analyze/demo artifacts: "
            "analysis.json, normalized.jsonl, report.html, graph.svg. Diff artifacts: "
            "diff.json, diff.html. Compare reads Harbor job directories and writes no files "
            "unless asked. "
            "Exit codes: 0 success, 1 internal error, 2 validation/format/usage, 3 I/O, "
            "4 output conflict, 5 check rules failed."
        ),
    )
    parser.add_argument("--version", action="version", version=f"JourneyGraph {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    validate = subparsers.add_parser(
        "validate",
        help="validate and privacy-filter an input file",
        description="Validate canonical events or a supported trace export without analyzing it.",
    )
    validate.add_argument(
        "input", type=Path, help="local input file (a directory for --format atif)"
    )
    _add_format(validate)
    _add_mapping(validate)
    _add_metadata(validate)
    validate.add_argument(
        "--normalized-out",
        type=Path,
        help="optional canonical JSONL output path",
    )
    validate.add_argument(
        "--force", action="store_true", help="replace the explicit normalized output file"
    )
    validate.set_defaults(handler=_run_validate)

    analyze = subparsers.add_parser(
        "analyze",
        help="analyze a file and write JSON, HTML, SVG, and normalized output",
        description="Build a deterministic aggregate journey graph and local analytical report.",
    )
    analyze.add_argument("input", type=Path, help="local input file")
    analyze.add_argument(
        "--output-dir", type=Path, required=True, help="destination directory for fixed artifacts"
    )
    _add_analysis_options(analyze)
    analyze.add_argument(
        "--force", action="store_true", help="write fixed artifacts into a non-empty directory"
    )
    analyze.set_defaults(handler=_run_analyze)

    compare = subparsers.add_parser(
        "compare",
        help="compare two Harbor jobs: what changed, and is it real or noise",
        description=(
            "Compare the success, cost, agent time, and tokens of two Harbor jobs over the tasks "
            "both ran, with a verdict for each: changed, possible change, or can't tell."
        ),
    )
    compare.add_argument(
        "baseline", type=Path, help="job directory of the old version, or a directory of its jobs"
    )
    compare.add_argument(
        "candidate", type=Path, help="job directory of the new version, or a directory of its jobs"
    )
    compare.add_argument(
        "--agent", metavar="NAME", help="agent to compare when a job has trials of several"
    )
    compare.add_argument(
        "--model",
        metavar="NAME",
        help="model to compare when a job has trials of several (the provider may be left out)",
    )
    compare.add_argument(
        "--reward",
        metavar="KEY",
        help="verifier reward that is the result (default: reward, or the only one)",
    )
    compare.add_argument(
        "--json", dest="json_out", type=Path, metavar="PATH", help="also write the comparison JSON"
    )
    compare.add_argument(
        "--markdown",
        dest="markdown_out",
        type=Path,
        metavar="PATH",
        help="also write the table and notes as Markdown",
    )
    compare.add_argument(
        "--force", action="store_true", help="replace existing --json and --markdown files"
    )
    compare.set_defaults(handler=_run_compare)

    diff = subparsers.add_parser(
        "diff",
        help="compare a baseline and a candidate export and write diff.json and diff.html",
        description=(
            "Analyze two local files with identical options and report observed differences "
            "in outcomes, categories, transitions, path variants, and metrics."
        ),
    )
    diff.add_argument("baseline", type=Path, help="baseline local input file")
    diff.add_argument("candidate", type=Path, help="candidate local input file")
    diff.add_argument(
        "--output-dir", type=Path, required=True, help="destination directory for fixed artifacts"
    )
    _add_analysis_options(diff)
    diff.add_argument(
        "--force", action="store_true", help="write fixed artifacts into a non-empty directory"
    )
    diff.set_defaults(handler=_run_diff)

    check = subparsers.add_parser(
        "check",
        help="evaluate journey-level rules from a TOML file; exit 5 when any rule fails",
        description=(
            "Analyze a file and evaluate thresholds, plus regression limits against an optional "
            "baseline. Prints one line per rule."
        ),
    )
    check.add_argument("input", type=Path, help="local input file to check")
    check.add_argument("--rules", type=Path, required=True, help="TOML rules file")
    check.add_argument(
        "--baseline", type=Path, help="baseline local input file for [regressions] rules"
    )
    check.add_argument(
        "--summary-md", type=Path, metavar="PATH", help="also write a Markdown summary table"
    )
    _add_analysis_options(check)
    check.add_argument("--force", action="store_true", help="replace an existing --summary-md file")
    check.set_defaults(handler=_run_check)

    inspect = subparsers.add_parser(
        "inspect",
        help="describe the fields of a JSONL, CSV, or Parquet export and draft a field mapping",
        description=(
            "Profile a sample of records by path, type, and shape without printing values, "
            "and optionally write a draft TOML field mapping for review."
        ),
    )
    inspect.add_argument("input", type=Path, help="local input file")
    inspect.add_argument(
        "--format",
        dest="input_format",
        choices=("auto", "jsonl", "csv", "parquet"),
        default="auto",
        help="input format (default: infer by extension)",
    )
    inspect.add_argument(
        "--sample",
        type=_positive_int,
        default=DEFAULT_SAMPLE,
        metavar="N",
        help=f"inspect the first N records (default: {DEFAULT_SAMPLE})",
    )
    inspect.add_argument(
        "--mapping-out", type=Path, metavar="PATH", help="write a draft TOML field mapping"
    )
    inspect.add_argument(
        "--show-values",
        action="store_true",
        help=(
            "also list short identifier-like tokens of suggested status, outcome, and "
            "operation_type fields and draft value maps from them"
        ),
    )
    inspect.add_argument("--force", action="store_true", help="replace an existing --mapping-out")
    inspect.set_defaults(handler=_run_inspect)

    presets = subparsers.add_parser(
        "presets",
        help="list packaged experimental field-mapping presets",
        description="List packaged presets for documented vendor export shapes, or print one.",
    )
    presets.add_argument("--show", metavar="NAME", help="print the TOML of one preset")
    presets.set_defaults(handler=_run_presets)

    demo = subparsers.add_parser(
        "demo",
        help="generate and analyze deterministic synthetic AI-agent traces",
        description=(
            "Create a complete local report from packaged synthetic data; no network is used."
        ),
    )
    demo.add_argument(
        "--output-dir",
        type=Path,
        default=Path("journeygraph-demo"),
        help="destination directory (default: journeygraph-demo)",
    )
    demo.add_argument(
        "--force", action="store_true", help="write fixed artifacts into a non-empty directory"
    )
    demo.set_defaults(handler=_run_demo)
    return parser


def _print_warnings(warnings: tuple[object, ...]) -> None:
    for warning in warnings:
        formatter = getattr(warning, "format", None)
        text = formatter() if callable(formatter) else str(warning)
        print(f"warning: {text}")


def _run_validate(args: argparse.Namespace) -> int:
    dataset = validate_file(
        args.input,
        input_format=args.input_format,
        allow_metadata_keys=args.allow_metadata_key,
        mapping=_selected_mapping(args),
        success_threshold=args.success_threshold,
        atif_steps=args.atif_steps,
    )
    if args.normalized_out is not None:
        write_text_file(
            args.normalized_out,
            serialize_normalized_jsonl(dataset),
            force=args.force,
            input_path=args.input,
        )
        print(f"normalized output: {args.normalized_out}")
    print(
        f"valid: {len(dataset.events)} event(s), {len(dataset.traces)} trace(s), "
        f"{len(dataset.warnings)} warning(s)"
    )
    _print_warnings(dataset.warnings)
    return 0


def _run_analyze(args: argparse.Namespace) -> int:
    analysis = analyze_file(
        args.input,
        input_format=args.input_format,
        cohort_key=args.cohort_key,
        allow_metadata_keys=args.allow_metadata_key,
        min_support=args.min_support,
        trace_filter=args.trace_filter,
        mapping=_selected_mapping(args),
        success_threshold=args.success_threshold,
        atif_steps=args.atif_steps,
    )
    artifacts = write_analysis(analysis, args.output_dir, force=args.force)
    print(
        f"analyzed: {len(analysis.dataset.events)} event(s), "
        f"{len(analysis.dataset.traces)} trace(s)"
    )
    print(f"analysis JSON: {artifacts.analysis_json}")
    print(f"HTML report: {artifacts.html_report}")
    print(f"SVG graph: {artifacts.svg_graph}")
    _print_warnings(analysis.dataset.warnings)
    return 0


def _run_inspect(args: argparse.Namespace) -> int:
    records = read_records(args.input, args.input_format, canonical=False)
    inspection = inspect_records(records, sample=args.sample, show_values=args.show_values)
    print(render_report(inspection), end="")
    if args.mapping_out is not None:
        write_text_file(
            args.mapping_out, render_draft(inspection), force=args.force, input_path=args.input
        )
        print(f"draft mapping: {args.mapping_out}")
    return 0


def _run_presets(args: argparse.Namespace) -> int:
    print(preset_text(args.show) if args.show else describe_presets(), end="")
    return 0


def _run_demo(args: argparse.Namespace) -> int:
    demo_text = files("journeygraph.data").joinpath("demo.jsonl").read_text(encoding="utf-8")
    with tempfile.TemporaryDirectory(prefix="journeygraph-demo-") as temporary:
        input_path = Path(temporary) / "demo.jsonl"
        input_path.write_text(demo_text, encoding="utf-8")
        analysis = analyze_file(input_path, input_format="jsonl", cohort_key="cohort")
    artifacts = write_analysis(
        analysis,
        args.output_dir,
        force=args.force,
        extra_files={"demo-traces.jsonl": demo_text},
    )
    print(
        f"demo complete: {len(analysis.dataset.events)} event(s), "
        f"{len(analysis.dataset.traces)} trace(s)"
    )
    print(f"synthetic input: {artifacts.extra_files[0]}")
    print(f"analysis JSON: {artifacts.analysis_json}")
    print(f"HTML report: {artifacts.html_report}")
    print(f"SVG graph: {artifacts.svg_graph}")
    return 0


def _analysis_options(args: argparse.Namespace) -> dict[str, Any]:
    return {
        "input_format": args.input_format,
        "cohort_key": args.cohort_key,
        "allow_metadata_keys": args.allow_metadata_key,
        "min_support": args.min_support,
        "trace_filter": args.trace_filter,
        "mapping": _selected_mapping(args),
        "success_threshold": args.success_threshold,
        "atif_steps": args.atif_steps,
    }


def _run_compare(args: argparse.Namespace) -> int:
    if args.json_out is not None and args.json_out == args.markdown_out:
        raise UsageError("--json and --markdown need different paths")
    payload = compare_jobs(
        args.baseline, args.candidate, agent=args.agent, model=args.model, reward=args.reward
    )
    print(render_compare_text(payload), end="")
    sides = (as_mapping(payload["baseline"]), as_mapping(payload["candidate"]))
    # `diff` reads every agent below its paths, so it cannot follow a selection.
    if args.agent is None and args.model is None and all(side["trajectories"] for side in sides):
        paths = " ".join(shlex.quote(path.as_posix()) for path in (args.baseline, args.candidate))
        print("\nTo see which steps changed:")
        print(f"  journeygraph diff {paths} --format atif --cohort-key workflow --output-dir diff")
    if args.json_out is not None:
        write_text_file(args.json_out, serialize_analysis(payload), force=args.force)
        print(f"JSON: {args.json_out}")
    if args.markdown_out is not None:
        write_text_file(args.markdown_out, render_compare_markdown(payload), force=args.force)
        print(f"Markdown: {args.markdown_out}")
    return 0


def _run_diff(args: argparse.Namespace) -> int:
    comparison = compare_files(args.baseline, args.candidate, **_analysis_options(args))
    diff_json, diff_html = write_comparison(comparison, args.output_dir, force=args.force)
    print(
        f"compared: {len(comparison.baseline.dataset.traces)} baseline trace(s), "
        f"{len(comparison.candidate.dataset.traces)} candidate trace(s)"
    )
    # Trials left out of one side change what the comparison means, so they are named here; other
    # warnings are per trace and stay with ``validate`` and ``analyze``.
    for side, analysis in (
        ("baseline", comparison.baseline),
        ("candidate", comparison.candidate),
    ):
        for warning in analysis.dataset.warnings:
            if warning.code == "atif_missing_trajectory":
                print(f"warning: {side}: {warning.format()}")
    changes = comparison.diff.get("changes", [])
    for change in changes if isinstance(changes, list) else []:
        print(f"change: {change['statement']}")
    print(f"diff JSON: {diff_json}")
    print(f"HTML report: {diff_html}")
    return 0


def _run_check(args: argparse.Namespace) -> int:
    try:
        rules = parse_rules(args.rules.read_text(encoding="utf-8"))
    except OSError as error:
        raise FileOperationError(
            f"cannot read rules file {args.rules}: {error.strerror or error}"
        ) from error
    except (UnicodeDecodeError, RulesError) as error:
        raise UsageError(f"invalid rules file {args.rules}: {error}") from error
    if rules.needs_baseline and args.baseline is None:
        raise UsageError("[regressions] rules require --baseline")
    options = _analysis_options(args)
    report = analyze_file(args.input, **options).report
    baseline = analyze_file(args.baseline, **options).report if args.baseline else None
    results = evaluate_rules(rules, report, baseline)
    for result in results:
        print(f"{'PASS' if result.passed else 'FAIL'} {result.name}: {result.message}")
    failed = sum(1 for result in results if not result.passed)
    print(f"check: {len(results) - failed} of {len(results)} rule(s) passed")
    if args.summary_md is not None:
        write_text_file(
            args.summary_md, summary_markdown(results), force=args.force, input_path=args.input
        )
        print(f"summary: {args.summary_md}")
    return CHECK_FAILED_EXIT_CODE if failed else 0


def _unexpected(error: Exception) -> NoReturn:
    print(
        f"error: unexpected internal failure ({type(error).__name__}). "
        "Please report this with the command and a minimal sanitized input.",
        file=sys.stderr,
    )
    raise SystemExit(1)


def main(argv: list[str] | None = None) -> int:
    """Run the CLI and map expected failures to documented exit codes."""

    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "command", None) in {"analyze", "diff", "check"}:
        args.trace_filter = _trace_filter(args.analysis_parser, args)
    try:
        handler = args.handler
        return int(handler(args))
    except JourneyGraphError as error:
        print(f"error: {error}", file=sys.stderr)
        return error.exit_code
    except (KeyboardInterrupt, BrokenPipeError):
        return 1
    except Exception as error:  # A stable CLI boundary must not expose local tracebacks.
        _unexpected(error)
