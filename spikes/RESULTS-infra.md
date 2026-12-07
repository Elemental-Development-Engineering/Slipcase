# M0 infrastructure spike results (2026-11-07)

Host: macOS arm64, Docker Desktop 29.9.2 (buildx; amd64 via QEMU emulation).

## M0-06 — MCP SDK compatibility (`spikes/mcp/`)

- PyPI current: `mcp` **2.3.0** (v2 line; `MCPServer` in `mcp.server.mcpserver`). Pinned `>=2.3,<2.4`.
- `MCPServer.streamable_http_app(streamable_http_path="/")` mounted into FastAPI at `/mcp`;
  lifespan runs `mcp.session_manager.run()`.
- Bearer auth: our own ASGI gate in front of the SDK app returns `401` + `WWW-Authenticate: Bearer`
  for missing/invalid tokens. Tools re-resolve the actor from `ctx.headers["authorization"]`
  on each call. We deliberately do not rely on contextvars propagating from the HTTP request
  into tool execution (not verified either way for the SDK's task structure); per-call
  resolution also makes revocation effective on the next request.
- SDK `TransportSecuritySettings` host allowlist rejects a foreign `Host` header with `421`.
- Official SDK `Client` over Streamable HTTP (custom `httpx2.AsyncClient` with the
  `Authorization` header): `list_tools` + `call_tool` return typed `structured_content`. **PASS**
- Stdio bridge (`stdio_bridge.py`, pure REST client using `ACCESSION_URL`/`ACCESSION_TOKEN`)
  driven by the official SDK stdio client. **PASS**
- Finding: Starlette `Mount("/mcp")` answers `POST /mcp` with **307 → `/mcp/`**. Hermes-style
  configs use `/mcp`; the production app must serve `/mcp` without redirect (path normalization
  in the mount wrapper). Tracked in ADR-0009.
- Not done here (needs the maintainer): connecting the reference Hermes agent → `docs/verification-pending.md`.

Command: `cd backend && uv run pytest ../spikes/mcp/test_spike.py -p no:asyncio --rootdir ../spikes/mcp` → 3 passed.

## M0-10 — Distribution / arbitrary UID / multi-arch (`spikes/docker/`)

- `python:3.12-slim` + `uv sync --frozen --no-dev` from the committed lock.
- Built `linux/arm64` (native) and `linux/amd64` (emulated). Both run with
  `--user 4321:4321 --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges:true`:
  `pillow-heif 1.8.1` imports, Pillow WebP available, SQLite 3.46.1 with FTS5, mounted `/data` writable. **PASS**
- Image size ≈ 606 MB uncompressed (includes uvicorn[standard] extras, uv-built venv). Size
  reduction is an M8 task, not a blocker.

## M0-05 — Built-in TLS

- Generated a throwaway internal CA + `localhost`/`127.0.0.1` leaf cert; container started with
  `TLS_CERT_FILE` / `TLS_KEY_FILE` (uvicorn `ssl_certfile`/`ssl_keyfile`) as UID 4321, read-only root.
- `curl --cacert ca.pem https://localhost:18443/api/v1/ping` → verified TLS, JSON response. **PASS**
- Not done here (needs the maintainer): reference-deployment choice (existing proxy vs Tailscale
  Serve) and phone trust of the certificate → `docs/verification-pending.md`.

### Addendum — stateless JSON mode (decision D30)

Re-ran the same three tests with `stateless_http=True, json_response=True`: **3 passed**. No
server-side MCP session state is needed for request/response tools with per-request bearer auth.

### Addendum — review round 1 (R1-03/R1-04)

`spike_app.py` now uses an outermost ASGI dispatcher: host allowlist (runtime, ours; SDK DNS-rebinding
check disabled) → POST-only (`405`, `Allow: POST`) → bearer auth → SDK app with the path rewritten,
so bare `/mcp` is served with no 307. Tests: `POST /mcp` initialize → 200; GET/DELETE/PUT → 405;
foreign Host → 400 `HOST_NOT_ALLOWED`. Suite: **6 passed**.

## Recorded commands (M0-05 / M0-10)

```bash
docker buildx build --platform linux/arm64 -f spikes/docker/Dockerfile -t accession-spike:arm64 --load .
docker buildx build --platform linux/amd64 -f spikes/docker/Dockerfile -t accession-spike:amd64 --load .
docker run --rm --platform linux/<arch> --user 4321:4321 --read-only --tmpfs /tmp --cap-drop ALL \
  --security-opt no-new-privileges:true -e PROBE_ONLY=1 -v <tmpdir>:/data accession-spike:<arch>
#  → arch=aarch64|x86_64 uid=4321 gid=4321 python=3.12.16 sqlite=3.46.1 heif=1.8.1 webp=True / fts5=ok / data_writable
openssl req -x509 ... (throwaway CA) ; openssl x509 -req ... -extfile (SAN DNS:localhost,IP:127.0.0.1)
docker run -d --user 4321:4321 --read-only --tmpfs /tmp -p 127.0.0.1:18443:8080 -v <certs>:/certs:ro \
  -e TLS_CERT_FILE=/certs/tls.pem -e TLS_KEY_FILE=/certs/tls.key accession-spike:arm64
curl --cacert ca.pem "https://localhost:18443/api/v1/ping?message=tls" -H "Authorization: Bearer acc_spike_read"
#  → {"echo":"tls","actor":"agent:spike-agent","scopes":["catalog:read"]}
```
