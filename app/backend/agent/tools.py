"""Async evidence fetchers backed by the existing Databricks runtime assets."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from typing import Any, Callable

from ..databricks_client import DatabricksRuntimeClient
from .tracing import record_output, traced_span


TOOL_ORDER = [
    "triage_intake",
    "get_patient_history",
    "get_recent_test_audit",
    "similar_case_genie",
    "diagnostic_guidance_ka",
    "query_pubmed",
    "get_test_metadata",
]
TEXT_LIMIT = 6000
PUBMED_MAX_RESULTS = 3
PUBMED_MIN_YEAR = 2018


@dataclass
class ToolResult:
    name: str
    raw_name: str
    arguments: dict[str, Any]
    payload: Any
    duration_ms: int
    step: int
    error: str | None = None


def unavailable_payload(exc: Exception) -> dict[str, Any]:
    return {"status": "unavailable", "error": {"type": type(exc).__name__, "message": str(exc)[:320]}}


def extract_assistant_text(payload: dict[str, Any]) -> str:
    messages: list[str] = []
    for item in payload.get("output", []):
        if item.get("type") != "message" or item.get("role") != "assistant":
            continue
        parts = [
            content.get("text")
            for content in item.get("content", [])
            if content.get("type") == "output_text" and content.get("text")
        ]
        if parts:
            messages.append("\n".join(parts))
    if not messages:
        raise RuntimeError("Knowledge assistant returned no text.")
    return messages[-1]


def summarize_genie_message(message: dict[str, Any]) -> dict[str, Any]:
    status = str(message.get("status", "")).upper()
    if status != "COMPLETED":
        raise RuntimeError(f"Genie conversation ended with status {status or 'unknown'}: {message.get('error')}")
    answers: list[str] = []
    queries: list[dict[str, Any]] = []
    for attachment in message.get("attachments") or []:
        content = (attachment.get("text") or {}).get("content")
        if content:
            answers.append(content)
        query = attachment.get("query") or {}
        if query.get("query") or query.get("description"):
            queries.append({"description": query.get("description"), "sql": query.get("query")})
    return {"status": "ok", "answers": answers, "queries": queries}


class EvidenceTools:
    def __init__(self, dbx: DatabricksRuntimeClient, runtime_config: dict[str, str]):
        self.dbx = dbx
        self.runtime_config = runtime_config
        self.fq = f"{dbx.settings.catalog}.{dbx.settings.schema}"

    async def _run(
        self,
        name: str,
        raw_name: str,
        arguments: dict[str, Any],
        fn: Callable[[], Any],
        *,
        soft: bool,
    ) -> ToolResult:
        step = TOOL_ORDER.index(name) + 1

        def call() -> tuple[Any, int, str | None]:
            started = time.perf_counter()
            error: str | None = None
            with traced_span(name, inputs=arguments) as span:
                try:
                    payload = fn()
                except Exception as exc:  # noqa: BLE001
                    if not soft:
                        raise RuntimeError(f"{name} failed: {exc}") from exc
                    payload = unavailable_payload(exc)
                    error = str(exc)
                record_output(span, payload)
            return payload, int((time.perf_counter() - started) * 1000), error

        payload, duration_ms, error = await asyncio.to_thread(call)
        return ToolResult(name, raw_name, arguments, payload, duration_ms, step, error)

    def _function(self, function_name: str, parameters: dict[str, str | int]) -> Any:
        markers = ", ".join(f":{key}" for key in parameters)
        return self.dbx.fetch_json_scalar(
            f"SELECT {self.fq}.{function_name}({markers})",
            parameters,
        )

    async def triage(self, payload_json: str) -> ToolResult:
        def fn() -> dict[str, Any]:
            payload = self._function("runtime_triage_intake", {"payload_json": payload_json})
            if not isinstance(payload, dict):
                raise RuntimeError("runtime_triage_intake did not return a JSON object.")
            return payload

        return await self._run(
            "triage_intake",
            f"{self.fq}.runtime_triage_intake",
            {"payload_json": payload_json},
            fn,
            soft=False,
        )

    async def history(self, payload_json: str) -> ToolResult:
        def fn() -> dict[str, Any]:
            payload = self._function("runtime_get_patient_history", {"payload_json": payload_json})
            if not isinstance(payload, dict):
                raise RuntimeError("runtime_get_patient_history did not return a JSON object.")
            return payload

        return await self._run(
            "get_patient_history",
            f"{self.fq}.runtime_get_patient_history",
            {"payload_json": payload_json},
            fn,
            soft=False,
        )

    async def recent_test_audit(self, payload_json: str) -> ToolResult:
        def fn() -> list[Any]:
            payload = self._function("runtime_get_recent_test_audit", {"payload_json": payload_json})
            if not isinstance(payload, list):
                raise RuntimeError("runtime_get_recent_test_audit did not return a JSON array.")
            return payload

        return await self._run(
            "get_recent_test_audit",
            f"{self.fq}.runtime_get_recent_test_audit",
            {"payload_json": payload_json},
            fn,
            soft=False,
        )

    async def similar_cases(self, question: str) -> ToolResult:
        space_id = self.runtime_config.get("genie_space_id") or ""

        def fn() -> dict[str, Any]:
            if not space_id:
                raise RuntimeError("genie_space_id is missing from runtime_config.")
            return summarize_genie_message(self.dbx.query_genie_space(space_id, question))

        return await self._run(
            "similar_case_genie",
            f"genie:{space_id or 'unconfigured'}",
            {"question": question},
            fn,
            soft=True,
        )

    async def guidance(self, question: str) -> ToolResult:
        endpoint = self.runtime_config.get("knowledge_assistant_endpoint") or ""

        def fn() -> str:
            if not endpoint:
                raise RuntimeError("knowledge_assistant_endpoint is missing from runtime_config.")
            payload = self.dbx.call_model_serving_responses_endpoint(endpoint, question)
            return extract_assistant_text(payload)[:TEXT_LIMIT]

        return await self._run(
            "diagnostic_guidance_ka",
            endpoint or "knowledge_assistant:unconfigured",
            {"question": question},
            fn,
            soft=True,
        )

    async def pubmed(self, search_query: str) -> ToolResult:
        arguments = {
            "search_query": search_query,
            "max_results": PUBMED_MAX_RESULTS,
            "min_publication_year": PUBMED_MIN_YEAR,
        }

        def fn() -> Any:
            return self._function("runtime_query_pubmed", arguments)

        return await self._run(
            "query_pubmed",
            f"{self.fq}.runtime_query_pubmed",
            arguments,
            fn,
            soft=True,
        )

    async def test_metadata(self, test_codes: list[str]) -> ToolResult:
        codes_json = json.dumps(test_codes)

        def fn() -> list[Any]:
            payload = self._function("runtime_get_test_metadata", {"test_codes": codes_json})
            if not isinstance(payload, list):
                raise RuntimeError("runtime_get_test_metadata did not return a JSON array.")
            return payload

        return await self._run(
            "get_test_metadata",
            f"{self.fq}.runtime_get_test_metadata",
            {"test_codes": codes_json},
            fn,
            soft=False,
        )
