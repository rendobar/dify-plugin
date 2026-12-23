from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage

import rendobar_api as api
from common import as_list, emit, run_with_errors, truthy


class CompressVideoTool(Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage]:
        yield from run_with_errors(self, self._run(tool_parameters))

    def _run(self, p: dict[str, Any]) -> Generator[ToolInvokeMessage]:
        budget = api.Budget(api.clamp_wait(p.get("timeout_seconds")))
        client = api.make_client(self.runtime.credentials)
        try:
            source = api.stage_inputs(client, as_list(p.get("video")), api.split_urls(p.get("video_url")), budget)
            if len(source) != 1:
                raise api.PluginError("Give one file: either the Video file or a Video URL.")
            job = api.compress_job(
                source[0],
                target=p.get("target"),
                target_size_mb=p.get("target_size_mb"),
                max_resolution=p.get("max_resolution"),
            )
            outcome = api.run_job(client, job, budget, idempotency_key=p.get("idempotency_key"))
            api.raise_if_failed(outcome)
            yield from emit(self, outcome, budget, truthy(p.get("return_file"), True))
        finally:
            client.close()
