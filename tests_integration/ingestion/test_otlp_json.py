from __future__ import annotations

import copy
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from journeygraph.api import validate_file

_TRACE_ID = "5B8EFFF798038103D269B633813FC60C"
_ROOT_SPAN_ID = "1111111111111111"
_CHILD_SPAN_ID = "2222222222222222"


def _attribute(key: str, variant: str, value: object) -> dict[str, object]:
    return {"key": key, "value": {variant: value}}


def _official_otlp_payload() -> dict[str, object]:
    return {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [
                        _attribute("service.name", "stringValue", "journey-api"),
                        _attribute(
                            "deployment.environment.name",
                            "stringValue",
                            "integration",
                        ),
                        _attribute(
                            "authorization",
                            "stringValue",
                            "authorization-leak-sentinel",
                        ),
                    ],
                    "droppedAttributesCount": 0,
                },
                "scopeSpans": [
                    {
                        "scope": {
                            "name": "journeygraph.integration",
                            "version": "1.0.0",
                            "attributes": [],
                            "droppedAttributesCount": 0,
                        },
                        "spans": [
                            {
                                "traceId": _TRACE_ID,
                                "spanId": _ROOT_SPAN_ID,
                                "traceState": "vendor=value",
                                "name": "agent-run",
                                "kind": 1,
                                "startTimeUnixNano": "1767225600000000123",
                                "endTimeUnixNano": "1767225600002000123",
                                "attributes": [
                                    _attribute(
                                        "openinference.span.kind",
                                        "stringValue",
                                        "AGENT",
                                    ),
                                    _attribute("agent.name", "stringValue", "Planner"),
                                    _attribute(
                                        "journeygraph.outcome",
                                        "stringValue",
                                        "success",
                                    ),
                                    _attribute(
                                        "journeygraph.cohort",
                                        "stringValue",
                                        "synthetic",
                                    ),
                                    _attribute(
                                        "input.value",
                                        "stringValue",
                                        "prompt-leak-sentinel",
                                    ),
                                    _attribute(
                                        "output.value",
                                        "stringValue",
                                        "output-leak-sentinel",
                                    ),
                                    _attribute("user.id", "stringValue", "private-user"),
                                    _attribute(
                                        "session.id",
                                        "stringValue",
                                        "private-session",
                                    ),
                                ],
                                "droppedAttributesCount": 0,
                                "events": [],
                                "droppedEventsCount": 0,
                                "links": [],
                                "droppedLinksCount": 0,
                                "status": {
                                    "message": "status-leak-sentinel",
                                    "code": 1,
                                },
                                "flags": 1,
                            },
                            {
                                "traceId": _TRACE_ID,
                                "spanId": _CHILD_SPAN_ID,
                                "parentSpanId": _ROOT_SPAN_ID,
                                "name": "tool-call",
                                "kind": 3,
                                "startTimeUnixNano": "1767225600003000456",
                                "endTimeUnixNano": "1767225600004500456",
                                "attributes": [
                                    _attribute(
                                        "openinference.span.kind",
                                        "stringValue",
                                        "TOOL",
                                    ),
                                    _attribute(
                                        "tool.name",
                                        "stringValue",
                                        "Weather API",
                                    ),
                                    _attribute(
                                        "llm.model_name",
                                        "stringValue",
                                        "demo-model",
                                    ),
                                    _attribute(
                                        "llm.token_count.prompt",
                                        "intValue",
                                        "7",
                                    ),
                                    _attribute(
                                        "llm.token_count.completion",
                                        "intValue",
                                        "3",
                                    ),
                                    _attribute("llm.cost.total", "doubleValue", 0.004),
                                    _attribute(
                                        "tool.parameters",
                                        "stringValue",
                                        "tool-argument-leak-sentinel",
                                    ),
                                ],
                                "droppedAttributesCount": 0,
                                "events": [],
                                "droppedEventsCount": 0,
                                "links": [],
                                "droppedLinksCount": 0,
                                "status": {
                                    "message": "error-detail-leak-sentinel",
                                    "code": 2,
                                },
                            },
                        ],
                        "schemaUrl": "https://opentelemetry.io/schemas/1.40.0",
                    }
                ],
                "schemaUrl": "https://opentelemetry.io/schemas/1.40.0",
            }
        ]
    }


