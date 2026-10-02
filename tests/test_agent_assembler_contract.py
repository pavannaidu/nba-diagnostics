"""The pipeline output must satisfy the real tool-contract check and assembler."""

import asyncio

from backend.models import EditableVisitInput
from backend.recommendation_assembler import RecommendationAssembler
from backend.service import RecommendationService
from backend.agent.pipeline import run_agent_pipeline
from backend.supervisor_runtime import TRACE_TOOL_ORDER

from test_agent_pipeline import PAYLOAD_JSON, SUPPRESSED, FakeLLM, FakeTools, reply


class FakeRepository:
    def fetch_patient_record(self, patient_id):
        return {}


INTAKE = EditableVisitInput(patient_id="P1", as_of_ts="2026-01-01", presenting_complaint="vomiting", severity="moderate", vomiting=True)


def assemble(audit=None, replies=None):
    parsed = asyncio.run(
        run_agent_pipeline(
            PAYLOAD_JSON,
            model_id="m",
            dbx=None,
            synthesize=FakeLLM(*(replies or [reply()])),
            tools=FakeTools(audit=audit),
        )
    )
    RecommendationService().validate_runtime_tool_contract(parsed)
    result = RecommendationAssembler(FakeRepository()).build_completed_result(
        intake=INTAKE,
        parsed_response=parsed,
        supervisor_name="m",
        supervisor_run_id=parsed["response_id"],
        total_duration_ms=10,
        synthesis_duration_ms=parsed["synthesis_duration_ms"],
        agent_target_id="agents_sdk",
        agent_target_label="Agents SDK (in-app)",
    )
    return result


def test_completed_result_shape():
    result = assemble()
    assert result["status"] == "completed"
    assert result["visit"]["derived_cohort"] == "gi"
    assert result["recommendation"]["action_type"] == "recommend_test"
    assert result["recommendation"]["test_code"] == "GI_PANEL"


def test_trace_steps_cover_every_tool_with_real_durations():
    steps = assemble()["trace_steps"]
    tool_steps = steps[: len(TRACE_TOOL_ORDER)]
    assert [step["status"] for step in tool_steps] == ["completed"] * len(TRACE_TOOL_ORDER)
    assert all(step["duration_ms"] == 5 for step in tool_steps)
    assert steps[-1]["label"] == "Agents SDK (in-app) synthesis"
    assert steps[-1]["status"] == "completed"


def test_suppressed_test_is_listed_and_not_recommended():
    result = assemble(audit=SUPPRESSED, replies=[reply(), reply(code="FECAL_PCR")])
    assert result["recommendation"]["test_code"] == "FECAL_PCR"
    assert "GI_PANEL" in {item["test_code"] for item in result["suppressed_duplicates"]}
