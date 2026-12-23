from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage

import rendobar_api as api
from common import as_list, emit, run_with_errors, truthy


class AddCaptionsTool(Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage]:
        yield from run_with_errors(self, self._run(tool_parameters))

    def _run(self, p: dict[str, Any]) -> Generator[ToolInvokeMessage]:
        budget = api.Budget(api.clamp_wait(p.get("timeout_seconds")))
        client = api.make_client(self.runtime.credentials)
        try:
            source = api.stage_inputs(client, as_list(p.get("video")), api.split_urls(p.get("video_url")), budget)
            if len(source) != 1:
                raise api.PluginError("Give one video: either the Video file or a Video URL.")
            subtitles = api.stage_inputs(client, as_list(p.get("subtitles")), api.split_urls(p.get("subtitles_url")), budget)
            job = api.captions_job(
                source[0],
                animated=p.get("style_type") == "animated",
                subtitles=subtitles[0] if subtitles else None,
                language=p.get("language"),
                preset=p.get("preset"),
                position=p.get("position"),
                font_size=p.get("font_size"),
            )
            outcome = api.run_job(client, job, budget, idempotency_key=p.get("idempotency_key"))
            api.raise_if_failed(outcome)
            yield from emit(self, outcome, budget, truthy(p.get("return_file"), True))
        finally:
            client.close()