def _span(payload: dict[str, object]) -> dict[str, Any]:
    resource_spans = payload["resourceSpans"]
    assert isinstance(resource_spans, list)
    resource_span = resource_spans[0]
    assert isinstance(resource_span, dict)
    scope_spans = resource_span["scopeSpans"]
    assert isinstance(scope_spans, list)
    scope_span = scope_spans[0]
    assert isinstance(scope_span, dict)
    spans = scope_span["spans"]
    assert isinstance(spans, list)
    span = spans[0]
    assert isinstance(span, dict)
    return span


def _write_payload(path: Path, payload: dict[str, object]) -> None:
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _malformed_payload(case: str) -> dict[str, object]:
    payload = copy.deepcopy(_official_otlp_payload())
    span = _span(payload)
    if case == "short_trace_id":
        span["traceId"] = "1234"
    elif case == "zero_span_id":
        span["spanId"] = "0000000000000000"
    elif case == "named_span_kind":
        span["kind"] = "SPAN_KIND_INTERNAL"
    elif case == "named_status_code":
        status = span["status"]
        assert isinstance(status, dict)
        status["code"] = "STATUS_CODE_OK"
    elif case == "negative_start_time":
        span["startTimeUnixNano"] = "-1"
    elif case == "end_before_start":
        span["endTimeUnixNano"] = "1767225600000000122"
    elif case == "duplicate_attribute":
        attributes = span["attributes"]
        assert isinstance(attributes, list)
        attributes.append(copy.deepcopy(attributes[0]))
    else:
        raise AssertionError(f"unknown malformed fixture case: {case}")
    return payload


def test_official_otlp_json_and_openinference_subset_map_to_privacy_safe_events(
    tmp_path: Path,
) -> None:
    # Arrange
    input_path = tmp_path / "export-trace-service-request.json"
    _write_payload(input_path, _official_otlp_payload())

    # Act
    dataset = validate_file(input_path, input_format="otlp-json")

    # Assert
    assert dataset.input_format == "otlp-json"
    assert dataset.input_record_count == 2
    assert len(dataset.events) == 2
    root, child = dataset.events

    assert root.trace_id == _TRACE_ID.casefold()
    assert root.step_id == _ROOT_SPAN_ID
    assert root.timestamp_ns == 1_767_225_600_000_000_123
    assert root.operation_type == "agent"
    assert root.component == "Planner"
    assert root.duration_ms == Decimal("2")
    assert root.status == "ok"
    assert root.outcome == "success"
    assert dict(root.metadata) == {
        "agent": "Planner",
        "cohort": "synthetic",
        "environment": "integration",
        "service": "journey-api",
    }

    assert child.trace_id == _TRACE_ID.casefold()
    assert child.step_id == _CHILD_SPAN_ID
    assert child.parent_step_id == _ROOT_SPAN_ID
    assert child.timestamp_ns == 1_767_225_600_003_000_456
    assert child.operation_type == "tool"
    assert child.component == "Weather API"
    assert child.duration_ms == Decimal("1.5")
    assert child.status == "error"
    assert child.input_tokens == 7
    assert child.output_tokens == 3
    assert child.cost_usd == Decimal("0.004")
    assert dict(child.metadata) == {
        "environment": "integration",
        "model": "demo-model",
        "service": "journey-api",
    }

    assert len(dataset.traces) == 1
    assert dataset.traces[0].outcome == "success"
    assert dataset.traces[0].outcome_source == "explicit"
    warnings = {warning.code: warning for warning in dataset.warnings}
    assert "otlp_chronological_adjacency" in warnings
    assert "chronological adjacency" in warnings["otlp_chronological_adjacency"].message
    assert "control flow" in warnings["otlp_chronological_adjacency"].message
    public_output = json.dumps(
        [event.to_dict() for event in dataset.events],
        ensure_ascii=False,
        sort_keys=True,
    )
    for secret in (
        "authorization-leak-sentinel",
        "prompt-leak-sentinel",
        "output-leak-sentinel",
        "private-user",
        "private-session",
        "status-leak-sentinel",
        "error-detail-leak-sentinel",
        "tool-argument-leak-sentinel",
    ):
        assert secret not in public_output


