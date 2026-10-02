#!/usr/bin/env python3
"""Run sample cases through two agent targets and report where they disagree.

Needs workspace access (DATABRICKS_PROFILE or DATABRICKS_HOST/TOKEN), same as the app.
Example: PYTHONPATH=app python scripts/compare_agent_targets.py --baseline supervisor --candidate agents_sdk
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

from backend.models import EditableVisitInput  # noqa: E402
from backend.service import RecommendationService  # noqa: E402


def summarize_run(result: dict[str, Any]) -> dict[str, Any]:
    recommendation = result.get("recommendation") or {}
    return {
        "status": result.get("status"),
        "message": result.get("message") if result.get("status") != "completed" else None,
        "action_type": recommendation.get("action_type"),
        "test_code": recommendation.get("test_code"),
        "cohort": (result.get("visit") or {}).get("derived_cohort"),
        "suppressed_codes": sorted(
            item["test_code"] for item in result.get("suppressed_duplicates", []) if item.get("test_code")
        ),
        "alternatives": [item.get("test_code") for item in result.get("why_not_selected", [])],
        "evidence_types": sorted({item.get("source_type") for item in result.get("evidence_sources", [])} - {None}),
        "total_duration_ms": result.get("total_duration_ms"),
    }


def violates_duplicate_rule(summary: dict[str, Any]) -> bool:
    return summary["action_type"] == "recommend_test" and summary["test_code"] in summary["suppressed_codes"]


def compare_summaries(baseline: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    return {
        "both_completed": baseline["status"] == "completed" and candidate["status"] == "completed",
        "same_action": baseline["action_type"] == candidate["action_type"],
        "same_test": baseline["test_code"] == candidate["test_code"],
        "same_cohort": baseline["cohort"] == candidate["cohort"],
        "candidate_duplicate_violation": violates_duplicate_rule(candidate),
        "candidate_test_in_baseline_alternatives": (
            candidate["test_code"] in baseline["alternatives"] if candidate["test_code"] else False
        ),
    }


def aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(rows)
    completed = [row for row in rows if row["comparison"]["both_completed"]]
    return {
        "cases": total,
        "baseline_completed": sum(row["baseline"]["status"] == "completed" for row in rows),
        "candidate_completed": sum(row["candidate"]["status"] == "completed" for row in rows),
        "same_action": sum(row["comparison"]["same_action"] for row in completed),
        "same_test": sum(row["comparison"]["same_test"] for row in completed),
        "same_cohort": sum(row["comparison"]["same_cohort"] for row in completed),
        "candidate_duplicate_violations": sum(row["comparison"]["candidate_duplicate_violation"] for row in rows),
        "compared": len(completed),
    }


def passes_gate(totals: dict[str, Any], min_same_action: float) -> bool:
    if totals["cases"] == 0 or totals["compared"] == 0:
        return False
    if totals["candidate_completed"] < totals["baseline_completed"]:
        return False
    if totals["candidate_duplicate_violations"] > 0:
        return False
    return totals["same_action"] / totals["compared"] >= min_same_action


async def run_case(service: RecommendationService, case: dict[str, Any], target_id: str, model_id: str | None) -> dict[str, Any]:
    intake = EditableVisitInput(**{key: value for key, value in case.items() if key != "sample_label"})
    result = await service.run_live_recommendation(intake, agent_target_id=target_id, custom_agent_model_id=model_id)
    return summarize_run(result)


async def main_async(args: argparse.Namespace) -> int:
    service = RecommendationService()
    cases = await asyncio.to_thread(service.list_sample_cases)
    if args.limit:
        cases = cases[: args.limit]

    rows: list[dict[str, Any]] = []
    for case in cases:
        baseline = await run_case(service, case, args.baseline, None)
        candidate = await run_case(service, case, args.candidate, args.candidate_model)
        rows.append(
            {
                "case": case.get("sample_label"),
                "baseline": baseline,
                "candidate": candidate,
                "comparison": compare_summaries(baseline, candidate),
            }
        )
        print(
            f"{case.get('sample_label')}: {baseline['action_type']}/{baseline['test_code']} vs "
            f"{candidate['action_type']}/{candidate['test_code']} "
            f"({baseline['total_duration_ms']}ms vs {candidate['total_duration_ms']}ms)",
            flush=True,
        )

    totals = aggregate(rows)
    passed = passes_gate(totals, args.min_same_action)
    report = {"baseline": args.baseline, "candidate": args.candidate, "totals": totals, "gate_passed": passed, "cases": rows}
    if args.output:
        Path(args.output).write_text(json.dumps(report, indent=2, default=str))
    print(json.dumps({"totals": totals, "gate_passed": passed}, indent=2))
    return 0 if passed else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", default="supervisor")
    parser.add_argument("--candidate", default="agents_sdk")
    parser.add_argument("--candidate-model", default=None, help="LLM endpoint for the candidate target.")
    parser.add_argument("--limit", type=int, default=0, help="Only run the first N sample cases.")
    parser.add_argument("--min-same-action", type=float, default=0.8)
    parser.add_argument("--output", default="", help="Write the full JSON report here.")
    return asyncio.run(main_async(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
