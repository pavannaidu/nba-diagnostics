import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from compare_agent_targets import aggregate, compare_summaries, passes_gate, summarize_run  # noqa: E402


def result(action="recommend_test", code="GI_PANEL", status="completed", suppressed=(), alternatives=()):
    return {
        "status": status,
        "message": "x",
        "visit": {"derived_cohort": "gi"},
        "recommendation": {"action_type": action, "test_code": code},
        "suppressed_duplicates": [{"test_code": item} for item in suppressed],
        "why_not_selected": [{"test_code": item} for item in alternatives],
        "evidence_sources": [{"source_type": "genie"}, {"source_type": "pubmed"}],
        "total_duration_ms": 10,
    }


def row(baseline, candidate):
    baseline, candidate = summarize_run(baseline), summarize_run(candidate)
    return {"baseline": baseline, "candidate": candidate, "comparison": compare_summaries(baseline, candidate)}


def test_summarize_run_flattens_result():
    summary = summarize_run(result(suppressed=["FECAL_PCR"], alternatives=["WELLNESS_PANEL"]))
    assert summary["suppressed_codes"] == ["FECAL_PCR"]
    assert summary["alternatives"] == ["WELLNESS_PANEL"]
    assert summary["evidence_types"] == ["genie", "pubmed"]
    assert summary["message"] is None


def test_matching_runs_pass_the_gate():
    totals = aggregate([row(result(), result()), row(result(action="abstain", code=None), result(action="abstain", code=None))])
    assert totals["same_action"] == 2 and totals["same_test"] == 2
    assert passes_gate(totals, 0.8)


def test_duplicate_violation_fails_the_gate_even_when_everything_matches():
    bad = result(suppressed=["GI_PANEL"])
    totals = aggregate([row(bad, bad)])
    assert totals["candidate_duplicate_violations"] == 1
    assert not passes_gate(totals, 0.0)


def test_candidate_completing_fewer_cases_fails_the_gate():
    totals = aggregate([row(result(), result(status="unavailable", code=None, action=None))])
    assert totals["candidate_completed"] < totals["baseline_completed"]
    assert not passes_gate(totals, 0.0)


def test_low_action_agreement_fails_and_empty_run_fails():
    totals = aggregate([row(result(), result(action="abstain", code=None))])
    assert not passes_gate(totals, 0.8)
    assert not passes_gate(aggregate([]), 0.0)
