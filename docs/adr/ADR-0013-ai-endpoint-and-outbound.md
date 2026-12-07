# ADR-0013 — AI endpoint: configuration, outbound policy and who may send

- **Status:** Accepted (provisional pending live check V-15), 2026-11-08
- **Milestone:** M7 (M7-01, M7-03); contract in `docs/api-contract.md` §14
- **Related:** ADR-0005 (provenance), ADR-0010 (environment contract), `docs/security.md` T9, T11, §9

## Context

M7 adds optional AI-assisted intake. A person photographs a cover or types a description, an
OpenAI-compatible vision model proposes fields, and those fields become review candidates. Three
things needed deciding:

1. **Configuration.** Spec §6 requires the feature to be off by default, with no model traffic
   until it is configured and the person acts. The plan names the settings: endpoint, model, key,
   timeout, image-transfer policy and size cap.
2. **Outbound policy.** Since M4, `OutboundClient` refuses every address that is not globally
   routable unicast, and accepts only HTTPS on 443 to an allowlisted host (T11). Homelab users
   will often run the model on their own LAN (Ollama, llama.cpp, vLLM, LM Studio), usually
   over plain `http` on a high port, sometimes reached over Tailscale (`100.64.0.0/10`).
3. **Who may send household data.** An analysis sends a household photo or text to a third
   party. Agents already hold `catalog:write` tokens.

## Decision

**Configuration is environment-only** (`AI_ENABLED`, `AI_ENDPOINT`, `AI_MODEL`, `AI_API_KEY` or
`AI_API_KEY_FILE`, `AI_TIMEOUT_SECONDS`, `AI_IMAGE_TRANSFER=confirm|none`, `AI_MAX_IMAGE_BYTES`,
`AI_RESPONSE_FORMAT`, `AI_ALLOW_PRIVATE_ENDPOINT`). The key is a `SecretStr`, read from the
environment or lazily from an operator file (at most 8 KiB, read in place, never copied into
`$DATA_DIR`). `GET /settings` gains a read-only `ai` block (effective state, endpoint scheme,
host and port, model, whether a key is set and from which variable, warnings) and never returns
the key. Making it UI-editable would mean storing a key through the app, which is not justified
for a feature an operator sets up once.

**The AI endpoint is the one extra outbound destination, and it uses the same `OutboundClient`**:
`post_json` under an `EndpointPolicy(host, allow_private)`. The rules are:

- exact host only, `POST` only, no redirects (any 3xx is refused);
- DNS is resolved, checked and pinned per connection, as for providers;
- 256 KB decoded-response cap; the deadline is `AI_TIMEOUT_SECONDS`;
- by default the endpoint must be public, HTTPS and port 443;
- with `AI_ALLOW_PRIVATE_ENDPOINT=true` it may also resolve to private (RFC 1918, ULA
  `fc00::/7`), CGNAT `100.64.0.0/10` (Tailscale) or loopback addresses, on any port;
- link-local (`169.254.0.0/16`, which includes cloud metadata, and `fe80::/10`), multicast,
  unspecified and reserved addresses are always refused, opt-in or not;
- a name that resolves to both public and private addresses is refused for `http` or a non-443
  port, so a public answer cannot ride in on the LAN exemption;
- **plain `http` is allowed only with the opt-in and only when every resolved address is private
  or loopback.** It is flagged: `AI_PLAIN_HTTP_ENDPOINT` in the settings and status views,
  `plain_http: true` in status, and a startup log line. An `http://` endpoint without the opt-in
  is a configuration error at startup.

**Disabled means inert.** No outbound client is built and no name is resolved. The AI routes
answer `503 AI_UNAVAILABLE`, and a job queued before AI was switched off fails without sending.

**Only a person may start an analysis**: a `USER` actor with `catalog:write`, with an explicit
`send_to_ai: true`, for one image or one description. Agent tokens get `403 HUMAN_REQUIRED`. The
spec gives no basis for an agent sending household photos to a third party, and nothing an agent
does needs it. Agents can still read and accept the resulting candidates through the M4 flows,
under their scopes and the review policy.

## Alternatives considered

- **A second, unrestricted HTTP client for the AI endpoint.** Simplest, but it would bypass
  pinning, size caps and the link-local refusal. Rejected.
- **Allow any address once the operator configures the endpoint.** That admits cloud metadata
  (`169.254.169.254`) and DNS rebinding to it. Rejected: private ranges need an explicit opt-in,
  and link-local is never allowed.
- **HTTPS everywhere, even on the LAN.** Safest, but most homelab model servers speak plain
  HTTP, so users would turn to a proxy or give up on the feature. Rejected in favour of the
  private-only, warned exemption.
- **Let agents start analyses under `catalog:write`.** Rejected (see above). A future
  `ai:analyse` scope would be the way to allow it.

## Tests that would cause reconsideration

`backend/tests/integration/test_ai.py` (`test_endpoint_policy`,
`test_http_endpoint_needs_the_private_opt_in`, `test_disabled_by_default_makes_no_request_of_any_kind`,
`test_agents_cannot_send_household_data`) and V-15. A popular OpenAI-compatible server that
needs redirects, or a model answer that regularly exceeds 256 KB, would reopen the outbound
rules.

## Consequences

- One code path (`OutboundClient`) enforces every outbound rule. The provider tests and the AI
  tests share the pinning and size-cap machinery, and the LAN exemption is a policy flag, not a
  second client.
- An operator who opts in to plain HTTP sends photos across the LAN unencrypted. This is
  accepted for the homelab case, warned about in three places, and impossible to reach for a
  public address.
- A LAN model server cannot be protected by the SSRF rules against a hostile operator, but the
  operator already chooses the host, and link-local and metadata ranges stay refused.
- Changing the AI settings needs a restart. That is acceptable for a set-once feature.
- Revisit if household feedback asks for UI-managed keys (that would need the
  `$DATA_DIR/secrets/` flow used by provider keys) or for agent-initiated analyses (that would
  need a separate scope and a review-policy rule).
