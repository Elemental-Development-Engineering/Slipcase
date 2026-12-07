# ADR-0011: Agent transport, sponsorship and onboarding

Status: Accepted, 2026-11-07

## Context

Any MCP-capable or HTTP-capable agent should be able to connect through scoped, auditable
credentials, using copy-paste configuration (spec §1, §7.2–§7.4, SC-09, SC-13). Hermes "Malcador"
is the reference integration only (SC-11). Many clients accept static headers for HTTP MCP. Some
clients can only launch stdio servers. Standards-compliant MCP OAuth is P1. Agents with shell
access are a real threat to the host boundary (spec §8.5).

## Decision

1. **Transports**, in order of preference:
   1. **Primary:** Streamable HTTP MCP at `/mcp` with `Authorization: Bearer <token>` (ADR-0009).
      A same-host agent connects over loopback (`http://127.0.0.1:<port>/mcp`). Agents elsewhere
      on the network must use HTTPS.
   2. **Fallback:** `accessionctl mcp`, a stdio MCP bridge that is purely a network client of
      the server. It reads `ACCESSION_URL` and `ACCESSION_TOKEN` (or `--token-file`; never
      argv). M6-02 built it as a thin proxy to `/mcp` from the official SDK (an SDK `Client`
      upstream, a low-level SDK `Server` on stdio) rather than re-implementing the tools over
      REST as the M0 spike did, so tool names, schemas, results and errors are the server's and
      new tools need no bridge change. It needs only network access to the server, never the
      data directory, the database or Docker (security.md, deployment.md §2b).
   3. **REST and `accessionctl`** directly. The CLI ships in M1, ahead of MCP.

   A static bearer token is a private-network design and is **not** OAuth-compliant MCP
   authorization. Internet-facing MCP requires OAuth, which is P1.
2. **Token format** (D24): `acc_<public_id>_<secret>`.
   - `public_id` is 12 characters of `[a-z0-9]`. It contains no `_`, so the token parses by
     position; the full token is 60 characters.
   - `secret` is 43 URL-safe base64 characters, encoding 32 random bytes.
   - Only the `public_id` and SHA-256(secret) are stored, and the hash is compared in constant
     time. A fast hash is acceptable because the secret is high-entropy.
   - The token is shown once. Tokens are accepted only in the `Authorization` header, never in
     URLs or query strings.
   - The `acc_` prefix lets secret scanners and log redaction recognise tokens
     (docs/security.md).
3. **Sponsorship** (D24, SC-13).
   - Every token has a required `sponsor_user_id`.
   - Effective scopes = token scopes ∩ sponsor role capabilities.
   - Profile grants (`agent_token_person_access`) must be a subset of the sponsor's profile
     access.
   - An optional `default_person_id` must be within those grants.
   - All checks are re-evaluated per request. The request fails with `401 UNAUTHENTICATED` and
     `details.reason` set to one of: `revoked`, `expired`, `sponsor_disabled`, `invalid`.
   - Tokens cannot carry `admin` or `proposals:approve` in MVP (ADR-0006).
   - Agent names match `^[a-z0-9][a-z0-9_-]{0,39}$` and are unique among non-revoked tokens.
4. **Attribution** (D25). Audit rows store `actor_label` `agent:<name>`, along with `actor_id`,
   `sponsor_user_id`, `request_id` and `proposal_id`. `last_used_at` is updated at most once per
   minute.
5. **Lifecycle.**
   - M1: admin create, list and revoke through REST and `accession-admin`.
   - M6: rotation replaces the `public_id` and secret on the same row and invalidates the old
     secret immediately.
   - Revocation takes effect on the next request over every transport, because MCP is stateless
     with per-call auth.
6. **Onboarding** (M6-07). Settings → Agents creates an agent. The form takes name, sponsor,
   scopes, profile grants, an optional default person and an optional expiry. The page shows the
   token once and generates snippets from the instance's real `BASE_URL`:
   - a Hermes `mcp_servers` entry (`url` + `headers`, with the token referenced as
     `${ACCESSION_TOKEN}`);
   - a generic MCP JSON entry;
   - `accessionctl` env vars.

   Snippets never embed the raw token and are never written to files by the app. The page links to
   `GET /api/v1/agent-guide`, which is the same text as `accession://agent-guide`, and to the
   shipped skill `clients/agent-skill/accession/`.
7. **Recommended scope progression.**
   1. Start with `catalog:read`, plus `proposals:write` if needed.
   2. After acceptance scenarios pass, widen to `catalog:write`, `activity:write` (named profiles)
      and `images:write`.
8. **Isolation guidance** (docs/security.md, docs/deployment.md). Requirements for the agent's
   account:
   - It is not in the `docker` group.
   - It has no read access to `/data`, which the container UID owns with mode 0700.
   - The token lives in a 0600 env file.
   - `accession-admin` is for the operator only.

   Skills and guides are advisory. The server enforces every rule.

## Alternatives considered

| Alternative | Why rejected |
|---|---|
| stdio-only MCP | Requires a local process per client, which does not fit agents that can only connect to remote HTTP. |
| MCP OAuth now | Large scope (discovery, DCR, AS). P1 per spec. Unneeded on a private network. |
| Tokens without a sponsor | Unbounded machine principals. Violates SC-13. |
| Bcrypt/Argon2 token hashing | Slow per request with no benefit for 256-bit random secrets. |
| Token in MCP URL query | Leaks into logs, history and proxies. Spec forbids keys in URLs. |

## Consequences

- An agent that can message-gate (chat gateways) inherits whoever can message it. Narrow scopes and
  proposals are the mitigation (plan §12.6).
- Snippet correctness is part of acceptance scenario 18 and M6-07 testing.
- Reference-host steps that need the maintainer, such as connecting Hermes, are tracked in
  docs/verification-pending.md. No feature may depend on them (SC-11).

## Tests/evidence that would cause reconsideration

- A needed MCP client cannot send static headers. That would require stdio-only support or bring
  OAuth forward.
- Users needing internet-reachable MCP. That would pull P1 OAuth into scope.
- A negative test in which a revoked, expired or sponsor-disabled token succeeds on any transport.
- Secret-scanning or log tests that find token material outside the creation response.
