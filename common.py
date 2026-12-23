"""Dify side of the tools: read parameters, stage files, yield messages. Rendobar logic is in rendobar_api."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from dify_plugin.errors.tool import ToolInvokeError

import rendobar_api as api


def truthy(value: object, default: bool) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes", "on")
    return bool(value)


def as_list(value: object) -> list[Any]:
    if value is None or value == "":
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def text_for(outcome: api.Outcome) -> str:
    if outcome.status == "running":
        return (
            f"Job {outcome.job_id} is still running. It was not cancelled and nothing was lost. "
            f"Check it with Get Job (job_id {outcome.job_id}) after a short delay."
        )
    if outcome.url:
        expires = " The link expires about an hour after the job ends." if outcome.files else ""
        return f"Job {outcome.job_id} {outcome.status}. File: {outcome.url}.{expires}"
    return f"Job {outcome.job_id} {outcome.status}."


def emit(tool: Tool, outcome: api.Outcome, budget: api.Budget, return_file: bool) -> Generator[ToolInvokeMessage]:
    """JSON, a text line, one variable per field and, when asked and small enough, the file itself."""
    data = outcome.as_dict()
    yield tool.create_json_message(data)
    yield tool.create_text_message(text_for(outcome))
    for name in ("job_id", "status", "type", "url", "cost"):
        if data.get(name):
            yield tool.create_variable_message(name, data[name])
    if "data" in data:
        yield tool.create_variable_message("data", data["data"])
    if return_file and outcome.status == "complete":
        fetched = api.fetch_result(outcome, budget)
        if fetched:
            blob, mime, _name = fetched
            yield tool.create_blob_message(blob, meta={"mime_type": mime})


def run_with_errors(tool: Tool, work: Any) -> Generator[ToolInvokeMessage]:
    """Run a generator of messages and turn every failure into one safe error line."""
    try:
        yield from work
    except Exception as err:  # noqa: BLE001  every failure must reach the user without a key or signed URL
        raise ToolInvokeError(api.describe_error(err)) from None
