from __future__ import annotations

import csv
import json
import os
from contextlib import chdir
from pathlib import Path
from typing import Any

import pytest

from journeygraph.api import analyze_file, validate_file, write_analysis
from journeygraph.exceptions import FormatError, OutputConflictError, ValidationError
from journeygraph.ingestion import read_records


def _canonical_records() -> list[dict[str, object]]:
    return [
        {
            "schema_version": "1.0",
            "trace_id": "trace-format-equivalence",
            "step_id": "request-1",
            "parent_step_id": None,
            "timestamp": "2026-01-02T03:04:05.123456Z",
            "operation_type": "request",
            "component": "Public API",
            "duration_ms": "2.5",
            "status": "ok",
            "outcome": None,
            "input_tokens": "5",
            "output_tokens": "0",
            "cost_usd": "0.001",
            "metadata": {
                "cohort": "canary",
                "environment": "integration",
                "service": "edge",
            },
        },
        {
            "schema_version": "1.0",
            "trace_id": "trace-format-equivalence",
            "step_id": "tool-1",
            "parent_step_id": "request-1",
            "timestamp": "2026-01-02T03:04:05.126956Z",
            "operation_type": "tool",
            "component": "Catalog lookup",
            "duration_ms": "3.5",
            "status": "ok",
            "outcome": "success",
            "input_tokens": "8",
            "output_tokens": "13",
            "cost_usd": "0.004",
            "metadata": {
                "cohort": "canary",
                "environment": "integration",
                "service": "edge",
            },
        },
    ]


def _write_jsonl(path: Path, records: list[dict[str, object]]) -> None:
    content = "".join(f"{json.dumps(record, sort_keys=True)}\n" for record in records)
    path.write_text(content, encoding="utf-8")


def _write_csv(path: Path, records: list[dict[str, object]]) -> None:
    fieldnames = [
        "schema_version",
        "trace_id",
        "step_id",
        "parent_step_id",
        "timestamp",
        "operation_type",
        "component",
        "duration_ms",
        "status",
        "outcome",
        "input_tokens",
        "output_tokens",
        "cost_usd",
        "metadata.cohort",
        "metadata.environment",
        "metadata.service",
    ]
    with path.open("w", encoding="utf-8", newline="") as destination:
        writer = csv.DictWriter(destination, fieldnames=fieldnames)
        writer.writeheader()
        for record in records:
            metadata = record["metadata"]
            assert isinstance(metadata, dict)
            flattened = {key: value for key, value in record.items() if key != "metadata"}
            flattened.update({f"metadata.{key}": value for key, value in metadata.items()})
            writer.writerow(flattened)


def _dataset_meaning(dataset: Any) -> tuple[object, ...]:
    return (
        [event.to_dict() for event in dataset.events],
        [
            (
                trace.trace_id,
                trace.outcome,
                trace.outcome_source,
                tuple(event.step_id for event in trace.events),
            )
            for trace in dataset.traces
        ],
        [warning.to_dict() for warning in dataset.warnings],
        dataset.input_record_count,
    )


def test_jsonl_and_csv_produce_equivalent_normalized_datasets(tmp_path: Path) -> None:
    # Arrange
    records = _canonical_records()
    jsonl_path = tmp_path / "journey.jsonl"
    csv_path = tmp_path / "journey.csv"
    _write_jsonl(jsonl_path, records)
    _write_csv(csv_path, records)

    # Act
    jsonl_dataset = validate_file(jsonl_path, input_format="jsonl")
    csv_dataset = validate_file(csv_path, input_format="csv")

    # Assert
    assert jsonl_dataset.input_format == "jsonl"
    assert csv_dataset.input_format == "csv"
    assert _dataset_meaning(jsonl_dataset) == _dataset_meaning(csv_dataset)


def test_real_parquet_round_trip_matches_jsonl_when_pyarrow_is_installed(
    tmp_path: Path,
) -> None:
    # Arrange
    pyarrow = pytest.importorskip("pyarrow", reason="Parquet support is optional")
    parquet = pytest.importorskip("pyarrow.parquet", reason="Parquet support is optional")
    records = _canonical_records()
    jsonl_path = tmp_path / "journey.jsonl"
    parquet_path = tmp_path / "journey.parquet"
    _write_jsonl(jsonl_path, records)
    parquet.write_table(pyarrow.Table.from_pylist(records), parquet_path)

    # Act
    jsonl_dataset = validate_file(jsonl_path, input_format="jsonl")
    parquet_dataset = validate_file(parquet_path, input_format="parquet")

    # Assert
    assert parquet_dataset.input_format == "parquet"
    assert _dataset_meaning(parquet_dataset) == _dataset_meaning(jsonl_dataset)


