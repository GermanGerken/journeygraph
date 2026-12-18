"""Generic JSONL, CSV, optional Parquet, and OTLP/JSON readers."""

from __future__ import annotations

import csv
import importlib
import json
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from itertools import zip_longest
from pathlib import Path
from typing import Any, cast

from journeygraph.domain.models import SourceRecord
from journeygraph.exceptions import FileOperationError, FormatError
from journeygraph.ingestion.atif import read_atif
from journeygraph.ingestion.otlp import read_otlp_json, read_otlp_jsonl
from journeygraph.ingestion.otlp_proto import read_otlp_proto, read_otlp_proto_file

SUPPORTED_FORMATS = (
    "jsonl",
    "csv",
    "parquet",
    "otlp-json",
    "otlp-jsonl",
    "otlp-proto",
    "otlp-proto-file",
    "atif",
)
_CANONICAL_REQUIRED = frozenset(
    {
        "schema_version",
        "trace_id",
        "step_id",
        "timestamp",
        "operation_type",
        "component",
        "duration_ms",
        "status",
    }
)
_PARQUET_TIMESTAMP_NS_FACTORS = {
    "s": 1_000_000_000,
    "ms": 1_000_000,
    "us": 1_000,
    "ns": 1,
}


def detect_format(path: Path) -> str:
    """Detect only unambiguous generic formats; OTLP JSON remains explicit."""

    suffix = path.suffix.casefold()
    if suffix in {".jsonl", ".ndjson"}:
        return "jsonl"
    if suffix == ".csv":
        return "csv"
    if suffix in {".parquet", ".pq"}:
        return "parquet"
    raise FormatError(
        f"cannot infer input format from {path.name!r}. "
        "Fix: use --format jsonl, csv, parquet, or an explicit OTLP or ATIF format "
        "(otlp-json, otlp-jsonl, otlp-proto, otlp-proto-file, atif)"
    )


def read_records(
    path: str | Path, input_format: str = "auto", *, canonical: bool = True
) -> tuple[SourceRecord, ...]:
    """Decode a supported local file without applying canonical validation.

    With ``canonical=False`` (used by field mappings), CSV and Parquet do not require canonical
    column names and CSV ``metadata.*`` columns are kept as ordinary columns.
    """

    input_path = Path(path)
    selected = detect_format(input_path) if input_format == "auto" else input_format
    if selected not in SUPPORTED_FORMATS:
        raise FormatError(
            f"unsupported input format {selected!r}. "
            f"Fix: choose one of {', '.join(SUPPORTED_FORMATS)}"
        )
    if not input_path.exists():
        raise FileOperationError(f"input file does not exist: {input_path}")
    if selected == "atif":
        # A directory is accepted: every trajectory.json below it is one trace.
        return read_atif(input_path).records
    if not input_path.is_file():
        raise FileOperationError(f"input path is not a regular file: {input_path}")
    try:
        if selected == "jsonl":
            return _read_jsonl(input_path)
        if selected == "csv":
            return _read_csv(input_path, canonical=canonical)
        if selected == "parquet":
            return _read_parquet(input_path, canonical=canonical)
        if selected == "otlp-jsonl":
            return read_otlp_jsonl(input_path)
        if selected == "otlp-proto":
            return read_otlp_proto(input_path)
        if selected == "otlp-proto-file":
            return read_otlp_proto_file(input_path)
        return read_otlp_json(input_path)
    except UnicodeError as error:
        raise FormatError(
            "[invalid_utf8] input is not valid UTF-8. "
            "Fix: encode textual JSONL, CSV, or OTLP/JSON input as UTF-8"
        ) from error
    except OSError as error:
        raise FileOperationError(
            f"cannot read input file {input_path}: {error.strerror or error}"
        ) from error


def _read_jsonl(path: Path) -> tuple[SourceRecord, ...]:
    records: list[SourceRecord] = []
    with path.open("r", encoding="utf-8-sig", newline="") as source:
        for line_number, line in enumerate(source, start=1):
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError as error:
                raise FormatError(
                    f"[malformed_jsonl] line {line_number}, column {error.colno}: "
                    "record is not valid JSON. Fix: write one complete JSON object per line"
                ) from error
            except ValueError as error:
                raise FormatError(
                    f"[invalid_json_value] line {line_number}: JSON value exceeds decoder limits. "
                    "Fix: use canonical bounded numeric values"
                ) from error
            if not isinstance(value, dict):
                raise FormatError(
                    f"[invalid_jsonl_record] line {line_number}: record is not an object. "
                    "Fix: write one journeygraph.event/v1 object per line"
                )
            records.append(
                SourceRecord(cast(dict[str, object], value), f"line {line_number}", len(records))
            )
    return tuple(records)


