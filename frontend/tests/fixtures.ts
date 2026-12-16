/** M2-shaped response builders (api-contract 8.12-8.21). Override any field per test. */

import type { Schemas } from "@/lib/api/client";

/** An owner with no photos (`ImagesSummary`, contract 11.6). */
export const noImages = (items: Schemas["ImageView"][] = [], cover_id: string | null = null): Schemas["ImagesSummary"] => ({ total: items.length, cover_id, items });

export const referenceData = (over: Partial<Schemas["ReferenceData"]> = {}): Schemas["ReferenceData"] => ({
  generated_at: "2026-11-07T14:03:22.120Z",
  actor: { kind: "user", id: "u1", label: "user:ada" },
  effective_scopes: ["catalog:read", "catalog:write"],
  work_types: [],
  media_formats: [
    { code: "BLU_RAY", display_name: "Blu-ray", kind: "PHYSICAL", built_in: true, sort_order: 40 },
    { code: "DVD", display_name: "DVD", kind: "PHYSICAL", built_in: true, sort_order: 50 },
    { code: "HARDCOVER", display_name: "Hardcover", kind: "PHYSICAL", built_in: true, sort_order: 10 },
    { code: "PAPERBACK", display_name: "Paperback", kind: "PHYSICAL", built_in: true, sort_order: 20 },
  ],
  locations: [
    { id: "L1", name: "Office", parent_id: null, path: ["Office"], depth: 1 },
    { id: "L2", name: "Bookcase 1", parent_id: "L1", path: ["Office", "Bookcase 1"], depth: 2 },
  ],
  digital_providers: [{ id: "P1", label: "Home NAS", kind: "LOCAL_STORAGE" }],
  people: [{ id: "p1", display_name: "Ada", permission: "edit", can_act_for: true }],
  defaults: { person_id: "p1" },
  enums: {
    conditions: [], content_roles: [], coverage_statuses: [], creator_roles: [], cuts: [], format_kinds: [], holding_statuses: [],
    identifier_input_schemes: [], identifier_schemes: [], identifier_sources: [], metadata_states: [], ownership_kinds: [],
    provider_kinds: [], series_kinds: [], symbologies: [],
  },
  ...over,
});

export const workSummary = (over: Partial<Schemas["WorkSummary"]> = {}): Schemas["WorkSummary"] => ({
  id: "w1",
  type: "BOOK",
  title: "The Lantern Keeper",
  sort_title: null,
  original_year: 1993,
  metadata_state: "VERIFIED",
  revision: 2,
  release_count: 2,
  owned_holding_count: 3,
  creators: [{ name: "Mira Example", role: "AUTHOR" }],
  owned_formats: ["PAPERBACK"],
  matched_on: [],
  ui_url: "/works/w1",
  ...over,
});

export const page = <T>(items: T[]) => ({ items, total: items.length, limit: 50, offset: 0 });

export const holdingBrief = (over: Partial<Schemas["HoldingBrief"]> = {}): Schemas["HoldingBrief"] => ({
  id: "h1",
  ownership_kind: "PHYSICAL",
  status: "OWNED",
  condition: "GOOD",
  owner_person: null,
  location: { id: "L2", name: "Bookcase 1", path: ["Office", "Bookcase 1"] },
  digital_provider: null,
  revision: 3,
  ui_url: "/holdings/h1",
  ...over,
});

export const releaseSummary = (over: Partial<Schemas["ReleaseSummary"]> = {}): Schemas["ReleaseSummary"] => ({
  id: "r1",
  label: "Paperback",
  display_name: null,
  edition_name: null,
  release_year: 1994,
  metadata_state: "VERIFIED",
  owned_holding_count: 1,
  revision: 1,
  formats: [{ code: "PAPERBACK", display_name: "Paperback", kind: "PHYSICAL", quantity: 1 }],
  identifiers: [],
  coverage_label: null,
  ui_url: "/releases/r1",
  ...over,
});

export const workDetail = (over: Partial<Schemas["WorkDetail"]> = {}): Schemas["WorkDetail"] => ({
  id: "w1",
  type: "BOOK",
  title: "The Lantern Keeper",
  sort_title: null,
  description: null,
  original_year: 1993,
  primary_language: "en",
  metadata_state: "VERIFIED",
  revision: 2,
  created_at: "",
  updated_at: "",
  created_by: "user:ada",
  modified_by: "user:ada",
  creators: [{ name: "Mira Example", role: "AUTHOR", role_detail: null }],
  series: [],
  identifiers: [],
  releases: [releaseSummary()],
  holdings: [{ ...holdingBrief(), release: { id: "r1", label: "Paperback" } }],
  owned_holding_count: 1,
  owned_formats: ["PAPERBACK"],
  season_summary: null,
  activity: null,
  field_provenance: {},
  images: noImages(),
  ui_url: "/works/w1",
  ...over,
});

export const releaseDetail = (over: Partial<Schemas["ReleaseDetail"]> = {}): Schemas["ReleaseDetail"] => ({
  id: "r1",
  label: "Paperback",
  display_name: null,
  edition_name: null,
  publisher_or_studio: null,
  field_provenance: {},
  release_year: 1994,
  release_date: null,
  region_code: null,
  language: "en",
  packaging: null,
  cut: null,
  metadata_state: "VERIFIED",
  notes: null,
  formats: [{ code: "PAPERBACK", display_name: "Paperback", kind: "PHYSICAL", quantity: 1, description: null, technical_notes: null }],
  identifiers: [],
  contents: [
    { work: { id: "w1", type: "BOOK", title: "The Lantern Keeper" }, sequence: 1, content_role: "MAIN", notes: null, all_seasons_known: null, season_coverage: [], coverage_label: null },
  ],
  coverage_label: null,
  holdings: [holdingBrief()],
  revision: 1,
  created_at: "",
  updated_at: "",
  created_by: "user:ada",
  modified_by: "user:ada",
  images: noImages(),
  ui_url: "/releases/r1",
  ...over,
});

export const holdingView = (over: Partial<Schemas["HoldingView"]> = {}): Schemas["HoldingView"] => ({
  id: "h1",
  release: { id: "r1", label: "Paperback" },
  works: [{ id: "w1", type: "BOOK", title: "The Lantern Keeper" }],
  ownership_kind: "PHYSICAL",
  status: "OWNED",
  owner_person: null,
  location: { id: "L2", name: "Bookcase 1", path: ["Office", "Bookcase 1"] },
  digital_provider: null,
  condition: "GOOD",
  acquired_on: null,
  purchase_amount_minor: null,
  currency_code: null,
  notes: "Shelf 2",
  revision: 3,
  created_at: "",
  updated_at: "",
  created_by: "user:ada",
  modified_by: "user:ada",
  images: noImages(),
  ui_url: "/holdings/h1",
  ...over,
});

export const identifierView = (over: Partial<Schemas["IdentifierView"]> = {}): Schemas["IdentifierView"] => ({
  id: "i1",
  scheme: "ISBN_13",
  input_scheme: "EAN_13",
  raw_value: "9780000000026",
  normalized_value: "9780000000026",
  isbn_10: null,
  symbology: null,
  source: "MANUAL_ENTRY",
  source_detail: null,
  custom_label: null,
  validation_state: "VALID",
  evidence: null,
  created_at: "",
  created_by: "user:ada",
  ...over,
});
