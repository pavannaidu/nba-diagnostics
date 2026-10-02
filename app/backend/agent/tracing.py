"""Optional MLflow tracing. Everything here is a no-op unless an experiment is configured."""

from __future__ import annotations

import json
import logging
import os
from contextlib import contextmanager
from functools import lru_cache
from typing import Any, Iterator

from ..config import is_databricks_app


LOGGER = logging.getLogger(__name__)


def preview(value: Any, limit: int = 4000) -> str:
    if value is None:
        return ""
    try:
        text = json.dumps(value, default=str)
    except TypeError:
        text = str(value)
    return text if len(text) <= limit else text[:limit] + "...[truncated]"


@lru_cache(maxsize=1)
def _mlflow() -> Any | None:
    experiment_id = os.getenv("MLFLOW_EXPERIMENT_ID")
    experiment_name = os.getenv("MLFLOW_EXPERIMENT_NAME")
    if not (experiment_id or experiment_name):
        return None
    try:
        import mlflow

        tracking_uri = os.getenv("MLFLOW_TRACKING_URI")
        if tracking_uri:
            mlflow.set_tracking_uri(tracking_uri)
        elif is_databricks_app():
            mlflow.set_tracking_uri("databricks")
        if experiment_id:
            mlflow.set_experiment(experiment_id=experiment_id)
        else:
            mlflow.set_experiment(experiment_name=experiment_name)

        # OpenAI autologging emits chat-completion spans whose list-valued fields
        # currently fail Databricks span finalization, which drops the whole trace.
        mlflow.openai.autolog(disable=True)
        logging.getLogger("mlflow.utils.autologging_utils").setLevel(logging.ERROR)
        return mlflow
    except Exception as exc:  # noqa: BLE001
        LOGGER.warning("MLflow tracing disabled: %s", exc)
        return None


@contextmanager
def traced_span(name: str, span_type: str = "TOOL", inputs: Any = None) -> Iterator[Any]:
    mlflow = _mlflow()
    if mlflow is None:
        yield None
        return
    with mlflow.start_span(name=name, span_type=span_type, attributes={"tool.name": name}) as span:
        if inputs is not None:
            span.set_attribute("inputs.preview", preview(inputs, 2000))
        yield span


def record_output(span: Any, value: Any) -> None:
    if span is not None:
        span.set_attribute("outputs.preview", preview(value))


def current_trace_id() -> str | None:
    mlflow = _mlflow()
    if mlflow is None:
        return None
    try:
        span = mlflow.get_current_active_span()
        return getattr(span, "trace_id", None) if span else None
    except Exception:  # noqa: BLE001
        return None