def _csv_rows(reader: Iterator[list[str]]) -> Iterator[tuple[int, list[str]]]:
    """Yield ``(row number, cells)``; blank rows count, so numbers match a spreadsheet's."""

    number = 0
    while True:
        try:
            row = next(reader)
        except StopIteration:
            return
        except csv.Error as error:
            raise FormatError(
                f"[malformed_csv] row {number + 1}: {error}. "
                "Fix: close every quoted field, write a quote inside one as two quotes, "
                "and keep each field under 128 KiB"
            ) from error
        number += 1
        yield number, row


def _read_csv(path: Path, *, canonical: bool = True) -> tuple[SourceRecord, ...]:
    records: list[SourceRecord] = []
    with path.open("r", encoding="utf-8-sig", newline="") as source:
        # Strict quoting: an unclosed quote is an error instead of a cell that silently holds
        # the rest of the file.
        rows = _csv_rows(csv.reader(source, strict=True))
        header = next(rows, None)
        if header is None:
            return ()
        fieldnames = header[1]
        if any(not field for field in fieldnames) or len(set(fieldnames)) != len(fieldnames):
            raise FormatError(
                "[invalid_csv_header] header contains an empty or duplicate column. "
                "Fix: use one unique non-empty name for every column"
            )
        missing = sorted(_CANONICAL_REQUIRED - set(fieldnames) if canonical else set())
        if missing:
            raise FormatError(
                f"[missing_csv_columns] header: missing required columns {', '.join(missing)}. "
                "Fix: add every journeygraph.event/v1 required column"
            )
        for row_number, row in rows:
            if not any(row):
                # A blank line, or a row of empty cells such as spreadsheet exports write.
                continue
            if len(row) > len(fieldnames):
                raise FormatError(
                    f"[extra_csv_values] row {row_number}: row has more values than the header. "
                    "Fix: add named columns or remove the extra values"
                )
            data: dict[str, object] = {}
            metadata: dict[str, object] = {}
            # A short row leaves its last columns empty.
            for key, raw_value in zip_longest(fieldnames, row, fillvalue=""):
                value: object | None = None if raw_value == "" else raw_value
                if canonical and key.startswith("metadata."):
                    # An empty cell is a key the row does not have, as in a JSON object
                    # without it; a header cannot leave a column out of one row.
                    if value is not None:
                        metadata[key.removeprefix("metadata.")] = value
                else:
                    data[key] = value
            if metadata:
                data["metadata"] = metadata
            records.append(SourceRecord(data, f"row {row_number}", len(records)))
    return tuple(records)


def _read_parquet(path: Path, *, canonical: bool = True) -> tuple[SourceRecord, ...]:
    try:
        pyarrow = importlib.import_module("pyarrow")
        parquet = importlib.import_module("pyarrow.parquet")
    except ModuleNotFoundError as error:
        raise FormatError(
            "[parquet_dependency_missing] Parquet support is not installed. "
            "Fix: install journeygraph[parquet]"
        ) from error
    try:
        table = parquet.read_table(path)
    except Exception as error:  # PyArrow exposes several version-specific decode exception types.
        raise FormatError(
            f"[malformed_parquet] file cannot be decoded as Parquet ({type(error).__name__}). "
            "Fix: provide a valid Parquet file using the canonical schema"
        ) from error
    try:
        column_names = tuple(table.column_names)
    except Exception as error:  # PyArrow schema errors vary by release and extension type.
        raise FormatError(
            f"[invalid_parquet_schema] schema cannot be inspected ({type(error).__name__}). "
            "Fix: provide a readable Parquet schema with canonical named columns"
        ) from error
    duplicates = sorted({name for name in column_names if column_names.count(name) > 1})
    if duplicates:
        raise FormatError(
            "[invalid_parquet_schema] schema contains duplicate column names. "
            "Fix: use one unique name for every canonical Parquet column"
        )
    missing = sorted(_CANONICAL_REQUIRED - set(column_names)) if canonical else []
    if missing:
        raise FormatError(
            f"[missing_parquet_columns] schema: missing required columns {', '.join(missing)}. "
            "Fix: add every journeygraph.event/v1 required column"
        )
    try:
        table = _float32_as_shortest(pyarrow, table)
        timestamp_ns: list[int | None]
        table_for_rows = table
        timestamp_index = column_names.index("timestamp") if "timestamp" in column_names else -1
        if timestamp_index >= 0 and pyarrow.types.is_timestamp(
            table.schema.field(timestamp_index).type
        ):
            timestamp_type = table.schema.field(timestamp_index).type
            factor = _PARQUET_TIMESTAMP_NS_FACTORS[timestamp_type.unit]
            raw_timestamps = table.column(timestamp_index).cast(pyarrow.int64()).to_pylist()
            timestamp_ns = [
                None if raw_timestamp is None else int(raw_timestamp) * factor
                for raw_timestamp in raw_timestamps
            ]
            microsecond_timestamps = [
                None if exact_ns is None else exact_ns // 1_000 for exact_ns in timestamp_ns
            ]
            python_timestamp_type = pyarrow.timestamp("us", tz=timestamp_type.tz)
            python_timestamps = pyarrow.array(
                microsecond_timestamps,
                type=python_timestamp_type,
            )
            table_for_rows = table.set_column(timestamp_index, "timestamp", python_timestamps)
        else:
            timestamp_ns = [None] * table.num_rows
        if not canonical:
            table_for_rows = _timestamps_as_text(pyarrow, table)
        rows = cast(list[object], table_for_rows.to_pylist())
        nested = any(
            pyarrow.types.is_nested(arrow_field.type) for arrow_field in table_for_rows.schema
        )
        if len(rows) != len(timestamp_ns):
            raise ValueError("Parquet row and timestamp counts differ")
        records: list[SourceRecord] = []
        for index, (row, exact_ns) in enumerate(zip(rows, timestamp_ns, strict=True), start=1):
            if not isinstance(row, Mapping):
                raise TypeError("converted Parquet row is not a mapping")
            if nested:
                row = {key: _without_null_fields(value) for key, value in row.items()}
            records.append(
                SourceRecord(
                    cast(Mapping[str, object], row),
                    f"row {index}",
                    index - 1,
                    timestamp_ns=exact_ns,
                )
            )
    except Exception as error:  # PyArrow exposes version-specific conversion exception types.
        raise FormatError(
            f"[invalid_parquet_values] rows cannot be converted to canonical values "
            f"({type(error).__name__}). Fix: use canonical scalar values and a valid "
            "timezone-aware Arrow timestamp column"
        ) from error
    return tuple(records)


