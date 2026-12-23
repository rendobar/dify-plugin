from typing import Any

from dify_plugin import ToolProvider
from dify_plugin.errors.tool import ToolProviderCredentialValidationError

import rendobar_api as api


class RendobarProvider(ToolProvider):
    def _validate_credentials(self, credentials: dict[str, Any]) -> None:
        try:
            api.validate_credentials(credentials)  # GET /account: free, and a wrong key answers 401
        except api.PluginError as err:
            raise ToolProviderCredentialValidationError(str(err)) from err
