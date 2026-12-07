/**
 * Typed wrappers for proposals and review (api-contract 13.3-13.5, M6-06). Every decision carries
 * `If-Match` on the proposal's own revision (P19), so two reviewers cannot both act on what they saw.
 * A `409 REVISION_CONFLICT` is surfaced to the caller as is: nothing here ever retries a decision.
 */
import { api, ifMatch, ok, type Schemas } from "./client";

type Idem = { "Idempotency-Key": string };

export type ProposalView = Schemas["ProposalView"];
export type ProposalResponse = Schemas["ProposalResponse"];
export type ProposalSummary = Schemas["ProposalSummary"];
export type ProposalPage = Schemas["ProposalPage"];
export type ProposalOperation = Schemas["ProposalOperationView"];
export type ProposalOperationInput = Schemas["ProposalOperationInput"];
export type ProposalApprove = Schemas["ProposalApprove"];
export type OperationResolution = Schemas["OperationResolution"];
export type SeenRevision = Schemas["SeenRevision"];
export type FieldDiff = Schemas["FieldDiff"];
export type ProposalStatus = ProposalView["status"];
export type ProposalOrigin = ProposalView["origin"];
export type ActorRef = Schemas["ActorRef"];
export type Command = ProposalOperationInput["command"];

export interface ProposalListQuery {
  /** Comma list of statuses; omitted means every status. */
  status?: string;
  sort?: "created_at" | "-created_at";
  limit?: number;
  offset?: number;
}

export const proposalsApi = {
  list: (q: ProposalListQuery) => ok(api.GET("/api/v1/proposals", { params: { query: q } })),
  get: (id: string) => ok(api.GET("/api/v1/proposals/{id}", { params: { path: { id } } })),
  /** The reviewer's `resolutions` and the `seen_revisions` they decided against (13.5); the server applies. */
  approve: (id: string, revision: number, body: ProposalApprove, idem: Idem) =>
    ok(api.POST("/api/v1/proposals/{id}/approve", { params: { path: { id } }, body, headers: { ...idem, ...ifMatch(revision) } })) as Promise<ProposalResponse>,
  reject: (id: string, revision: number, note: string | null, idem: Idem) =>
    ok(api.POST("/api/v1/proposals/{id}/reject", { params: { path: { id } }, body: { note }, headers: { ...idem, ...ifMatch(revision) } })) as Promise<ProposalResponse>,
  withdraw: (id: string, revision: number, note: string | null, idem: Idem) =>
    ok(api.POST("/api/v1/proposals/{id}/withdraw", { params: { path: { id } }, body: { note }, headers: { ...idem, ...ifMatch(revision) } })) as Promise<ProposalResponse>,
};
