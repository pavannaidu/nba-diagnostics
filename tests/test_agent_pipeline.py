import asyncio
import json

import pytest

from backend.agent.pipeline import PipelineError, run_agent_pipeline
from backend.agent.tools import TOOL_ORDER, ToolResult, unavailable_payload


INTAKE = {"patient_id": "P1", "presenting_complaint": "vomiting", "life_stage": "adult"}
PAYLOAD_JSON = json.dumps(INTAKE)


def reply(action="recommend_test", code="GI_PANEL", **extra):
    body = {
        "action_type": action,
        "test_code": code if action == "recommend_test" else None,
        "test_name": "Test" if action == "recommend_test" else None,
        "summary": "Summary.",
        "reasons": ["a", "b"],
        "evidence_chips": ["x", "y", "z"],
    }
    body.update(extra)
    return json.dumps(
        {
            "visit_summary": {"derived_cohort": "model_guess"},
            "recommendation": body,
            "why_not_selected": [
                {"test_code": "FECAL_PCR", "test_name": "Fecal PCR", "disposition": "not_selected", "why_not_selected": "Lower yield."}
            ],
        }
    )


class FakeTools:
    def __init__(self, audit=None, hard_failure=None, soft_failures=()):
        self.audit = audit if audit is not None else []
        self.hard_failure = hard_failure
        self.soft_failures = set(soft_failures)
        self.metadata_codes = None

    def _result(self, name, payload, arguments=None):
        if name in self.soft_failures:
            payload = unavailable_payload(RuntimeError("boom"))
        return ToolResult(name, f"raw:{name}", arguments or {}, payload, 5, TOOL_ORDER.index(name) + 1)

    async def triage(self, payload_json):
        if self.hard_failure == "triage_intake":
            raise RuntimeError("triage_intake failed: warehouse down")
        return self._result("triage_intake", {"derived_cohort": "gi", "active_signals": ["vomiting"]})

    async def history(self, payload_json):
        return self._result("get_patient_history", {"history_found": False})

    async def recent_test_audit(self, payload_json):
        return self._result("get_recent_test_audit", self.audit)

    async def similar_cases(self, question):
        return self._result("similar_case_genie", {"status": "ok", "answers": ["gi"]}, {"question": question})

    async def guidance(self, question):
        return self._result("diagnostic_guidance_ka", "guidance text", {"question": question})

    async def pubmed(self, search_query):
        return self._result("query_pubmed", [], {"search_query": search_query})

    async def test_metadata(self, test_codes):
        self.metadata_codes = test_codes
        return self._result("get_test_metadata", [{"test_code": code} for code in test_codes])


class FakeLLM:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.inputs = []

    async def __call__(self, model_id, instructions, user_input):
        self.inputs.append(user_input)
        return self.replies.pop(0)


def run(tools, llm):
    return asyncio.run(run_agent_pipeline(PAYLOAD_JSON, model_id="m", dbx=None, synthesize=llm, tools=tools))


SUPPRESSED = [
    {"test_code": "GI_PANEL", "suppressed": True, "suppression_reason": "Done 10 days ago."},
    {"test_code": "FECAL_PCR", "suppressed": False},
]


def test_happy_path_matches_assembler_contract():
    tools = FakeTools()
    parsed = run(tools, FakeLLM(reply()))

    assert set(parsed["tool_outputs"]) == set(TOOL_ORDER)
    assert [call["name"] for call in parsed["tool_calls"][:3]] == [
        "triage_intake",
        "get_patient_history",
        "get_recent_test_audit",
    ]
    assert all(call["raw_name"] and call["call_id"] for call in parsed["tool_calls"])
    assert parsed["assistant_payload"]["recommendation"]["test_code"] == "GI_PANEL"
    assert parsed["assistant_payload"]["visit_summary"]["derived_cohort"] == "gi"
    assert parsed["response_id"]
    assert isinstance(parsed["synthesis_duration_ms"], int)
    assert tools.metadata_codes == ["GI_PANEL", "FECAL_PCR"]


def test_evidence_reaches_the_prompt():
    llm = FakeLLM(reply())
    run(FakeTools(), llm)
    assert "guidance text" in llm.inputs[0]
    assert "vomiting" in llm.inputs[0]


def test_invalid_reply_gets_one_repair():
    llm = FakeLLM("not json", reply())
    parsed = run(FakeTools(), llm)
    assert len(llm.inputs) == 2
    assert "Correction needed" in llm.inputs[1]
    assert parsed["assistant_payload"]["recommendation"]["action_type"] == "recommend_test"


def test_two_invalid_replies_fail_with_partial_evidence():
    with pytest.raises(PipelineError) as caught:
        run(FakeTools(), FakeLLM("not json", "still not json"))
    assert "valid recommendation payload" in str(caught.value)
    assert "query_pubmed" in caught.value.parsed["tool_outputs"]
    assert caught.value.synthesis_duration_ms is not None


def test_suppressed_recommendation_is_retried():
    llm = FakeLLM(reply(), reply(code="FECAL_PCR"))
    parsed = run(FakeTools(audit=SUPPRESSED), llm)
    assert "Done 10 days ago." in llm.inputs[1]
    assert parsed["assistant_payload"]["recommendation"]["test_code"] == "FECAL_PCR"


def test_still_suppressed_after_retry_becomes_abstain():
    tools = FakeTools(audit=SUPPRESSED)
    parsed = run(tools, FakeLLM(reply(), reply()))
    recommendation = parsed["assistant_payload"]["recommendation"]
    assert recommendation["action_type"] == "abstain"
    assert recommendation["test_code"] is None
    assert "GI_PANEL" not in (tools.metadata_codes or [])


def test_hard_tool_failure_raises_pipeline_error():
    with pytest.raises(PipelineError, match="warehouse down") as caught:
        run(FakeTools(hard_failure="triage_intake"), FakeLLM(reply()))
    assert caught.value.parsed["assistant_payload"] is None


def test_soft_tool_failure_does_not_stop_the_run():
    llm = FakeLLM(reply())
    parsed = run(FakeTools(soft_failures={"similar_case_genie"}), llm)
    assert parsed["tool_outputs"]["similar_case_genie"]["payload"]["status"] == "unavailable"
    assert '"status": "unavailable"' in llm.inputs[0]
    assert parsed["assistant_payload"] is not None