@pytest.mark.parametrize(
    ("unit", "raw_timestamp", "expected_ns", "expected_timestamp"),
    [
        ("s", 1_767_225_600, 1_767_225_600_000_000_000, "2026-01-01T00:00:00.000000Z"),
        (
            "ms",
            1_767_225_600_123,
            1_767_225_600_123_000_000,
            "2026-01-01T00:00:00.123000Z",
        ),
        (
            "us",
            1_767_225_600_123_456,
            1_767_225_600_123_456_000,
            "2026-01-01T00:00:00.123456Z",
        ),
        (
            "ns",
            1_767_225_600_123_456_789,
            1_767_225_600_123_456_789,
            "2026-01-01T00:00:00.123456789Z",
        ),
        ("ns", -1, -1, "1969-12-31T23:59:59.999999999Z"),
    ],
)
def test_real_parquet_timestamp_preserves_epoch_units_and_submicrosecond_precision(
    tmp_path: Path,
    unit: str,
    raw_timestamp: int,
    expected_ns: int,
    expected_timestamp: str,
) -> None:
    # Arrange
    pyarrow = pytest.importorskip("pyarrow", reason="Parquet support is optional")
    parquet = pytest.importorskip("pyarrow.parquet", reason="Parquet support is optional")
    parquet_path = tmp_path / f"timestamp-{unit}.parquet"
    table = pyarrow.table(
        {
            "schema_version": ["1.0"],
            "trace_id": [f"trace-{unit}"],
            "step_id": ["step-1"],
            "timestamp": pyarrow.array(
                [raw_timestamp], type=pyarrow.timestamp(unit, tz="Asia/Kolkata")
            ),
            "operation_type": ["request"],
            "component": ["Parquet timestamp"],
            "duration_ms": [1],
            "status": ["ok"],
            "outcome": ["success"],
        }
    )
    parquet.write_table(table, parquet_path)

    # Act
    source_records = read_records(parquet_path, input_format="parquet")
    dataset = validate_file(parquet_path, input_format="parquet")

    # Assert
    assert len(source_records) == 1
    assert source_records[0].timestamp_ns == expected_ns
    assert len(dataset.events) == 1
    assert dataset.events[0].timestamp_ns == expected_ns
    assert dataset.events[0].to_dict()["timestamp"] == expected_timestamp


def test_parquet_row_conversion_failure_is_an_actionable_format_error(
    tmp_path: Path,
) -> None:
    # Arrange
    pyarrow = pytest.importorskip("pyarrow", reason="Parquet support is optional")
    parquet = pytest.importorskip("pyarrow.parquet", reason="Parquet support is optional")
    parquet_path = tmp_path / "invalid-timezone.parquet"
    table = pyarrow.table(
        {
            "schema_version": ["1.0"],
            "trace_id": ["trace-invalid-timezone"],
            "step_id": ["step-1"],
            "timestamp": pyarrow.array(
                [1_767_225_600_000_000_123],
                type=pyarrow.timestamp("ns", tz="Mars/Olympus"),
            ),
            "operation_type": ["request"],
            "component": ["Invalid timezone"],
            "duration_ms": [1],
            "status": ["ok"],
        }
    )
    parquet.write_table(table, parquet_path)

    # Act
    with pytest.raises(FormatError) as exc_info:
        validate_file(parquet_path, input_format="parquet")

    # Assert
    message = str(exc_info.value)
    assert "[invalid_parquet_values]" in message
    assert "row" in message.lower()
    assert "Fix:" in message


def test_parquet_with_wrong_schema_reports_required_columns_when_pyarrow_is_installed(
    tmp_path: Path,
) -> None:
    # Arrange
    pyarrow = pytest.importorskip("pyarrow", reason="Parquet support is optional")
    parquet = pytest.importorskip("pyarrow.parquet", reason="Parquet support is optional")
    parquet_path = tmp_path / "wrong-schema.parquet"
    parquet.write_table(pyarrow.table({"unexpected": ["value"]}), parquet_path)

    # Act
    with pytest.raises(Exception) as exc_info:
        validate_file(parquet_path, input_format="parquet")

    # Assert
    message = str(exc_info.value)
    assert exc_info.type.__name__ == "FormatError"
    assert "[missing_parquet_columns]" in message
    assert "schema_version" in message
    assert "trace_id" in message
    assert "Fix:" in message


def test_canonical_artifact_can_be_reimported_without_changing_meaning(tmp_path: Path) -> None:
    # Arrange
    input_path = tmp_path / "source.jsonl"
    output_dir = tmp_path / "analysis"
    _write_jsonl(input_path, _canonical_records())
    analysis = analyze_file(input_path, input_format="jsonl")

    # Act
    artifacts = write_analysis(analysis, output_dir)
    reimported = validate_file(artifacts.normalized_jsonl, input_format="jsonl")

    # Assert
    assert artifacts.normalized_jsonl.is_file()
    assert _dataset_meaning(reimported) == _dataset_meaning(analysis.dataset)


