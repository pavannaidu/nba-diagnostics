import asyncio

import pytest

from backend.agent.queries import build_genie_question, build_guidance_question, build_pubmed_query
from backend.agent.tools import EvidenceTools, extract_assistant_text, summarize_genie_message


class FakeSettings:
    catalog = "cat"
    schema = "sch"


class FakeDbx:
    settings = FakeSettings()

    def __init__(self, scalar=None, genie=None, ka=None):
        self.calls = []
        self.scalar = scalar
        self.genie = genie
        self.ka = ka

    def fetch_json_scalar(self, statement, parameters=None):
        self.calls.append((statement, parameters))
        if isinstance(self.scalar, Exception):
            raise self.scalar
        return self.scalar

    def query_genie_space(self, space_id, question):
        if isinstance(self.genie, Exception):
            raise self.genie
        return self.genie

    def call_model_serving_responses_endpoint(self, endpoint, prompt):
        if isinstance(self.ka, Exception):
            raise self.ka
        return self.ka


def test_uc_functions_use_named_parameters_not_string_interpolation():
    dbx = FakeDbx(scalar={"derived_cohort": "gi"})
    payload = "{\"note\": \"it's\"}"
    result = asyncio.run(EvidenceTools(dbx, {}).triage(payload))
    statement, parameters = dbx.calls[0]
    assert statement == "SELECT cat.sch.runtime_triage_intake(:payload_json)"
    assert parameters == {"payload_json": payload}
    assert result.payload == {"derived_cohort": "gi"}


def test_pubmed_passes_int_parameters_and_degrades_softly():
    dbx = FakeDbx(scalar=RuntimeError("eutils down"))
    result = asyncio.run(EvidenceTools(dbx, {}).pubmed("canine kidney"))
    assert dbx.calls[0][1] == {"search_query": "canine kidney", "max_results": 3, "min_publication_year": 2018}
    assert result.payload["status"] == "unavailable"
    assert result.error == "eutils down"


def test_hard_tool_failure_raises():
    with pytest.raises(RuntimeError, match="get_patient_history failed"):
        asyncio.run(EvidenceTools(FakeDbx(scalar=RuntimeError("x")), {}).history("{}"))


def test_wrong_shape_from_hard_tool_raises():
    with pytest.raises(RuntimeError, match="JSON array"):
        asyncio.run(EvidenceTools(FakeDbx(scalar={"not": "a list"}), {}).recent_test_audit("{}"))


def test_missing_genie_space_is_unavailable():
    result = asyncio.run(EvidenceTools(FakeDbx(), {}).similar_cases("q"))
    assert result.payload["status"] == "unavailable"
    assert "genie_space_id" in result.payload["error"]["message"]


def test_guidance_extracts_last_assistant_message():
    ka = {"output": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "advice"}]}]}
    result = asyncio.run(EvidenceTools(FakeDbx(ka=ka), {"knowledge_assistant_endpoint": "ka"}).guidance("q"))
    assert result.payload == "advice"
    assert result.raw_name == "ka"


def test_genie_summary_requires_completion():
    with pytest.raises(RuntimeError, match="FAILED"):
        summarize_genie_message({"status": "FAILED"})
    summary = summarize_genie_message(
        {"status": "COMPLETED", "attachments": [{"text": {"content": "answer"}}, {"query": {"query": "SELECT 1", "description": "d"}}]}
    )
    assert summary["answers"] == ["answer"]
    assert summary["queries"][0]["sql"] == "SELECT 1"


def test_extract_assistant_text_errors_without_message():
    with pytest.raises(RuntimeError):
        extract_assistant_text({"output": []})


def test_query_templates_use_triage_output():
    triage = {"derived_cohort": "renal_urinary", "active_signals": ["increased_thirst"]}
    intake = {"presenting_complaint": "drinking a lot", "life_stage": "senior"}
    assert "renal_urinary" in build_genie_question(intake, triage)
    guidance = build_guidance_question(intake, triage, ["URINALYSIS"])
    assert "increased thirst" in guidance and "URINALYSIS" in guidance
    assert "kidney" in build_pubmed_query(intake, triage)
    assert "drinking a lot" in build_pubmed_query(intake, {"derived_cohort": "unknown"})
