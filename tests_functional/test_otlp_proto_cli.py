"""Black-box acceptance tests for binary OTLP protobuf input formats."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from tests_functional.helpers import (
    CommandResult,
    assert_analysis_artifacts,
    assert_no_traceback,
    read_jsonl,
    warning_codes,
)


@pytest.mark.parametrize(
    ("fixture", "input_format"),
    [("otlp_trace.pb", "otlp-proto"), ("collector_export.binpb", "otlp-proto-file")],
)
def test_binary_otlp_matches_the_equivalent_otlp_json(
    cli: Callable[..., CommandResult],
    fixture_dir: Path,
    tmp_path: Path,
    fixture: str,
    input_format: str,
) -> None:
    # Arrange: both binary fixtures encode otlp_trace.json with the official protobuf library.

    # Act
    binary = cli(
        "analyze",
        fixture_dir / fixture,
        "--format",
        input_format,
        "--output-dir",
        tmp_path / "binary",
    )
    json_result = cli(
        "analyze",
        fixture_dir / "otlp_trace.json",
        "--format",
        "otlp-json",
        "--output-dir",
        tmp_path / "json",
    )

    # Assert
    binary.assert_exit(0)
    json_result.assert_exit(0)
    from_binary = assert_analysis_artifacts(tmp_path / "binary")
    from_json = assert_analysis_artifacts(tmp_path / "json")
    assert from_binary["paths"] == from_json["paths"]
    assert from_binary["nodes"] == from_json["nodes"]
    assert "otlp_chronological_adjacency" in warning_codes(from_binary)
    assert read_jsonl(tmp_path / "binary" / "normalized.jsonl") == read_jsonl(
        tmp_path / "json" / "normalized.jsonl"
    )


def test_binary_otlp_is_never_auto_detected(
    cli: Callable[..., CommandResult], fixture_dir: Path
) -> None:
    result = cli("validate", fixture_dir / "otlp_trace.pb")
    result.assert_exit(2)
    assert "otlp-proto" in result.stderr
    assert_no_traceback(result)


def test_truncated_collector_file_is_a_format_error(
    cli: Callable[..., CommandResult], fixture_dir: Path, tmp_path: Path
) -> None:
    # Arrange
    data = (fixture_dir / "collector_export.binpb").read_bytes()
    path = tmp_path / "export.binpb"
    path.write_bytes(data[:-3])

    # Act
    result = cli("validate", path, "--format", "otlp-proto-file")

    # Assert
    result.assert_exit(2)
    assert "malformed_otlp_proto" in result.stderr
    assert "message length exceeds the file" in result.stderr
    assert_no_traceback(result)


def _protobuf_key(number: int, wire_type: int) -> bytes:
    return _protobuf_varint(number << 3 | wire_type)


def _protobuf_varint(value: int) -> bytes:
    encoded = bytearray()
    while True:
        low, value = value & 0x7F, value >> 7
        encoded.append(low | (0x80 if value else 0))
        if not value:
            return bytes(encoded)


def _protobuf_message(number: int, payload: bytes) -> bytes:
    return _protobuf_key(number, 2) + _protobuf_varint(len(payload)) + payload


def _protobuf_attribute(key: str, value: bytes | None) -> bytes:
    body = _protobuf_message(1, key.encode())
    return _protobuf_message(9, body if value is None else body + _protobuf_message(2, value))


def test_empty_attribute_values_and_containers_do_not_fail_a_protobuf_import(
    cli: Callable[..., CommandResult], tmp_path: Path
) -> None:
    # Arrange: a span whose attributes include an empty AnyValue, a KeyValue without a value,
    # and the Profiling-only string_value_strindex (field 8), next to a resource without
    # scopes and a scope without spans. Written byte by byte, as an OTLP/HTTP body.
    span = (
        _protobuf_message(1, bytes.fromhex("11111111111111111111111111111111"))
        + _protobuf_message(2, bytes.fromhex("2222222222222222"))
        + _protobuf_message(5, b"tool.call")
        + _protobuf_key(7, 1)
        + (1_790_000_000_000_000_000).to_bytes(8, "little")
        + _protobuf_key(8, 1)
        + (1_790_000_000_500_000_000).to_bytes(8, "little")
        + _protobuf_attribute("app.empty", b"")
        + _protobuf_attribute("app.unset", None)
        + _protobuf_attribute("app.profile", _protobuf_key(8, 0) + _protobuf_varint(3))
        + _protobuf_attribute(
            "gen_ai.usage.input_tokens", _protobuf_key(3, 0) + _protobuf_varint(12)
        )
    )
    resource = _protobuf_message(
        1,
        _protobuf_message(
            1,
            _protobuf_message(1, b"service.name")
            + _protobuf_message(2, _protobuf_message(1, b"svc")),
        ),
    )
    idle_scope = _protobuf_message(2, _protobuf_message(1, _protobuf_message(1, b"idle-scope")))
    request = _protobuf_message(1, resource) + _protobuf_message(
        1, resource + idle_scope + _protobuf_message(2, _protobuf_message(2, span))
    )
    path = tmp_path / "request.pb"
    path.write_bytes(request)
    normalized = tmp_path / "normalized.jsonl"

    # Act
    result = cli("validate", path, "--format", "otlp-proto", "--normalized-out", normalized)

    # Assert
    result.assert_exit(0)
    assert_no_traceback(result)
    assert "valid: 1 event(s), 1 trace(s)" in result.stdout
    assert [row["input_tokens"] for row in read_jsonl(normalized)] == [12]
