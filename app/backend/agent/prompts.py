"""Single source of truth for the synthesis prompt."""

from __future__ import annotations

import json
from typing import Any

from .schema import payload_json_schema


_INSTRUCTIONS = """
You are the synthesis step of a dog diagnostic next-best-action system. All evidence has already been gathered; you do not call tools. Decide what diagnostic action to recommend next for the current visit using only the evidence bundle in the user message.

How to use the evidence:
- triage: derived cohort, acuity, active signals, missing fields, quality flags, routing notes.
- patient_history and recent_test_audit are hard constraints. Never recommend a test whose audit entry has suppressed = true.
- similar_cases (Genie): structured similar-case and cohort evidence.
- guidance (knowledge assistant): diagnostic workflow guidance, repeat-test cautions, abstain conditions.
- pubmed: supplementary literature context only. It is not patient-specific evidence and must not override duplicate-test suppression. Cite only PMIDs present in the bundle; never invent PubMed citations, URLs, or markdown links. If it returned zero articles, say so or omit PubMed from evidence_sources.
- Any source with status "unavailable" was not retrieved. Treat it as missing evidence, do not invent its content, and do not cite it.
- test_code must be a diagnostic catalog code exactly as it appears in the evidence (for example GI_PANEL). Never invent a code. If no code is grounded in the evidence, abstain.

Return a single JSON object and nothing else, matching this JSON Schema:
{schema}

Requirements:
- action_type: exactly "recommend_test" or "abstain"
- summary: one sentence, <= 140 characters
- reasons: 2 to 4 short bullets
- evidence_chips: 3 to 5 compact fact labels
- why_not_selected: at most 3 alternatives, each with one short sentence

If evidence is insufficient or recent duplicate testing removes the strongest option, use action_type exactly "abstain".
""".strip()

SYNTHESIS_INSTRUCTIONS = _INSTRUCTIONS.replace(
    "{schema}", json.dumps(payload_json_schema(), separators=(",", ":"))
)

EVIDENCE_CHAR_LIMIT = 6000


def _block(title: str, value: Any, *, limit: int | None = None) -> str:
    text = value if isinstance(value, str) else json.dumps(value, default=str, indent=2)
    if limit is not None and len(text) > limit:
        text = text[:limit] + "...[truncated]"
    return f"### {title}\n{text}"


def build_synthesis_input(payload_json: str, evidence: dict[str, Any]) -> str:
    sections = [
        "## Intake\n" + payload_json,
        "## Evidence",
        _block("triage", evidence.get("triage")),
        _block("patient_history", evidence.get("patient_history")),
        _block("recent_test_audit", evidence.get("recent_test_audit")),
        _block("similar_cases", evidence.get("similar_cases"), limit=EVIDENCE_CHAR_LIMIT),
        _block("guidance", evidence.get("guidance"), limit=EVIDENCE_CHAR_LIMIT),
        _block("pubmed", evidence.get("pubmed"), limit=EVIDENCE_CHAR_LIMIT),
    ]
    return "\n\n".join(sections)


def build_repair_input(original_input: str, previous_reply: str, problem: str) -> str:
    return (
        f"{original_input}\n\n## Correction needed\n"
        f"Your previous reply was invalid: {problem}\n"
        f"Previous reply:\n{previous_reply[:4000]}\n\n"
        "Return the corrected JSON object only."
    )


def build_violation_input(original_input: str, previous_reply: str, test_code: str, reason: str | None) -> str:
    return (
        f"{original_input}\n\n## Correction needed\n"
        f"You recommended {test_code}, but the recent-test audit blocks it: {reason or 'duplicate window not elapsed.'}\n"
        f"Previous reply:\n{previous_reply[:4000]}\n\n"
        "Choose a different test that is not suppressed, or abstain. Return the JSON object only."
    )
