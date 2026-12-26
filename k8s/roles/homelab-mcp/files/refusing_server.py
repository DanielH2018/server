"""An `MCPServer` that tells the client why a tool refused a call.

The MCP SDK sends a tool's own message to the client only for `ToolError`. It reports any other
exception as a crash: the client gets the tool's name alone, and the log gets a traceback.

homelab-mcp's and vault-mcp's images both carry this file.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError

if TYPE_CHECKING:
    from mcp.server.mcpserver import Context
    from mcp.types import CallToolResult, InputRequiredResult


class RefusingServer(MCPServer):
    """Reports each exception type in `refusals` to the client with its message.

    Every other exception stays a crash, so its text never leaves the server. Name only types
    raised for the caller to read: a bare `ValueError` would also match a parser's failure.
    """

    def __init__(self, name: str, refusals: tuple[type[Exception], ...]) -> None:
        super().__init__(name)
        self._refusals = refusals

    async def call_tool(
        self, name: str, arguments: dict[str, Any], context: Context | None = None
    ) -> CallToolResult | InputRequiredResult:
        try:
            return await super().call_tool(name, arguments, context)
        except UnexpectedToolError as exc:
            refusal = exc.__cause__
            if not isinstance(refusal, self._refusals):
                raise
            raise ToolError(f"{exc}: {refusal}") from refusal
