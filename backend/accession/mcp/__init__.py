"""Embedded MCP server at ``/mcp`` (ADR-0009; read tools M2-12, write tools M6-04).

* :mod:`accession.mcp.mount` — the ASGI mount (enable flag, POST-only, bearer gate, lifespan);
* :mod:`accession.mcp.server` — the ``MCPServer``: ``catalog_*`` tools and ``accession://``
  resources;
* :mod:`accession.mcp.route_tools` — the tools whose arguments are a REST body (the writes and
  ``catalog_resolve_barcode``), run through the REST commands and pipeline;
* :mod:`accession.mcp.auth` and :mod:`accession.mcp.context` — per-call bearer resolution from
  the ``Authorization`` header;
* :mod:`accession.mcp.results` — REST bodies and REST error objects as tool results.
"""

from accession.mcp.mount import McpMount, McpService, effective_mcp_enabled, install_mcp
from accession.mcp.server import TOOL_NAMES, TOOL_SCOPES, tools_for_scopes

__all__ = [
    "TOOL_NAMES",
    "TOOL_SCOPES",
    "McpMount",
    "McpService",
    "effective_mcp_enabled",
    "install_mcp",
    "tools_for_scopes",
]
