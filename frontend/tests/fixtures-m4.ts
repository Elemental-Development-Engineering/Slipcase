/** M4-shaped response builders (api-contract section 11). */

type Obj = Record<string, unknown>;

export const suggestedField = (value: unknown, confidence = "PROBABLE_WORK", evidence = "provider text") => ({ value, evidence, confidence });

export const candidateView = (over: Obj = {}) => ({
  id: "c1",
  source_kind: "PROVIDER",
  provider: "openlibrary",
  provider_item_id: "OL1W",
  candidate_kind: "WORK",
  lookup: null,
  matched_work_id: "w1",
  matched_release_id: null,
  suggested: {
    "work.description": suggestedField("A glass orchard."),
    "work.original_year": suggestedField(1994),
    "work.title": suggestedField("The Lantern Keeper"),
  },
  confidence_category: "PROBABLE_WORK",
  provenance: {
    provider: "openlibrary",
    retrieved_at: "2026-11-07T14:02:10.551Z",
    source_url: "https://openlibrary.org/search.json",
    payload_sha256: null,
    attribution: "Data from Open Library (openlibrary.org)",
    from_cache: false,
  },
  status: "OPEN",
  job_id: null,
  expires_at: "2026-12-07T14:02:10.551Z",
  decided_at: null,
  decided_by: null,
  created_by: "user:ada",
  created_at: "2026-11-07T14:02:10.551Z",
  updated_at: "2026-11-07T14:02:10.551Z",
  ...over,
});

export const candidatePage = (items: unknown[]) => ({ items, total: items.length, limit: 50, offset: 0 });

export const jobView = (over: Obj = {}) => ({
  id: "j1",
  type: "METADATA_FETCH",
  state: "PENDING",
  payload: { work_id: "w1" },
  actor: { kind: "user", id: "u1", label: "user:ada" },
  attempts: 0,
  max_attempts: 5,
  run_after: "2026-11-07T15:00:00.000Z",
  claimed_at: null,
  lease_expires_at: null,
  last_error: null,
  result: null,
  dedupe_key: "work:w1",
  completed_at: null,
  created_at: "2026-11-07T15:00:00.000Z",
  updated_at: "2026-11-07T15:00:00.000Z",
  ...over,
});

export const provEntry = (over: Obj = {}) => ({
  source: "MANUAL_ENTRY",
  evidence: null,
  confidence: null,
  at: "2026-11-07T14:58:12.000Z",
  accepted_by: "user:ada",
  user_confirmed: true,
  candidate_id: null,
  provider: null,
  ...over,
});
