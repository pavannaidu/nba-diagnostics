"""The single LLM call, made through the OpenAI Agents SDK against a Databricks serving endpoint."""

from __future__ import annotations

import asyncio
from functools import lru_cache

from ..config import get_workspace_client

DEFAULT_LLM_TIMEOUT_SECONDS = 120.0


@lru_cache(maxsize=1)
def configure_agents_sdk() -> None:
    from agents import set_default_openai_api, set_default_openai_client
    from agents.tracing import set_trace_processors
    from databricks_openai import AsyncDatabricksOpenAI

    set_default_openai_client(AsyncDatabricksOpenAI(workspace_client=get_workspace_client()))
    set_default_openai_api("chat_completions")
    # The SDK's own tracing exporter targets api.openai.com; MLflow spans are emitted by the pipeline instead.
    set_trace_processors([])


async def synthesize(
    model_id: str,
    instructions: str,
    user_input: str,
    *,
    timeout_seconds: float = DEFAULT_LLM_TIMEOUT_SECONDS,
) -> str:
    configure_agents_sdk()
    from agents import Agent, ModelSettings, Runner

    agent = Agent(
        name="nba_synthesis",
        instructions=instructions,
        model=model_id,
        model_settings=ModelSettings(temperature=0.0),
    )
    result = await asyncio.wait_for(Runner.run(agent, user_input, max_turns=1), timeout=timeout_seconds)
    output = result.final_output
    if not isinstance(output, str) or not output.strip():
        raise RuntimeError("The synthesis model returned no text.")
    return output