def _without_null_fields(value: object) -> object:
    """Drop null struct fields at any depth.

    An Arrow struct has every field in every row, so a null field is how a row lacks a key:
    writers such as PyArrow, pandas, and Polars fill keys that a source object did not have
    with null. Reading them as absent keeps Parquet equivalent to the JSON it came from.
    """

    if isinstance(value, dict):
        return {key: _without_null_fields(item) for key, item in value.items() if item is not None}
    if isinstance(value, list):
        return [_without_null_fields(item) for item in value]
    return value


def _replace_float32(pyarrow: Any, data_type: Any, replacement: Any) -> Any:
    """Return ``data_type`` with every float32 in it, inside structs and lists too, replaced."""

    types = pyarrow.types
    if types.is_float32(data_type):
        return replacement
    if types.is_struct(data_type):
        return pyarrow.struct(
            [
                data_type.field(index).with_type(
                    _replace_float32(pyarrow, data_type.field(index).type, replacement)
                )
                for index in range(data_type.num_fields)
            ]
        )
    if types.is_list(data_type) or types.is_large_list(data_type):
        value_field = data_type.value_field
        value_field = value_field.with_type(
            _replace_float32(pyarrow, value_field.type, replacement)
        )
        return (
            pyarrow.list_(value_field)
            if types.is_list(data_type)
            else pyarrow.large_list(value_field)
        )
    return data_type


def _float32_as_shortest(pyarrow: Any, table: Any) -> Any:
    """Widen float32 values to the float64 of their shortest decimal text.

    Widening a float32 directly turns 0.1 into 0.10000000149011612. Arrow writes each float32
    as the shortest text that reads back as the same float32, so reading that text as float64
    gives the number the producer wrote.
    """

    for index, arrow_field in enumerate(table.schema):
        as_text = _replace_float32(pyarrow, arrow_field.type, pyarrow.string())
        if as_text == arrow_field.type:
            continue
        widened = _replace_float32(pyarrow, arrow_field.type, pyarrow.float64())
        column = table.column(index).cast(as_text).cast(widened)
        table = table.set_column(index, arrow_field.with_type(widened), column)
    return table


def _rfc3339(epoch_ns: int, *, aware: bool) -> str:
    seconds, nanoseconds = divmod(epoch_ns, 1_000_000_000)
    moment = datetime.fromtimestamp(seconds, UTC).replace(tzinfo=None)
    return f"{moment.isoformat(timespec='seconds')}.{nanoseconds:09d}{'Z' if aware else ''}"


def _timestamps_as_text(pyarrow: Any, table: Any) -> Any:
    """Replace every Arrow timestamp column by exact RFC 3339 text for field mappings.

    Aware columns become UTC strings ending in ``Z``; naive columns keep no offset, so
    canonical validation rejects them exactly as it rejects naive canonical timestamps.
    """

    for index, arrow_field in enumerate(table.schema):
        if not pyarrow.types.is_timestamp(arrow_field.type):
            continue
        factor = _PARQUET_TIMESTAMP_NS_FACTORS[arrow_field.type.unit]
        aware = arrow_field.type.tz is not None
        values = [
            None if raw is None else _rfc3339(int(raw) * factor, aware=aware)
            for raw in table.column(index).cast(pyarrow.int64()).to_pylist()
        ]
        table = table.set_column(index, arrow_field.name, pyarrow.array(values, pyarrow.string()))
    return table