@pytest.mark.skipif(
    "MUTANT_UNDER_TEST" in os.environ,
    reason="mutmut requires a stable working directory while instrumented code runs",
)
def test_analysis_retains_canonical_input_path_across_working_directory_changes(
    tmp_path: Path,
) -> None:
    # Arrange
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    input_path = source_dir / "analysis.json"
    _write_jsonl(input_path, _canonical_records())
    original = input_path.read_bytes()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    relative_input_path = Path(os.path.relpath(input_path, start=Path.cwd()))
    analysis = analyze_file(relative_input_path, input_format="jsonl")

    # Act / Assert
    with chdir(elsewhere), pytest.raises(OutputConflictError, match="collision"):
        write_analysis(analysis, source_dir, force=True)
    assert input_path.read_bytes() == original


@pytest.mark.parametrize(
    ("content", "expected_code"),
    [
        (
            "schema_version,trace_id,step_id,timestamp,operation_type,component,duration_ms,status,status\n"
            "1.0,t,s,2026-01-01T00:00:00Z,request,start,1,ok,ok\n",
            "invalid_csv_header",
        ),
        (
            "schema_version,trace_id,step_id,timestamp,operation_type,component,duration_ms,status\n"
            "1.0,t,s,2026-01-01T00:00:00Z,request,start,1,ok,extra\n",
            "extra_csv_values",
        ),
    ],
)
def test_csv_rejects_ambiguous_or_overwide_rows(
    tmp_path: Path, content: str, expected_code: str
) -> None:
    # Arrange
    input_path = tmp_path / "invalid.csv"
    input_path.write_text(content, encoding="utf-8")

    # Act / Assert
    with pytest.raises(FormatError, match=expected_code):
        validate_file(input_path, input_format="csv")


@pytest.mark.parametrize(
    ("content", "expected_code"),
    [
        (b"\xff\xfe\x00", "invalid_utf8"),
        (
            b'{"schema_version":"1.0","trace_id":"t","step_id":"s",'
            b'"timestamp":"2026-01-01T00:00:00Z","operation_type":"request",'
            b'"component":"start","duration_ms":' + b"9" * 5_000 + b',"status":"ok"}\n',
            "invalid_json_value",
        ),
    ],
)
def test_jsonl_decode_failures_are_format_errors(
    tmp_path: Path, content: bytes, expected_code: str
) -> None:
    # Arrange
    input_path = tmp_path / "invalid.jsonl"
    input_path.write_bytes(content)

    # Act / Assert
    with pytest.raises(FormatError, match=expected_code):
        validate_file(input_path, input_format="jsonl")


_CSV_HEADER = (
    "schema_version,trace_id,step_id,timestamp,operation_type,duration_ms,status,component\n"
)


def _csv_row(step: str, component: str = "start") -> str:
    return f"1.0,t,{step},2026-01-01T00:00:00Z,request,1,ok,{component}\n"


@pytest.mark.parametrize("bad_component", ['"search', '"search"ing'])
def test_csv_quoting_errors_name_their_row_instead_of_swallowing_rows(
    tmp_path: Path, bad_component: str
) -> None:
    # Arrange: before strict parsing, an unclosed quote read the rest of the file into one cell.
    input_path = tmp_path / "quoting.csv"
    input_path.write_text(
        _CSV_HEADER + _csv_row("s1") + _csv_row("s2", bad_component) + _csv_row("s3"),
        encoding="utf-8",
    )

    # Act / Assert
    with pytest.raises(FormatError, match=r"\[malformed_csv\] row 3: "):
        validate_file(input_path, input_format="csv")


@pytest.mark.parametrize("canonical", [True, False])
def test_csv_skips_blank_rows_and_numbers_rows_as_a_spreadsheet_does(
    tmp_path: Path, canonical: bool
) -> None:
    # Arrange: rows 2 and 3 are blank, row 5 spans two lines, and row 7 holds only empty
    # cells, as spreadsheet exports write them.
    input_path = tmp_path / "spreadsheet.csv"
    input_path.write_text(
        _CSV_HEADER
        + "\n"
        + ",,,,,,,\n"
        + _csv_row("s1")
        + _csv_row("s2", '"two\nlines"')
        + _csv_row("s3")
        + ",,,,,,,,,,\n",
        encoding="utf-8",
    )

    # Act
    records = read_records(input_path, "csv", canonical=canonical)

    # Assert
    assert [record.location for record in records] == ["row 4", "row 5", "row 6"]
    assert [record.data["step_id"] for record in records] == ["s1", "s2", "s3"]
    assert records[1].data["component"] == "two\nlines"


