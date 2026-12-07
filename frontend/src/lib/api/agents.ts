/**
 * Typed wrappers for agent-token administration (api-contract 8.10, M6-07). Issue and rotate return
 * the secret, so they never carry an Idempotency-Key (the shared client leaves it off). The secret
 * is handed straight to the caller and must only ever live in component state: never in
 * localStorage, sessionStorage, the URL or router state.
 */
import { api, ok, type Schemas } from "./client";

type Idem = { "Idempotency-Key": string };

export type AgentToken = Schemas["AgentTokenView"];
export type AgentTokenStatus = AgentToken["status"];
export type AgentTokenCreate = Schemas["AgentTokenCreate"];
export type AgentTokenPatch = Schemas["AgentTokenPatch"];
export type AgentTokenSnippets = Schemas["AgentTokenSnippets"];
export type ConnectionSnippet = Schemas["ConnectionSnippet"];
export type AgentTokenAuditEvent = Schemas["AgentTokenAuditEvent"];

export const agentsApi = {
  list: () => ok(api.GET("/api/v1/agent-tokens", { params: { query: { limit: 200 } } })),
  get: (id: string) => ok(api.GET("/api/v1/agent-tokens/{id}", { params: { path: { id } } })),
  /** Secret-bearing response: no Idempotency-Key (contract section 5). */
  create: (body: AgentTokenCreate) => ok(api.POST("/api/v1/agent-tokens", { body })),
  /** No revision: no If-Match. Only the fields present change. */
  patch: (id: string, body: AgentTokenPatch, idem: Idem) => ok(api.PATCH("/api/v1/agent-tokens/{id}", { params: { path: { id } }, body, headers: idem })),
  /** Secret-bearing response: no Idempotency-Key. */
  rotate: (id: string) => ok(api.POST("/api/v1/agent-tokens/{id}/rotate", { params: { path: { id } } })),
  revoke: (id: string, reason: string | null, idem: Idem) =>
    ok(api.POST("/api/v1/agent-tokens/{id}/revoke", { params: { path: { id } }, ...(reason ? { body: { reason } } : {}), headers: idem })),
  snippets: (id: string) => ok(api.GET("/api/v1/agent-tokens/{id}/snippets", { params: { path: { id } } })),
  audit: (id: string, limit: number, offset: number) =>
    ok(api.GET("/api/v1/agent-tokens/{id}/audit-events", { params: { path: { id }, query: { limit, offset } } })),
};
