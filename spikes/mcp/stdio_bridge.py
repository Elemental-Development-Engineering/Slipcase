"""M0-06 stdio bridge spike: a stdio MCP server that is purely a REST client."""

from __future__ import annotations

import os
from typing import Any

import httpx
from mcp.server.mcpserver import MCPServer

URL = os.environ["ACCESSION_URL"].rstrip("/")
TOKEN = os.environ["ACCESSION_TOKEN"]
bridge = MCPServer(name="accession", version="0.0.0-spike")


@bridge.tool(description="Bridge to REST /api/v1/ping.")
async def catalog_ping(message: str) -> dict[str, Any]:
    async with httpx.AsyncClient(base_url=URL, headers={"Authorization": f"Bearer {TOKEN}"}) as c:
        r = await c.get("/api/v1/ping", params={"message": message})
        r.raise_for_status()
        return r.json()


if __name__ == "__main__":
    bridge.run()  # defaults to stdio transport