@pytest.mark.parametrize(
    ("case", "error_code", "location_fragment"),
    [
        ("short_trace_id", "invalid_otlp_id", ".traceId"),
        ("zero_span_id", "invalid_otlp_id", ".spanId"),
        ("named_span_kind", "invalid_otlp_span_kind", ".kind"),
        ("named_status_code", "invalid_otlp_status", ".status.code"),
        ("negative_start_time", "invalid_otlp_timestamp", ".startTimeUnixNano"),
        ("end_before_start", "invalid_otlp_duration", ".spans[0]"),
        ("duplicate_attribute", "duplicate_otlp_attribute", ".attributes[8]"),
    ],
)
def test_malformed_otlp_fields_fail_with_actionable_safe_errors(
    tmp_path: Path,
    case: str,
    error_code: str,
    location_fragment: str,
) -> None:
    # Arrange
    input_path = tmp_path / f"{case}.json"
    _write_payload(input_path, _malformed_payload(case))

    # Act
    with pytest.raises(Exception) as exc_info:
        validate_file(input_path, input_format="otlp-json")

    # Assert
    message = str(exc_info.value)
    assert exc_info.type.__name__ == "FormatError"
    assert f"[{error_code}]" in message
    assert location_fragment in message
    assert "Fix:" in message


def _with_child_cost(value: object) -> dict[str, object]:
    payload = copy.deepcopy(_official_otlp_payload())
    spans = payload["resourceSpans"][0]["scopeSpans"][0]["spans"]  # type: ignore[index]
    for attribute in spans[1]["attributes"]:
        if attribute["key"] == "llm.cost.total":
            attribute["value"] = {"doubleValue": value}
    return payload


@pytest.mark.parametrize(
    ("value", "expected"),
    [("0.004", Decimal("0.004")), ("4e-3", Decimal("0.004")), ("NaN", None), ("Infinity", None)],
)
def test_string_encoded_doubles_are_decoded_as_protobuf_json_allows(
    tmp_path: Path, value: str, expected: Decimal | None
) -> None:
    # Arrange
    input_path = tmp_path / "doubles.json"
    _write_payload(input_path, _with_child_cost(value))

    # Act
    dataset = validate_file(input_path, input_format="otlp-json")

    # Assert
    child = next(event for event in dataset.events if event.step_id == _CHILD_SPAN_ID.lower())
    assert child.cost_usd == expected


@pytest.mark.parametrize("value", ["", "nan", "inf", " 1", "1_0", "0x10", "+1", "1.", None])
def test_malformed_double_strings_are_rejected(tmp_path: Path, value: object) -> None:
    # Arrange
    input_path = tmp_path / "doubles.json"
    _write_payload(input_path, _with_child_cost(value))

    # Act
    with pytest.raises(Exception) as exc_info:
        validate_file(input_path, input_format="otlp-json")

    # Assert
    assert exc_info.type.__name__ == "FormatError"
    assert "[invalid_otlp_attribute]" in str(exc_info.value)
    assert "doubleValue is not numeric" in str(exc_info.value)


def _genai_span(span_id: str, name: str, offset_ms: int, attributes: list[object]) -> object:
    start_ns = 1_767_225_600_000_000_000 + offset_ms * 1_000_000
    return {
        "traceId": _TRACE_ID,
        "spanId": span_id,
        "name": name,
        "kind": 1,
        "startTimeUnixNano": str(start_ns),
        "endTimeUnixNano": str(start_ns + 1_000_000),
        "attributes": attributes,
        "status": {"code": 1},
    }


