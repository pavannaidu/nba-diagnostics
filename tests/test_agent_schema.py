import json

import pytest

from backend.agent.schema import PayloadError, extract_json_object, parse_payload


def valid_payload(**recommendation):
    body = {
        "action_type": "recommend_test",
        "test_code": "GI_PANEL",
        "test_name": "GI Panel",
        "summary": "Run the GI panel.",
        "reasons": ["Vomiting for 3 days", "No recent GI panel"],
        "evidence_chips": ["GI cohort", "No duplicate", "Similar cases"],
    }
    body.update(recommendation)
    return {"visit_summary": {"derived_cohort": "gi"}, "recommendation": body}


def test_parses_plain_json():
    payload = parse_payload(json.dumps(valid_payload()))
    assert payload.recommendation.test_code == "GI_PANEL"
    assert payload.why_not_selected == []


def test_parses_fenced_json_with_prose():
    text = "Here you go:\n```json\n" + json.dumps(valid_payload()) + "\n```"
    assert parse_payload(text).visit_summary.derived_cohort == "gi"


def test_abstain_needs_no_test_code():
    payload = parse_payload(json.dumps(valid_payload(action_type="abstain", test_code=None, test_name=None)))
    assert payload.recommendation.action_type == "abstain"


def test_recommend_requires_test_code():
    with pytest.raises(PayloadError, match="test_code"):
        parse_payload(json.dumps(valid_payload(test_code=None)))


def test_rejects_unknown_action_type():
    with pytest.raises(PayloadError, match="action_type"):
        parse_payload(json.dumps(valid_payload(action_type="order_everything")))


def test_rejects_non_json():
    with pytest.raises(PayloadError):
        parse_payload("I recommend the GI panel.")
    assert extract_json_object(None) is None
