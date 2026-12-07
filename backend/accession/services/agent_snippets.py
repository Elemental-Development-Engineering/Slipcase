"""Connection snippets for Settings → Agents (M6-07, ADR-0011 §6, api-contract §8.10).

Every snippet is built from the instance's base URL and refers to the token only as
``${ACCESSION_TOKEN}`` (YAML/JSON) or a placeholder (the env file): the raw secret is never in a
snippet, never stored and never written to a file by the app.

The Hermes entries have the shapes of the reference setup (docs/deployment.md §2b, and the same
``url`` / ``Authorization: "Bearer ${ACCESSION_TOKEN}"`` / ``tools.include`` values as the V-04
recipe in docs/verification-pending.md): HTTP ``url`` + flow-style ``headers``; stdio
``command`` (a placeholder path to ``accessionctl``), ``args: ["mcp"]`` and flow-style ``env``
with ``ACCESSION_URL`` and ``ACCESSION_TOKEN`` (the M6-02 bridge reads both). ``tools.include``
is the tools the token's effective scopes can use (``accession.mcp.tools_for_scopes``), never a
hard-coded copy.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any, Final

__all__ = [
    "ENV_PLACEHOLDER",
    "SERVER_KEY",
    "TOKEN_ENV",
    "TOKEN_REF",
    "URL_ENV",
    "build_snippets",
    "snippet_document",
]

TOKEN_ENV: Final = "ACCESSION_TOKEN"  # noqa: S105 - a variable name, not a secret
URL_ENV: Final = "ACCESSION_URL"
#: How Hermes and most MCP clients reference an environment variable inside their config.
TOKEN_REF: Final = "${ACCESSION_TOKEN}"  # noqa: S105 - a reference, not a secret
#: The value an env-file snippet carries in place of the secret (not token-shaped on purpose).
ENV_PLACEHOLDER: Final = "paste-the-token-shown-once"
#: The ``mcp_servers`` / ``mcpServers`` key.
SERVER_KEY: Final = "accession"
#: Placeholder for the CLI's absolute path on the agent's host (Hermes launches it directly).
STDIO_COMMAND: Final = "/path/to/accessionctl"
STDIO_ARGS: Final = ("mcp",)
#: Placeholder for the alternative ``--token-file`` (a 0600 file holding only the token).
TOKEN_FILE: Final = "/path/to/accession-token"  # noqa: S105 - a placeholder path


def _yaml_str(value: str) -> str:
    return json.dumps(value)  # a JSON string is a valid double-quoted YAML scalar


def _include(tools: Sequence[str]) -> list[str]:
    if not tools:  # an empty ``include`` would read as "no filter" to some clients: omit it
        return [
            "    # This token can use no MCP tool (its effective scopes cover none), so there is",
            "    # no tools: block; grant this token a catalog or activity scope to use it.",
        ]
    return ["    tools:", f"      include: [{', '.join(tools)}]"]


def _hermes_http(mcp_url: str, tools: Sequence[str]) -> str:
    lines = [
        "mcp_servers:",
        f"  {SERVER_KEY}:",
        f"    url: {_yaml_str(mcp_url)}",
        f"    headers: {{ Authorization: {_yaml_str('Bearer ' + TOKEN_REF)} }}",
        *_include(tools),
    ]
    return "\n".join(lines) + "\n"


def _hermes_stdio(base_url: str, tools: Sequence[str]) -> str:
    args = ", ".join(_yaml_str(a) for a in STDIO_ARGS)
    file_args = ", ".join(_yaml_str(a) for a in (*STDIO_ARGS, "--token-file", TOKEN_FILE))
    env = f"{URL_ENV}: {_yaml_str(base_url)}, {TOKEN_ENV}: {_yaml_str(TOKEN_REF)}"
    lines = [
        "mcp_servers:",
        f"  {SERVER_KEY}:",
        f"    command: {_yaml_str(STDIO_COMMAND)}",
        f"    args: [{args}]   # or [{file_args}]",
        f"    env: {{ {env} }}",
        *_include(tools),
    ]
    return "\n".join(lines) + "\n"


def _json(server: dict[str, Any]) -> str:
    return json.dumps({"mcpServers": {SERVER_KEY: server}}, indent=2) + "\n"


def _env_file(base_url: str) -> str:
    return (
        "# The agent's env file: chmod 600, never in a repository or shell history.\n"
        "# Replace the placeholder with the token shown once when it was issued or rotated.\n"
        f"{URL_ENV}={base_url}\n"
        f"{TOKEN_ENV}={ENV_PLACEHOLDER}\n"
    )


def build_snippets(base_url: str, tools: Sequence[str]) -> list[dict[str, str]]:
    """The snippets for an instance at ``base_url`` (an origin, no trailing slash)."""
    mcp_url = f"{base_url}/mcp"
    stdio_env = {URL_ENV: base_url, TOKEN_ENV: TOKEN_REF}
    return [
        {
            "kind": "hermes_http",
            "title": "Hermes (HTTP, recommended)",
            "language": "yaml",
            "target": "~/.hermes/config.yaml",
            "text": _hermes_http(mcp_url, tools),
        },
        {
            "kind": "hermes_stdio",
            "title": "Hermes (stdio bridge)",
            "language": "yaml",
            "target": "~/.hermes/config.yaml",
            "text": _hermes_stdio(base_url, tools),
        },
        {
            "kind": "mcp_json_http",
            "title": "Other MCP clients (HTTP JSON)",
            "language": "json",
            "target": "the client's MCP config (mcpServers)",
            "text": _json(
                {
                    "type": "http",
                    "url": mcp_url,
                    "headers": {"Authorization": f"Bearer {TOKEN_REF}"},
                }
            ),
        },
        {
            "kind": "mcp_json_stdio",
            "title": "Other MCP clients (stdio JSON)",
            "language": "json",
            "target": "the client's MCP config (mcpServers)",
            "text": _json({"command": STDIO_COMMAND, "args": list(STDIO_ARGS), "env": stdio_env}),
        },
        {
            "kind": "accessionctl_env",
            "title": "Env file (accessionctl and Hermes)",
            "language": "dotenv",
            "target": "~/.hermes/.env or the agent's env file (mode 0600)",
            "text": _env_file(base_url),
        },
    ]


def snippet_document(
    view: dict[str, Any], base_url: str, *, configured: bool, mcp_enabled: bool
) -> dict[str, Any]:
    """The ``GET /agent-tokens/{id}/snippets`` body for a token ``view`` (shared with
    ``accession-admin tokens snippet``, so the two never differ). No secret in it."""
    from accession.mcp import tools_for_scopes  # local: accession.mcp imports the services

    # Effective scopes (token ∩ sponsor role) say what the token can call now. A revoked, expired
    # or sponsor-disabled token has an empty effective set, so fall back to its stated scopes:
    # the snippet then shows what the token was configured for rather than nothing.
    scopes = view["effective_scopes"] if view["status"] == "ACTIVE" else view["scopes"]
    tools = tools_for_scopes(scopes)
    return {
        "token_id": view["id"],
        "name": view["name"],
        "base_url": base_url,
        "base_url_configured": configured,
        "mcp_url": f"{base_url}/mcp",
        "mcp_enabled": mcp_enabled,
        "token_env_var": TOKEN_ENV,
        "url_env_var": URL_ENV,
        "tools": tools,
        "snippets": build_snippets(base_url, tools),
    }