def test_genai_semconv_attributes_set_operation_type_component_and_agent(
    tmp_path: Path,
) -> None:
    # Arrange: spans shaped like Google ADK output (all SpanKind INTERNAL).
    spans = [
        _genai_span(
            "3333333333333331",
            "invoke_agent planner",
            0,
            [
                _attribute("gen_ai.operation.name", "stringValue", "invoke_agent"),
                _attribute("gen_ai.agent.name", "stringValue", "planner"),
            ],
        ),
        _genai_span(
            "3333333333333332",
            "generate_content demo-model",
            2,
            [
                _attribute("gen_ai.operation.name", "stringValue", "generate_content"),
                _attribute("gen_ai.agent.name", "stringValue", "planner"),
                _attribute("gen_ai.request.model", "stringValue", "demo-model"),
            ],
        ),
        _genai_span(
            "3333333333333333",
            "execute_tool lookup",
            4,
            [
                _attribute("gen_ai.operation.name", "stringValue", "execute_tool"),
                _attribute("gen_ai.tool.name", "stringValue", "lookup"),
            ],
        ),
        _genai_span(
            "3333333333333334",
            "invoke_workflow planner",
            6,
            [_attribute("gen_ai.operation.name", "stringValue", "invoke_workflow")],
        ),
        {
            **_genai_span(  # type: ignore[dict-item]
                "3333333333333337",
                "retrieval docs-index",
                7,
                [_attribute("gen_ai.operation.name", "stringValue", "retrieval")],
            ),
            "kind": 3,
        },
        _genai_span(
            "3333333333333335",
            "custom step",
            8,
            [_attribute("gen_ai.operation.name", "stringValue", "unknown_operation")],
        ),
        _genai_span(
            "3333333333333336",
            "openinference wins",
            10,
            [
                _attribute("gen_ai.operation.name", "stringValue", "chat"),
                _attribute("openinference.span.kind", "stringValue", "TOOL"),
            ],
        ),
    ]
    payload = {
        "resourceSpans": [{"resource": {"attributes": []}, "scopeSpans": [{"spans": spans}]}]
    }
    input_path = tmp_path / "genai-semconv.json"
    _write_payload(input_path, payload)

    # Act
    dataset = validate_file(input_path, input_format="otlp-json")

    # Assert
    mapped = [(e.operation_type, e.component, e.metadata.get("agent")) for e in dataset.events]
    assert mapped == [
        ("agent", "planner", "planner"),
        ("llm", "generate_content", "planner"),
        ("tool", "lookup", None),
        ("chain", "invoke_workflow planner", None),
        ("retriever", "retrieval docs-index", None),
        ("internal", "custom step", None),
        ("tool", "openinference wins", None),
    ]


def test_genai_inference_component_is_the_operation_not_the_model(tmp_path: Path) -> None:
    # Arrange: inference and embedding spans named "{operation} {model}" as the GenAI
    # conventions recommend, plus spans whose component must not change.
    spans = [
        _genai_span(
            "4444444444444441",
            "chat model-a",
            0,
            [
                _attribute("gen_ai.operation.name", "stringValue", "chat"),
                _attribute("gen_ai.request.model", "stringValue", "model-a"),
            ],
        ),
        _genai_span(
            "4444444444444442",
            "chat model-b",
            2,
            [
                _attribute("gen_ai.operation.name", "stringValue", "Chat"),
                _attribute("gen_ai.request.model", "stringValue", "model-b"),
            ],
        ),
        _genai_span(
            "4444444444444443",
            "embeddings embed-1",
            4,
            [
                _attribute("gen_ai.operation.name", "stringValue", "embeddings"),
                _attribute("gen_ai.request.model", "stringValue", "embed-1"),
            ],
        ),
        _genai_span(
            "4444444444444444",
            "chat model-c",
            6,
            [
                _attribute("gen_ai.operation.name", "stringValue", "chat"),
                _attribute("llm.model_name", "stringValue", "model-c"),
            ],
        ),
        _genai_span(
            "4444444444444445",
            "custom model-d",
            8,
            [_attribute("gen_ai.operation.name", "stringValue", "custom")],
        ),
    ]
    payload = {
        "resourceSpans": [{"resource": {"attributes": []}, "scopeSpans": [{"spans": spans}]}]
    }
    input_path = tmp_path / "genai-inference.json"
    _write_payload(input_path, payload)

    # Act
    dataset = validate_file(input_path, input_format="otlp-json")

    # Assert
    mapped = [(e.operation_type, e.component, e.metadata.get("model")) for e in dataset.events]
    assert mapped == [
        ("llm", "chat", "model-a"),
        ("llm", "chat", "model-b"),
        ("embedding", "embeddings", "embed-1"),
        ("llm", "model-c", "model-c"),  # an explicit llm.model_name still names the step
        ("internal", "custom model-d", None),  # unknown operation: span name as before
    ]


