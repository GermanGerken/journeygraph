"""Black-box acceptance test: a model swap in OTLP GenAI spans compares step by step."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from tests_functional.helpers import (
    CommandResult,
    assert_analysis_artifacts,
    assert_no_traceback,
    node_labels,
    read_json,
)

_TRACE_IDS = ("1" * 32, "2" * 32, "3" * 32)


def _attribute(key: str, value: str) -> dict[str, object]:
    return {"key": key, "value": {"stringValue": value}}


def _span(
    trace_id: str,
    span_id: str,
    parent: str | None,
    name: str,
    start_ms: int,
    attributes: list[dict[str, object]],
) -> dict[str, object]:
    start = 1_767_225_600_000_000_000 + start_ms * 1_000_000
    span: dict[str, object] = {
        "traceId": trace_id,
        "spanId": span_id,
        "name": name,
        "kind": 1,
        "startTimeUnixNano": str(start),
        "endTimeUnixNano": str(start + 1_000_000),
        "attributes": attributes,
        "status": {"code": 1},
    }
    if parent:
        span["parentSpanId"] = parent
    return span


def _write_run(path: Path, model: str) -> None:
    spans = []
    for number, trace_id in enumerate(_TRACE_IDS, 1):
        agent = f"{number:x}" * 16
        spans += [
            _span(
                trace_id,
                agent,
                None,
                "invoke_agent helper",
                0,
                [
                    _attribute("gen_ai.operation.name", "invoke_agent"),
                    _attribute("gen_ai.agent.name", "helper"),
                ],
            ),
            _span(
                trace_id,
                f"a{number:015x}",
                agent,
                f"chat {model}",
                1,
                [
                    _attribute("gen_ai.operation.name", "chat"),
                    _attribute("gen_ai.request.model", model),
                ],
            ),
            _span(
                trace_id,
                f"b{number:015x}",
                agent,
                "execute_tool search",
                3,
                [
                    _attribute("gen_ai.operation.name", "execute_tool"),
                    _attribute("gen_ai.tool.name", "search"),
                ],
            ),
        ]
    payload = {
        "resourceSpans": [{"resource": {"attributes": []}, "scopeSpans": [{"spans": spans}]}]
    }
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_model_swap_keeps_the_llm_step_common(
    cli: Callable[..., CommandResult], tmp_path: Path
) -> None:
    # Arrange: the same agent and tool calls on two models.
    baseline, candidate = tmp_path / "model-a.json", tmp_path / "model-b.json"
    _write_run(baseline, "model-a")
    _write_run(candidate, "model-b")
    output_dir = tmp_path / "diff"

    # Act
    result = cli("diff", baseline, candidate, "--format", "otlp-json", "--output-dir", output_dir)

    # Assert
    result.assert_exit(0)
    assert_no_traceback(result)
    diff = read_json(output_dir / "diff.json")
    statuses = {category["label"]: category["status"] for category in diff["categories"]}
    assert statuses["llm:chat"] == "common"
    assert not [label for label, status in statuses.items() if status != "common"]
    assert not [change for change in diff["changes"] if change["kind"].startswith("category_")]


def test_genai_retrieval_span_is_a_retriever_step(
    cli: Callable[..., CommandResult], tmp_path: Path
) -> None:
    # Arrange: GenAI semconv retrieval spans are CLIENT spans named "retrieval {data source}".
    agent = _span(
        _TRACE_IDS[0],
        "a" * 16,
        None,
        "invoke_agent helper",
        0,
        [_attribute("gen_ai.operation.name", "invoke_agent")],
    )
    retrieval = _span(
        _TRACE_IDS[0],
        "b" * 16,
        "a" * 16,
        "retrieval docs-index",
        1,
        [_attribute("gen_ai.operation.name", "retrieval")],
    )
    retrieval["kind"] = 3
    request = {"resourceSpans": [{"resource": {}, "scopeSpans": [{"spans": [agent, retrieval]}]}]}
    input_path = tmp_path / "retrieval.otlp.json"
    input_path.write_text(json.dumps(request), encoding="utf-8")

    # Act
    result = cli("analyze", input_path, "--format", "otlp-json", "--output-dir", tmp_path / "out")

    # Assert
    result.assert_exit(0)
    labels = set(node_labels(assert_analysis_artifacts(tmp_path / "out")).values())
    assert ("retriever", "retrieval docs-index") in labels
    assert not any(category == "client" for category, _ in labels)