def test_a_short_csv_row_leaves_its_last_columns_empty(tmp_path: Path) -> None:
    # Arrange
    input_path = tmp_path / "short.csv"
    input_path.write_text(
        _CSV_HEADER + "1.0,t,s1,2026-01-01T00:00:00Z,request,1,ok\n", encoding="utf-8"
    )

    # Act
    records = read_records(input_path, "csv")

    # Assert
    assert records[0].data["component"] is None


def _sparse_metadata_records() -> list[dict[str, object]]:
    """Records whose steps carry different metadata keys, as exported by most tracers."""

    records = _canonical_records()
    records[0]["metadata"] = {"service": "edge"}
    records[1]["metadata"] = {"cohort": "canary", "environment": "integration"}
    return records


@pytest.mark.parametrize("input_format", ["csv", "parquet"])
def test_metadata_keys_a_row_lacks_read_like_absent_json_keys(
    tmp_path: Path, input_format: str
) -> None:
    # Arrange: a CSV header and an Arrow struct give every row every key, so a row that lacks
    # one holds an empty cell or a null field.
    records = _sparse_metadata_records()
    jsonl_path = tmp_path / "journey.jsonl"
    other_path = tmp_path / f"journey.{input_format}"
    _write_jsonl(jsonl_path, records)
    if input_format == "csv":
        _write_csv(other_path, records)
    else:
        pyarrow = pytest.importorskip("pyarrow", reason="Parquet support is optional")
        parquet = pytest.importorskip("pyarrow.parquet", reason="Parquet support is optional")
        parquet.write_table(pyarrow.Table.from_pylist(records), other_path)

    # Act
    jsonl_dataset = validate_file(jsonl_path, input_format="jsonl")
    other_dataset = validate_file(other_path, input_format=input_format)

    # Assert
    assert [dict(event.metadata) for event in other_dataset.events] == [
        {"service": "edge"},
        {"cohort": "canary", "environment": "integration"},
    ]
    assert _dataset_meaning(other_dataset) == _dataset_meaning(jsonl_dataset)


def test_real_parquet_float32_values_read_as_their_shortest_decimal(tmp_path: Path) -> None:
    # Arrange: widening a float32 directly would read 0.1 as 0.10000000149011612.
    pyarrow = pytest.importorskip("pyarrow", reason="Parquet support is optional")
    parquet = pytest.importorskip("pyarrow.parquet", reason="Parquet support is optional")
    records = _canonical_records()
    for record in records:
        record.update(duration_ms=0.1, cost_usd=0.0123, score=0.85, input_tokens=None)
        record["metadata"] = {"cohort": "canary"}
    table = pyarrow.Table.from_pylist(records)
    for name in ("duration_ms", "cost_usd", "score"):
        index = table.schema.get_field_index(name)
        table = table.set_column(index, name, table.column(index).cast(pyarrow.float32()))
    raw = pyarrow.table(
        {
            "flat": pyarrow.array([0.1, None], pyarrow.float32()),
            "nested": pyarrow.array(
                [{"values": [0.7, None]}, None],
                pyarrow.struct([("values", pyarrow.large_list(pyarrow.float32()))]),
            ),
        }
    )
    path = tmp_path / "float32.parquet"
    raw_path = tmp_path / "raw.parquet"
    parquet.write_table(table, path)
    parquet.write_table(raw, raw_path)

    # Act
    dataset = validate_file(path, input_format="parquet")
    rows = [record.data for record in read_records(raw_path, "parquet", canonical=False)]

    # Assert
    event = dataset.events[0]
    assert (str(event.duration_ms), str(event.cost_usd), str(event.score)) == (
        "0.1",
        "0.0123",
        "0.85",
    )
    assert rows == [
        {"flat": 0.1, "nested": {"values": [0.7, None]}},
        {"flat": None, "nested": None},
    ]


def test_real_parquet_non_finite_float32_values_are_still_rejected(tmp_path: Path) -> None:
    # Arrange
    pyarrow = pytest.importorskip("pyarrow", reason="Parquet support is optional")
    parquet = pytest.importorskip("pyarrow.parquet", reason="Parquet support is optional")
    records = _canonical_records()
    table = pyarrow.Table.from_pylist(records)
    index = table.schema.get_field_index("duration_ms")
    table = table.set_column(
        index,
        "duration_ms",
        pyarrow.array([float("nan"), float("inf")], pyarrow.float32()),
    )
    path = tmp_path / "non-finite.parquet"
    parquet.write_table(table, path)

    # Act / Assert
    with pytest.raises(ValidationError) as caught:
        validate_file(path, input_format="parquet")
    assert [issue.location for issue in caught.value.issues] == [
        "row 1.duration_ms",
        "row 2.duration_ms",
    ]
