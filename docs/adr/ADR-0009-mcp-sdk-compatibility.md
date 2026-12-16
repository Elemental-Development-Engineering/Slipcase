# ADR-0009: MCP SDK compatibility

Status: Accepted, 2026-11-07

## Context

The spec requires an embedded MCP server using the official Python SDK (spec §7.2, SC-09). The SDK
is v2.x, where `MCPServer` is the former `FastMCP`. The server is mounted at `/mcp` inside the same
app, authenticated by a scoped bearer token and disabled until an admin enables it. The interop
tests in `backend/tests/integration/test_mcp.py` and
`backend/tests/integration/test_mcp_stdio_bridge.py` exercise these requirements.

## Decision

1. **Pin.** `mcp==2.3.0`, exactly, in both `backend/pyproject.toml` and
   `clients/slipcasectl/pyproject.toml` (the stdio bridge), and locked in both `uv.lock` files
   (`mcp-types==2.3.0` comes with it). Upgrades happen deliberately, in one commit that bumps
   both pins, and only after the interop tests pass (D30). M6-01 tightened the M0 range
   `>=2.3,<2.4` to the exact version.
2. **Mount.**
   - `MCPServer.streamable_http_app(streamable_http_path="/")` is mounted at `/mcp`.
   - FastAPI's lifespan runs `mcp.session_manager.run()`.
   - Spike finding: Starlette's `Mount("/mcp")` answers `POST /mcp` with **307 → `/mcp/`**.
     Hermes-style configs use `/mcp`, so the production mount wrapper normalizes the path and
     serves `/mcp` with no redirect.
   - The mount wrapper accepts only `POST`. `GET`, `DELETE` and every other method get
     `405 METHOD_NOT_ALLOWED` with `Allow: POST` before the request reaches the SDK. Stateless
     mode needs neither a standalone SSE stream (`GET`) nor session termination (`DELETE`).
3. **Transport mode.** `stateless_http=True, json_response=True`. There is no server-side MCP
   session state and no SSE stream, and every HTTP request is authenticated on its own. This is
   revisited only if a needed client requires server-initiated streams.
   - **Session limits and idle expiry (M6-01).** The SDK's `max_sessions` and
     `session_idle_timeout` apply to stateful sessions only. In stateless mode each POST gets a
     fresh transport that ends with its response, no `Mcp-Session-Id` is issued and the session
     manager tracks nothing, so there is no session to cap or expire. A test asserts this. If
     stateful mode is ever adopted, both limits must be set explicitly and revocation must still
     be checked per request.
4. **Auth gate.**
   - Our own ASGI bearer gate sits in front of the SDK app. A missing or invalid token gets `401`
     with `WWW-Authenticate: Bearer` (spike PASS).
   - Inside each tool, the actor is re-resolved from `ctx.headers["authorization"]`.
   - We deliberately do not rely on contextvars propagating from the HTTP request into tool
     execution (not verified for the SDK's task structure). Per-call resolution also makes
     revocation effective on the next call.
5. **Host allowlist.** Our app-wide `HostOriginMiddleware` is authoritative for `/mcp` as for
   every other route. It checks `Host` against the runtime allowlist of D28 (`ALLOWED_HOSTS` ∪
   the effective base-URL host ∪ loopback) and rejects a foreign `Host` with
   `400 HOST_NOT_ALLOWED` (docs/api-contract.md). A present `Origin` on `/mcp` is checked by the
   same matching rules as docs/security.md §4.3 and a mismatch gets `403 CSRF_FAILED`
   (`reason: origin`). The SDK's `TransportSecuritySettings`
   DNS-rebinding protection is **disabled** (`enable_dns_rebinding_protection=False`): its
   allowlist is fixed at construction, so it would go stale when `base_url` changes in Settings,
   and two allowlists could disagree. The spike showed the SDK layer returning `421` for a foreign
   `Host`; that path is no longer used. Re-checked at 2.3.0 for M6-01: `allowed_hosts` and
   `allowed_origins` are still fixed lists with exact or `:*` port matching, so the decision
   stands. The SDK's `Content-Type: application/json` check on `POST` still runs (plain-text
   `400`).

   **§5a. Request limits (M6-01).** All of these sit in front of the SDK, so they cover every tool
   and resource, including the M6 write tools, with no per-tool code:
   - **Body size:** the app-wide `BodySizeLimitMiddleware` (1 MiB, `413 REQUEST_TOO_LARGE`)
     covers `/mcp`. The mount reads the body before handing it to the SDK app, so a streamed
     body over the limit also gets the error envelope (raised inside the SDK's Starlette app it
     would become a plain-text 413). The SDK's own `max_request_body_size` is set to the same
     1 MiB as a backstop (its default is 4 MiB).
   - **Rate limit:** 300 requests per token per 60 s (`MCP_RATE_LIMIT` / `MCP_RATE_WINDOW` in
     `slipcase.mcp.mount`), counted after authentication with the in-memory sliding-window
     limiter used by the other throttles. Over the limit: `429 RATE_LIMITED` with `Retry-After`.
     Unauthenticated requests never count; invalid tokens hit the existing per-IP bearer
     throttle instead.
   - **Revocation:** the bearer gate and every tool resolve the token on each request (§4), so a
     revoked, expired or sponsor-disabled token fails with `401` on the next request.
