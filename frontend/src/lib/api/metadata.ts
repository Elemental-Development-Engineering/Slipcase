/** Typed wrappers for the M4 metadata routes (api-contract section 11.1-11.5), over the generated schema. */
import { api, ok, type Schemas } from "./client";

export type Candidate = Schemas["MetadataCandidateView"];
export type CandidateStatus = Candidate["status"];
export type SuggestedField = Schemas["SuggestedFieldView"];
export type Confidence = SuggestedField["confidence"];
export type CandidateAcceptRequest = Schemas["CandidateAcceptRequest"];
export type CandidateAcceptResponse = Schemas["CandidateAcceptResponse"];
export type MetadataSearchRequest = Schemas["MetadataSearchRequest"];
export type MetadataSearchResponse = Schemas["MetadataSearchResponse"];
export type EnrichResponse = Schemas["EnrichResponse"];
export type Job = Schemas["JobView"];
export type FieldProvenance = Schemas["FieldProvenanceEntry"];

type Idem = { "Idempotency-Key": string };

export const metadata = {
  listCandidates: (q: { work_id?: string; release_id?: string; status?: CandidateStatus; job_id?: string }) =>
    ok(api.GET("/api/v1/metadata/candidates", { params: { query: { limit: 50, status: "OPEN", ...q } } })),
  accept: (id: string, body: CandidateAcceptRequest, idem: Idem) =>
    ok(api.POST("/api/v1/metadata/candidates/{id}/accept", { params: { path: { id } }, body, headers: idem })) as Promise<CandidateAcceptResponse>,
  decline: (id: string, idem: Idem) => ok(api.POST("/api/v1/metadata/candidates/{id}/decline", { params: { path: { id } }, headers: idem })),
  /** A read: no Idempotency-Key is needed (the shared client adds one anyway; the server ignores it). */
  search: (body: MetadataSearchRequest) => ok(api.POST("/api/v1/metadata/search", { body })) as Promise<MetadataSearchResponse>,
  enrich: (workId: string, idem: Idem) =>
    ok(api.POST("/api/v1/works/{id}/enrich", { params: { path: { id: workId } }, body: {}, headers: idem })) as Promise<EnrichResponse>,
  getJob: (id: string) => ok(api.GET("/api/v1/jobs/{id}", { params: { path: { id } } })),
};
