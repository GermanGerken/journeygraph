# Model-Neutral Component for GenAI Inference Spans ExecPlan

Status: implemented on branch `feat/genai-model-neutral-component` (2026-12-02); released in
0.5.0 (release PR prepared 2026-12-02).

## Purpose and observable outcome

Comparing two runs of the same agent on different models is one of the main JourneyGraph use
cases ("did the model swap change behaviour?"). For OTLP input that follows the OpenTelemetry
GenAI conventions it does not work cleanly today: the inference step of each model becomes a
different category, so `diff` reports the old model's step as removed and the new one as added
instead of comparing them, and every path containing a model call becomes a new path variant.

After this change, a model call imported from a GenAI inference or embeddings span has the same
`component` whichever model ran, with the model kept in metadata `model`, and `diff` compares
the two populations step by step.

## Evidence

- The GenAI conventions say the inference span name SHOULD be
  `{gen_ai.operation.name} {gen_ai.request.model}`, and the same for embeddings
  (`docs/gen-ai/client-inference.md`, `client-embeddings.md` in
  open-telemetry/semantic-conventions-genai at d253b87, 2 December 2026). Tool and agent span
  names carry the tool or agent name instead.
- The OTLP importer (`src/journeygraph/ingestion/otlp.py`, since 0.4.0) takes `component` from
  `tool.name`, `agent.name`, `llm.model_name`, then `gen_ai.tool.name` (and
  `gen_ai.agent.name` on agent operations), and otherwise falls back to the span name. Inference
  spans carry none of those keys, so their component is the span name, model included.
- Observed on 2 December 2026: the same ADK agent on two models, 45 questions each.
  `journeygraph diff` on the raw spans reported `llm:generate_content gemini-4-carbon is new`
  and `llm:generate_content gemini-3.8-flash no longer appears`, and listed the main path
  variants as disjoint. After rewriting the component to `generate_content` with the model in
  metadata, the same diff compared the paths directly (one-search path 33% → 62%, search loop
  44% → 22%). Data: `~/adk-test/gemini-compare` (outside the repository, gateway debug run).

## Decision needed

1. **Change the default** (recommended). For spans whose `gen_ai.operation.name` maps to `llm`
   or `embedding`, use the operation name (`chat`, `generate_content`, `text_completion`,
   `embeddings`) as the fallback component instead of the span name, when no explicit component
   attribute is present. Metadata `model` already comes from `gen_ai.request.model`.
   - Pro: matches the conventions' intent (the model is an attribute, the step is the
     operation); a model swap compares out of the box; per-model splits stay available with
     `--cohort-key model`.
   - Con: changes step identity for OTLP GenAI input imported with 0.4.0 (released
     1 December 2026). Needs a minor version (0.5.0) and a migration note, as in 0.4.0.
2. **Opt-in option**, for example `--llm-component operation` on `validate`, `analyze`, `diff`,
   and `check`. No identity change by default, but a new CLI and API surface that users have to
   discover, on four commands.
3. **Documentation only**: describe the problem and a relabeling recipe in the ADK example.
   No code change; every user repeats the workaround.

Out of scope in every option: OpenInference spans, where `llm.model_name` is used as the
component on purpose (existing behaviour since 0.1, documented in `docs/schema.md`). Changing it
would be a separate decision.

## Plan (option 1)

1. Tests first (AGENTS.md):
   - integration test in `tests_integration/ingestion/test_otlp_json.py`: two inference spans
     named `chat model-a` and `chat model-b` with `gen_ai.operation.name=chat` and different
     `gen_ai.request.model` give the same component `chat` and metadata `model` per span;
     `embeddings` likewise; a span with `llm.model_name` keeps the model as component; a span
     with an unknown operation keeps the span name;
   - extend the existing GenAI test (`generate_content demo-model` → `generate_content`);
   - functional test: `journeygraph diff` on two small OTLP JSON files that differ only in the
     model reports no added or removed `llm` category.
2. Importer: in `_record_from_span`, when `genai_type` is `llm` or `embedding` and no
   component attribute matched, use the lowercased `gen_ai.operation.name`. Same code path
   serves OTLP JSON, JSON Lines, and protobuf.
3. Docs: `docs/schema.md` OTLP attribute table; `examples/google-adk/README.md` mapping table
   (`generate_content <model>` → `generate_content`) and expected output; CHANGELOG `Changed`
   with a migration note (re-run baselines before `diff` or `check --baseline`).
4. Verify: lint and typecheck locally; tests in CI only. Re-run the ADK example and the
   BigQuery example commands and update their expected output where it changes. The BigQuery
   query (`examples/google-adk-bigquery/to_journeygraph.sql`) has the same problem: it uses the
   model name as the llm component (`llm:scripted-model`); align it to a model-neutral
   component with the model in metadata.
5. Release as 0.5.0 after review; release steps per `docs/releasing.md`.

## Risks

- Users who relied on per-model nodes in 0.4.0 lose them by default; mitigated by
  `--cohort-key model` and the migration note.
- Providers that ignore the naming convention are unaffected (the rule keys off
  `gen_ai.operation.name`, not the span name).

## Progress

- 2026-12-02: problem observed and plan drafted.
- 2026-12-02: owner chose option 1 (change the default, release as 0.5.0).
- 2026-12-02: implemented. Tests: integration
  `test_genai_inference_component_is_the_operation_not_the_model`, updated
  `test_genai_semconv_attributes_set_operation_type_component_and_agent`, functional
  `tests_functional/test_genai_model_swap.py`. Importer change in `_record_from_span`. BigQuery
  query and both ADK example READMEs aligned; both examples re-run (OTLP 300 traces per variant,
  BigQuery 60 per variant) and their numbers are unchanged apart from the step names. The raw
  two-model ADK spans from the debug run now diff with `llm:generate_content` common, without
  relabeling. Tests run in CI only.
