from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage

import rendobar_api as api
from common import as_list, emit, run_with_errors, truthy


class RenderVideoTool(Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage]:
        yield from run_with_errors(self, self._run(tool_parameters))

    def _run(self, p: dict[str, Any]) -> Generator[ToolInvokeMessage]:
        budget = api.Budget(api.clamp_wait(p.get("timeout_seconds")))
        client = api.make_client(self.runtime.credentials)
        try:
            refs = api.stage_inputs(client, as_list(p.get("files")), [], budget)
            job = api.render_job(p.get("timeline"), refs)
            outcome = api.run_job(client, job, budget, idempotency_key=p.get("idempotency_key"))
            api.raise_if_failed(outcome)
            yield from emit(self, outcome, budget, truthy(p.get("return_file"), True))
        finally:
            client.close()
