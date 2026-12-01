"""Run a Google ADK agent with a scripted model and save its spans as OTLP protobuf.

The model is a seeded, scripted ``BaseLlm``: no provider, no credentials, same output on
every run. The ``candidate`` variant has an injected regression (marked below).

Usage: python run_adk_agent.py {baseline,candidate} OUT.pb [--traces N]
"""

from __future__ import annotations

import argparse
import asyncio
import random
from collections import Counter
from collections.abc import AsyncGenerator
from pathlib import Path

from google.adk.agents import LlmAgent
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

QUESTIONS = ("order_status", "refund_policy", "shipping_cost")


def lookup_order(order_id: str) -> dict[str, str]:
    """Look up an order by id."""
    if order_id.startswith("timeout"):
        raise TimeoutError("order service timed out")
    return {"status": "shipped"}


def search_policy(topic: str) -> dict[str, str]:
    """Search the support policy documents."""
    return {"text": f"policy for {topic}"}


def shipping_quote(weight_kg: float) -> dict[str, float]:
    """Quote a shipping cost."""
    return {"cost": round(4.5 + 1.2 * weight_kg, 2)}


class ScriptedLlm(BaseLlm):
    """Chooses a tool plan per question from a seeded random generator, then answers."""

    model: str = "scripted-model"
    variant: str = "baseline"
    seed: int = 0

    def _plan(self, question: str, trace_no: int) -> list[tuple[str, dict[str, object]]]:
        rng = random.Random(f"{self.seed}:{trace_no}")
        if question == "order_status":
            # Injected regression: the candidate's order service times out far more often.
            timeout_rate = 0.30 if self.variant == "candidate" else 0.05
            order_id = "timeout-1" if rng.random() < timeout_rate else "A-1"
            return [("lookup_order", {"order_id": order_id})]
        if question == "refund_policy":
            plan: list[tuple[str, dict[str, object]]] = [("search_policy", {"topic": "refund"})]
            # Injected regression: the candidate searches the policy again before answering.
            if self.variant == "candidate" and rng.random() < 0.5:
                plan.append(("search_policy", {"topic": "refund exceptions"}))
            return plan
        return [("shipping_quote", {"weight_kg": 2.0})]

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        text = next(
            p.text
            for c in llm_request.contents
            if c.role == "user"
            for p in c.parts or []
            if p.text
        )
        question, trace_no = text.split(":")
        plan = self._plan(question, int(trace_no))
        done = sum(1 for c in llm_request.contents for p in c.parts or [] if p.function_response)
        if done < len(plan):
            name, args = plan[done]
            part = types.Part(function_call=types.FunctionCall(name=name, args=args))
        else:
            part = types.Part(text="final answer")
        yield LlmResponse(
            content=types.Content(role="model", parts=[part]),
            finish_reason=types.FinishReason.STOP,
            usage_metadata=types.GenerateContentResponseUsageMetadata(
                prompt_token_count=120 + 40 * done,
                candidates_token_count=25,
                total_token_count=145 + 40 * done,
            ),
        )


async def run(variant: str, out: str, traces: int) -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    trace.set_tracer_provider(provider)

    agent = LlmAgent(
        name="support_agent",
        model=ScriptedLlm(variant=variant, seed=7),
        tools=[lookup_order, search_policy, shipping_quote],
        instruction="Answer the customer's question.",
    )
    sessions = InMemorySessionService()
    runner = Runner(agent=agent, app_name="support", session_service=sessions)
    failed = 0
    for trace_no in range(traces):
        question = QUESTIONS[trace_no % len(QUESTIONS)]
        session = await sessions.create_session(app_name="support", user_id="user")
        message = types.Content(role="user", parts=[types.Part(text=f"{question}:{trace_no}")])
        try:
            async for _ in runner.run_async(
                user_id="user", session_id=session.id, new_message=message
            ):
                pass
        except TimeoutError:
            failed += 1  # ADK records the error on the tool and agent spans.

    spans = exporter.get_finished_spans()
    with Path(out).open("wb") as handle:
        handle.write(encode_spans(spans).SerializeToString())
    kinds = Counter(span.name.split(" ")[0] for span in spans)
    print(f"{variant}: {traces} traces, {failed} failed, {len(spans)} spans {dict(kinds)}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("variant", choices=("baseline", "candidate"))
    parser.add_argument("out")
    parser.add_argument("--traces", type=int, default=300)
    args = parser.parse_args()
    asyncio.run(run(args.variant, args.out, args.traces))


if __name__ == "__main__":
    main()
