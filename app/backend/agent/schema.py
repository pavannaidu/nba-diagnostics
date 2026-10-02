"""Schema for the synthesis step's JSON output."""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError, model_validator


class PayloadError(ValueError):
    """The model reply could not be parsed into a RecommendationPayload."""


class VisitSummaryPayload(BaseModel):
    derived_cohort: str = Field(description="Cohort taken from the triage output.")


class RecommendationBody(BaseModel):
    action_type: Literal["recommend_test", "abstain"]
    test_code: str | None = Field(
        default=None,
        description="Diagnostic catalog code exactly as it appears in the evidence. Null when abstaining.",
    )
    test_name: str | None = Field(default=None, description="Human-readable test name. Null when abstaining.")
    summary: str = Field(description="One sentence, at most 140 characters.")
    reasons: list[str] = Field(description="2 to 4 short bullets.")
    evidence_chips: list[str] = Field(description="3 to 5 compact fact labels.")

    @model_validator(mode="after")
    def require_test_when_recommending(self) -> "RecommendationBody":
        if self.action_type == "recommend_test" and not (self.test_code or "").strip():
            raise ValueError("recommendation.test_code is required when action_type is recommend_test.")
        return self


class AlternativeBody(BaseModel):
    test_code: str | None = None
    test_name: str | None = None
    disposition: Literal["not_selected", "suppressed_duplicate", "insufficient_evidence"]
    why_not_selected: str = Field(description="One short sentence.")


class EvidenceSourceBody(BaseModel):
    source_type: str
    source_label: str
    summary: str


class RecommendationPayload(BaseModel):
    visit_summary: VisitSummaryPayload
    recommendation: RecommendationBody
    why_not_selected: list[AlternativeBody] = Field(
        default_factory=list,
        description="At most 3 alternatives considered but not selected.",
    )
    evidence_sources: list[EvidenceSourceBody] = Field(default_factory=list)


def payload_json_schema() -> dict[str, Any]:
    return RecommendationPayload.model_json_schema()


def extract_json_object(text: str | None) -> dict[str, Any] | None:
    if not text:
        return None
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`").strip()
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:].strip()

    candidates = [cleaned]
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        candidates.append(cleaned[start : end + 1])

    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def parse_payload(text: str | None) -> RecommendationPayload:
    raw = extract_json_object(text)
    if raw is None:
        raise PayloadError("Reply was not a JSON object.")
    try:
        return RecommendationPayload.model_validate(raw)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}" for error in exc.errors()
        )
        raise PayloadError(problems) from exc
