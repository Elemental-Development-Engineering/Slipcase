/** Typed wrappers for the M3 scan-intake routes (api-contract section 9), over the generated schema. */
import { api, ok, type Schemas } from "./client";

export type ResolveRequest = Schemas["ResolveRequest"];
export type ResolveResult = Schemas["ResolveResult"];
export type ResolveMatch = Schemas["IdentifierMatch"];
export type MatchStatus = ResolveResult["match_status"];
export type MediaHint = NonNullable<ResolveRequest["media_hint"]>;
export type IntakeCommitRequest = Schemas["IntakeCommitRequest"];
export type IntakeCommitResponse = Schemas["IntakeCommitResponse"];
export type IntakeScan = Schemas["IntakeScan"];

type Idem = { "Idempotency-Key": string };

export const intake = {
  /** Read-only: classifies the code and looks for local matches. Never writes. */
  resolve: (body: ResolveRequest) => ok(api.POST("/api/v1/intake/resolve", { body })),

  /**
   * One confirmed add. The caller owns the Idempotency-Key: it must be the same on every retry of
   * this add (see `SubmissionKey`), so a lost response can never create a second Holding.
   */
  // The 202 ProposalFiled body (M6 review fallback) is agent-only: humans are never reviewed (P18).
  commit: (body: IntakeCommitRequest, idem: Idem) =>
    ok(api.POST("/api/v1/intake/commit", { body, headers: idem })) as Promise<IntakeCommitResponse>,

};
