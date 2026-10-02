"""Deterministic evidence gathering followed by one schema-validated synthesis call."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import Any, Awaitable, Callable

from ..databricks_client import DatabricksRuntimeClient
from .prompts import SYNTHESIS_INSTRUCTIONS, build_repair_input, build_synthesis_input, build_violation_input
from .queries import build_genie_question, build_guidance_question, build_pubmed_query
from .schema import PayloadError, RecommendationPayload, parse_payload
from .tools import EvidenceTools, ToolResult
from .tracing import current_trace_id, record_output, traced_span


Synthesize = Callable[[str, str, str], Awaitable[str]]

ABSTAIN_SUMMARY = "Recent duplicate testing blocks the proposed test; no additional diagnostic now."


class PipelineError(RuntimeError):
    """A pipeline stage failed. Carries whatever evidence was gathered so the trace stays useful."""

    def __init__(self, message: str, parsed: dict[str, Any] | None = None, synthesis_duration_ms: int | None = None):
        super().__init__(message)
        self.parsed = parsed
        self.synthesis_duration_ms = synthesis_duration_ms


def suppressed_audit_entries(audit: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(audit, list):
        return {}
    return {
        str(entry["test_code"]): entry
        for entry in audit
        if isinstance(entry, dict) and entry.get("suppressed") is True and entry.get("test_code")
    }


def coerce_to_abstain(payload: RecommendationPayload) -> RecommendationPayload:
    body = payload.recommendation.model_copy(
        update={"action_type": "abstain", "test_code": None, "test_name": None, "summary": ABSTAIN_SUMMARY}
    )
    return payload.model_copy(update={"recommendation": body})


def alternative_codes(payload: RecommendationPayload) -> list[str]:
    codes = [payload.recommendation.test_code] + [item.test_code for item in payload.why_not_selected]
    seen: list[str] = []
    for code in codes:
        if code and code not in seen:
            seen.append(code)
    return seen


def _record(tool_calls: list[dict[str, Any]], tool_outputs: dict[str, Any], result: ToolResult) -> None:
    tool_calls.append(
        {
            "call_id": uuid.uuid4().hex,
            "id": uuid.uuid4().hex,
            "raw_name": result.raw_name,
            "name": result.name,
            "step": result.step,
            "arguments": result.arguments,
        }
    )
    tool_outputs[result.name] = {
        "payload": result.payload,
        "duration_ms": result.duration_ms,
        "step": result.step,
        "raw_name": result.raw_name,
    }


async def _gather(stage: list[Awaitable[ToolResult]]) -> tuple[list[ToolResult], list[BaseException]]:
    results = await asyncio.gather(*stage, return_exceptions=True)
    return (
        [item for item in results if isinstance(item, ToolResult)],
        [item for item in results if isinstance(item, BaseException)],
    )


async def run_agent_pipeline(
    payload_json: str,
    *,
    model_id: str,
    dbx: DatabricksRuntimeClient,
    runtime_config: dict[str, str] | None = None,
    synthesize: Synthesize | None = None,
    tools: EvidenceTools | None = None,
) -> dict[str, Any]:
    """Return the parsed-response dict the recommendation assembler consumes."""
    if synthesize is None:
        from .llm import synthesize as default_synthesize

        synthesize = default_synthesize
    if tools is None:
        tools = EvidenceTools(dbx, runtime_config if runtime_config is not None else dbx.current_runtime_config())

    intake = json.loads(payload_json)
    tool_calls: list[dict[str, Any]] = []
    tool_outputs: dict[str, Any] = {}
    parsed: dict[str, Any] = {
        "response_id": None,
        "assistant_text": None,
        "assistant_payload": None,
        "tool_calls": tool_calls,
        "tool_outputs": tool_outputs,
    }

    def fail(message: str, synthesis_ms: int | None = None) -> PipelineError:
        return PipelineError(message, parsed=parsed, synthesis_duration_ms=synthesis_ms)

    with traced_span("nba_recommendation", span_type="AGENT", inputs={"model_id": model_id}) as root:
        parsed["response_id"] = current_trace_id() or uuid.uuid4().hex

        stage_one, errors = await _gather(
            [tools.triage(payload_json), tools.history(payload_json), tools.recent_test_audit(payload_json)]
        )
        for result in stage_one:
            _record(tool_calls, tool_outputs, result)
        if errors:
            raise fail("; ".join(str(error) for error in errors))

        triage = tool_outputs["triage_intake"]["payload"]
        audit = tool_outputs["get_recent_test_audit"]["payload"]
        suppressed = suppressed_audit_entries(audit)

        stage_two, errors = await _gather(
            [
                tools.similar_cases(build_genie_question(intake, triage)),
                tools.guidance(build_guidance_question(intake, triage, sorted(suppressed))),
                tools.pubmed(build_pubmed_query(intake, triage)),
            ]
        )
        for result in stage_two:
            _record(tool_calls, tool_outputs, result)
        if errors:
            raise fail("; ".join(str(error) for error in errors))

        evidence = {
            "triage": triage,
            "patient_history": tool_outputs["get_patient_history"]["payload"],
            "recent_test_audit": audit,
            "similar_cases": tool_outputs["similar_case_genie"]["payload"],
            "guidance": tool_outputs["diagnostic_guidance_ka"]["payload"],
            "pubmed": tool_outputs["query_pubmed"]["payload"],
        }
        user_input = build_synthesis_input(payload_json, evidence)

        synthesis_started = time.perf_counter()

        def synthesis_ms() -> int:
            return int((time.perf_counter() - synthesis_started) * 1000)

        async def call_model(prompt: str) -> str:
            with traced_span("synthesis", span_type="LLM", inputs={"model_id": model_id}) as span:
                reply = await synthesize(model_id, SYNTHESIS_INSTRUCTIONS, prompt)
                record_output(span, reply)
            return reply

        try:
            reply = await call_model(user_input)
            try:
                payload = parse_payload(reply)
            except PayloadError as exc:
                reply = await call_model(build_repair_input(user_input, reply, str(exc)))
                payload = parse_payload(reply)

            blocked = suppressed.get(payload.recommendation.test_code or "")
            if payload.recommendation.action_type == "recommend_test" and blocked:
                reply = await call_model(
                    build_violation_input(
                        user_input,
                        reply,
                        payload.recommendation.test_code or "",
                        blocked.get("suppression_reason"),
                    )
                )
                payload = parse_payload(reply)
                if payload.recommendation.test_code in suppressed:
                    payload = coerce_to_abstain(payload)
        except PayloadError as exc:
            raise fail(f"Synthesis did not return a valid recommendation payload: {exc}", synthesis_ms()) from exc
        except Exception as exc:  # noqa: BLE001
            raise fail(f"Synthesis failed: {type(exc).__name__}: {exc}", synthesis_ms()) from exc
        parsed["synthesis_duration_ms"] = synthesis_ms()

        codes = alternative_codes(payload)
        if codes:
            try:
                _record(tool_calls, tool_outputs, await tools.test_metadata(codes))
            except Exception as exc:  # noqa: BLE001
                raise fail(str(exc), parsed["synthesis_duration_ms"]) from exc

        assistant_payload = payload.model_dump(mode="json")
        derived_cohort = triage.get("derived_cohort") if isinstance(triage, dict) else None
        if derived_cohort:
            assistant_payload["visit_summary"]["derived_cohort"] = derived_cohort
        parsed["assistant_payload"] = assistant_payload
        parsed["assistant_text"] = json.dumps(assistant_payload, separators=(",", ":"))
        record_output(root, assistant_payload)

    return parsed
