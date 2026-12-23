from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage

import rendobar_api as api
from common import as_list, run_with_errors


class ValidateTimelineTool(Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage]:
        yield from run_with_errors(self, self._run(tool_parameters))

    def _run(self, p: dict[str, Any]) -> Generator[ToolInvokeMessage]:
        budget = api.Budget(60)
        client = api.make_client(self.runtime.credentials)
        try:
            refs = api.stage_inputs(client, as_list(p.get("files")), [], budget)
            result = api.validate_timeline(client, p.get("timeline"), refs)
        finally:
            client.close()
        yield self.create_json_message(result)
        if result["valid"]:
            price = result["price"]
            text = f"Valid. Renders at ${price['per_minute_usd']} per minute of video, at least {price['min_seconds']} seconds billed. Checking costs nothing."
        else:
            text = "Not valid: " + "; ".join(f"{item['path'] or 'timeline'}: {item['message']}" for item in result["problems"])
        yield self.create_text_message(text)
        yield self.create_variable_message("valid", result["valid"])