def _with_child_attributes(*attributes: dict[str, object]) -> dict[str, object]:
    payload = copy.deepcopy(_official_otlp_payload())
    spans = payload["resourceSpans"][0]["scopeSpans"][0]["spans"]  # type: ignore[index]
    spans[1]["attributes"].extend(attributes)
    return payload


def test_empty_and_unknown_attribute_values_are_absent(tmp_path: Path) -> None:
    # Arrange: OTLP allows an empty AnyValue; string_value_strindex belongs to Profiling.
    plain_path = tmp_path / "plain.json"
    empty_path = tmp_path / "empty-values.json"
    _write_payload(plain_path, _official_otlp_payload())
    _write_payload(
        empty_path,
        _with_child_attributes(
            {"key": "app.empty", "value": {}},
            {"key": "app.missing"},
            {"key": "app.null", "value": None},
            {"key": "app.profile", "value": {"stringValueStrindex": 3}},
        ),
    )

    # Act
    plain = validate_file(plain_path, input_format="otlp-json")
    with_empty_values = validate_file(empty_path, input_format="otlp-json")

    # Assert
    assert with_empty_values.events == plain.events


def test_an_attribute_value_with_two_variants_is_rejected(tmp_path: Path) -> None:
    # Arrange
    input_path = tmp_path / "two-variants.json"
    _write_payload(
        input_path,
        _with_child_attributes({"key": "app.both", "value": {"stringValue": "a", "intValue": "1"}}),
    )

    # Act
    with pytest.raises(Exception) as exc_info:
        validate_file(input_path, input_format="otlp-json")

    # Assert
    assert exc_info.type.__name__ == "FormatError"
    assert "[invalid_otlp_attribute]" in str(exc_info.value)
    assert "at most one value field" in str(exc_info.value)


def test_resources_and_scopes_without_spans_contribute_no_events(tmp_path: Path) -> None:
    # Arrange: protobuf cannot encode an empty list, and its JSON mapping may omit one.
    plain_path = tmp_path / "plain.json"
    sparse_path = tmp_path / "sparse.json"
    _write_payload(plain_path, _official_otlp_payload())
    payload = copy.deepcopy(_official_otlp_payload())
    resource_spans = payload["resourceSpans"]
    assert isinstance(resource_spans, list)
    resource_spans[0]["scopeSpans"].append({"scope": {"name": "idle-scope"}})
    resource_spans.append(
        {"resource": {"attributes": [_attribute("service.name", "stringValue", "idle")]}}
    )
    _write_payload(sparse_path, payload)

    # Act
    plain = validate_file(plain_path, input_format="otlp-json")
    sparse = validate_file(sparse_path, input_format="otlp-json")

    # Assert
    assert sparse.events == plain.events


@pytest.mark.parametrize(
    ("resource_span", "location"),
    [
        ({"scopeSpans": {"spans": []}}, "resourceSpans[1].scopeSpans"),
        ({"scopeSpans": [{"spans": "none"}]}, "resourceSpans[1].scopeSpans[0].spans"),
    ],
)
def test_repeated_fields_of_the_wrong_type_are_still_rejected(
    tmp_path: Path, resource_span: dict[str, object], location: str
) -> None:
    # Arrange
    input_path = tmp_path / "wrong-shape.json"
    payload = copy.deepcopy(_official_otlp_payload())
    resource_spans = payload["resourceSpans"]
    assert isinstance(resource_spans, list)
    resource_spans.append(resource_span)
    _write_payload(input_path, payload)

    # Act
    with pytest.raises(Exception) as exc_info:
        validate_file(input_path, input_format="otlp-json")

    # Assert
    assert exc_info.type.__name__ == "FormatError"
    assert "[invalid_otlp_shape]" in str(exc_info.value)
    assert f"{location}:" in str(exc_info.value)
