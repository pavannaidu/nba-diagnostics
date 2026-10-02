import asyncio
import json

import httpx
import pytest
from openai import AsyncOpenAI

from backend.agent import llm


def chat_completion(text):
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 0,
        "model": "test-model",
        "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }


@pytest.fixture
def mock_endpoint(monkeypatch):
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=chat_completion('{"ok": true}'))

    def configure():
        from agents import set_default_openai_api, set_default_openai_client
        from agents.tracing import set_trace_processors

        client = AsyncOpenAI(
            api_key="test", base_url="https://example.invalid/serving-endpoints", http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
        )
        set_default_openai_client(client)
        set_default_openai_api("chat_completions")
        set_trace_processors([])

    monkeypatch.setattr(llm, "configure_agents_sdk", configure)
    return requests


def test_synthesize_sends_instructions_and_input_through_chat_completions(mock_endpoint):
    text = asyncio.run(llm.synthesize("test-model", "SYSTEM RULES", "the evidence"))
    assert text == '{"ok": true}'
    body = mock_endpoint[0]
    assert body["model"] == "test-model"
    assert body["temperature"] == 0.0
    roles = [(message["role"], message["content"]) for message in body["messages"]]
    assert ("system", "SYSTEM RULES") in roles
    assert ("user", "the evidence") in roles
    assert "tools" not in body
