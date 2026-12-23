from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage

import rendobar_api as api
from common import emit, run_with_errors, truthy


class GetJobTool(Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage]:
        yield from run_with_errors(self, self._run(tool_parameters))

    def _run(self, p: dict[str, Any]) -> Generator[ToolInvokeMessage]:
        job_id = str(p.get("job_id") or "").strip()
        if not job_id:
            raise api.PluginError("Give the job_id from the earlier step.")
        budget = api.Budget(api.clamp_wait(p.get("wait_seconds") if p.get("wait_seconds") not in (None, "") else 0))
        client = api.make_client(self.runtime.credentials)
        try:
            outcome = api.wait_job(client, job_id, budget)
            api.raise_if_failed(outcome)
            yield from emit(self, outcome, budget, truthy(p.get("return_file"), True))
        finally:
            client.close()