6. **Disabled state.** With `MCP_ENABLED=false` (the default; also settable in Settings), `/mcp`
   returns `404 MCP_DISABLED`. Enabling MCP never weakens REST authentication.
7. **Surface.**
   - Tools are named `catalog_*`, at most 15, with authored descriptions. They are never copied
     from provider data.
   - Resources are `slipcase://agent-guide` and `slipcase://reference-data`.
   - Read tools ship in M2. Write and proposal tools ship in M6 and accept `dry_run`,
     `idempotency_key` and `review_fallback`.
   - The M6 set is fifteen tools, the whole budget (api-contract §13.7 has each one's route,
     scope and arguments):
     - reads: `catalog_search`, `catalog_get_work`, `catalog_get_release`,
       `catalog_get_holding`, `catalog_get_reference_data`, `catalog_query_activity`,
       `catalog_resolve_barcode`, `catalog_list_pending_proposals`, `catalog_get_proposal`;
     - writes: `catalog_add_holding`, `catalog_update_holding`, `catalog_create_entry`,
       `catalog_record_reading`, `catalog_record_viewing`, `catalog_propose_change`.

     Each write runs the mirrored REST route's command through the same pipeline, with the
     same idempotency operation and fingerprint, so MCP has no power REST lacks. There is no
     approve tool. A new tool needs one of these merged or retired first.
8. **Results.** Tools return structured content that reuses REST DTOs (ADR-0003), plus `ui_url` (resolving root-relative paths against a trusted HTTP request origin when `base_url` is unset).
   They never include raw provider payloads.
9. **Interop tests.** These run in CI:
   - the official SDK `Client` over Streamable HTTP with an `Authorization` header (spike PASS:
     `list_tools` + `call_tool` return typed `structured_content`;
     `backend/tests/integration/test_mcp.py`);
   - the `slipcasectl mcp` stdio bridge driven by the SDK stdio client against the real app
     (`backend/tests/integration/test_mcp_stdio_bridge.py`) and against a stand-in upstream
     (`clients/slipcasectl/tests/test_mcp_bridge.py`). The bridge is a thin SDK-to-SDK proxy:
     an SDK `Client` to `/mcp` and a low-level SDK `Server` on stdio, so the tools it lists are
     the server's, field for field (ADR-0011 §1).

   Before M2-12 and M6, two more checks run outside CI: one independent MCP client, and the
   reference Hermes agent. The Hermes connection still needs the maintainer and is listed in
   docs/verification-pending.md.

## Alternatives considered

| Alternative | Why rejected |
|---|---|
| Separate MCP server process/container | Violates one container. Would duplicate auth and domain wiring. |
| Stateful Streamable HTTP sessions | Server-side session state plus per-session auth caching would weaken revocation. No current client needs server push. |
| SDK built-in OAuth resource-server auth | Spec defers standards-compliant MCP OAuth to P1. A static bearer is a deliberate private-network design (ADR-0011). |
| Third-party MCP framework | Spec mandates the official SDK. Fewer compatibility guarantees. |
| Accept the 307 redirect | Some clients do not follow redirects on POST, or drop the auth header when they do. |

## Consequences

- The project depends on SDK internals only through the documented mount and lifespan API. The
  mount wrapper and the header access are the two adaptation points to re-check on upgrade.
- Stateless mode means each MCP request pays for token resolution, which is one indexed lookup.
  That cost is accepted.
- `last_used_at` writes are throttled to once per minute (D24) so stateless calls do not cause
  write amplification.

## Tests/evidence that would cause reconsideration

- An SDK 2.4+ release changes the mount, lifespan or `ctx.headers` access. Pin and adapt; do not
  float the version.
- A needed client, Hermes included, fails against `stateless_http` + `json_response`, or requires
  SSE or server-initiated requests.
- The reference Hermes connection test (pending) fails with the `/mcp` URL and static headers.
- A protocol revision that makes the static bearer non-interoperable for local clients.
