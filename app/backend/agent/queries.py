"""Deterministic question templates for the evidence tools."""

from __future__ import annotations

from typing import Any


PUBMED_TERMS = {
    "renal_urinary": "canine chronic kidney disease urinary diagnostic",
    "gi": "canine gastroenteritis vomiting diarrhea diagnostic",
    "endocrine_metabolic": "canine diabetes mellitus hypothyroidism diagnostic",
    "wellness": "canine wellness screening preventive diagnostics",
}


def _cohort(triage: dict[str, Any] | None) -> str:
    cohort = str((triage or {}).get("derived_cohort") or "").strip()
    return cohort if cohort and cohort not in {"unknown", "general"} else ""


def _signals(triage: dict[str, Any] | None) -> list[str]:
    signals = (triage or {}).get("active_signals")
    return [str(item).replace("_", " ") for item in signals] if isinstance(signals, list) else []


def build_genie_question(intake: dict[str, Any], triage: dict[str, Any] | None) -> str:
    cohort = _cohort(triage)
    scope = f"{cohort} visits" if cohort else "visits across all cohorts"
    life_stage = str(intake.get("life_stage") or "").strip()
    if life_stage:
        scope += f" for {life_stage} dogs"
    return (
        f"For {scope}, what are the most common top-ranked recommended diagnostics "
        "(test code and name), and how many were marked as no additional diagnostic now?"
    )


def build_guidance_question(
    intake: dict[str, Any],
    triage: dict[str, Any] | None,
    suppressed_test_codes: list[str],
) -> str:
    complaint = str(intake.get("presenting_complaint") or "an unspecified complaint").strip()
    signals = _signals(triage)
    question = f"For a dog presenting with {complaint}"
    if signals:
        question += f" (signals: {', '.join(signals)})"
    question += ", what diagnostic workflow guidance, repeat-test cautions, and abstain conditions should be considered?"
    if suppressed_test_codes:
        question += f" These tests were completed recently: {', '.join(suppressed_test_codes)}."
    return question


def build_pubmed_query(intake: dict[str, Any], triage: dict[str, Any] | None) -> str:
    terms = PUBMED_TERMS.get(_cohort(triage))
    if terms:
        return terms
    complaint = str(intake.get("presenting_complaint") or "").strip()
    return f"canine diagnostic testing {complaint}".strip()
