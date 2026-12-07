/**
 * Thin wrappers over the typed openapi-fetch client for the M2 routes (api-contract 8.11-8.25).
 * Every call is checked against the generated `paths`, so CSRF, Idempotency-Key, error mapping and
 * the single CSRF retry all come from the shared client and the types come from `backend/openapi.json`.
 */
import { api, ifMatch, ok } from "./client";
import type * as T from "./types";

type Idem = { "Idempotency-Key": string };
type Headers = Record<string, string>;
type Query = Record<string, string | number | boolean>;

/** Drop empty values so they never reach the query string. */
export function cleanQuery(q: object): Query {
  const out: Query = {};
  for (const [k, v] of Object.entries(q as Record<string, unknown>)) {
    if (v === undefined || v === null || v === "") continue;
    out[k] = v as string | number | boolean;
  }
  return out;
}

const rev = (r: number | null | undefined): Headers => (r == null ? {} : ifMatch(r));
const withRev = (idem: Idem, revision: number): Headers => ({ ...idem, ...ifMatch(revision) });

export const m2 = {
  referenceData: () => ok(api.GET("/api/v1/reference-data")),
  // `cleanQuery` yields comma-joined strings; the generated query type narrows `sort`/`owned`.
  searchWorks: (p: T.SearchParams) => ok(api.GET("/api/v1/search", { params: { query: cleanQuery(p) as T.SearchParams } })),
  getWork: (id: string) => ok(api.GET("/api/v1/works/{id}", { params: { path: { id } } })),
  patchWork: (id: string, revision: number, body: T.WorkPatch, idem: Idem) =>
    ok(api.PATCH("/api/v1/works/{id}", { params: { path: { id } }, body, headers: withRev(idem, revision) })) as Promise<T.WorkResponse>,
  getRelease: (id: string) => ok(api.GET("/api/v1/releases/{id}", { params: { path: { id } } })),
  patchRelease: (id: string, revision: number, body: T.ReleasePatch, idem: Idem) =>
    ok(api.PATCH("/api/v1/releases/{id}", { params: { path: { id } }, body, headers: withRev(idem, revision) })) as Promise<T.ReleaseResponse>,
  getHolding: (id: string) => ok(api.GET("/api/v1/holdings/{id}", { params: { path: { id } } })),
  createHolding: (body: T.HoldingCreate, idem: Idem) => ok(api.POST("/api/v1/holdings", { body, headers: idem })) as Promise<T.HoldingResponse>,
  patchHolding: (id: string, revision: number, body: T.HoldingPatch, idem: Idem) =>
    ok(api.PATCH("/api/v1/holdings/{id}", { params: { path: { id } }, body, headers: withRev(idem, revision) })) as Promise<T.HoldingResponse>,
  createEntry: (body: T.CatalogEntryRequest, idem: Idem) =>
    ok(api.POST("/api/v1/catalog-entries", { body, headers: idem })) as Promise<T.CatalogEntryResponse>,

  /** `owner` revision is optional (contract 8.16): when given it must be current. */
  attachIdentifier: (owner: "RELEASE" | "WORK", id: string, body: T.IdentifierAttachRequest, idem: Idem, revision?: number | null) =>
    ok(
      owner === "RELEASE"
        ? api.POST("/api/v1/releases/{id}/identifiers", { params: { path: { id } }, body, headers: { ...idem, ...rev(revision) } })
        : api.POST("/api/v1/works/{id}/identifiers", { params: { path: { id } }, body, headers: { ...idem, ...rev(revision) } }),
    ) as Promise<T.IdentifierAttachResponse>,
  deleteIdentifier: (id: string, idem: Idem, revision?: number | null) =>
    ok(api.DELETE("/api/v1/identifiers/{id}", { params: { path: { id } }, headers: { ...idem, ...rev(revision) } })) as Promise<T.IdentifierDeleteResponse>,

  listMediaFormats: () => ok(api.GET("/api/v1/media-formats", { params: { query: { limit: 200 } } })),
  createMediaFormat: (body: T.MediaFormatCreate, idem: Idem) =>
    ok(api.POST("/api/v1/media-formats", { body, headers: idem })) as Promise<T.MediaFormatResponse>,
  /** Formats have no revision, so no If-Match. */
  patchMediaFormat: (code: string, body: T.MediaFormatPatch, idem: Idem) =>
    ok(api.PATCH("/api/v1/media-formats/{code}", { params: { path: { code } }, body, headers: idem })) as Promise<T.MediaFormatResponse>,

  listLocations: () => ok(api.GET("/api/v1/locations", { params: { query: { limit: 200 } } })),
  getLocation: (id: string) => ok(api.GET("/api/v1/locations/{id}", { params: { path: { id } } })),
  createLocation: (body: T.LocationCreate, idem: Idem) => ok(api.POST("/api/v1/locations", { body, headers: idem })) as Promise<T.LocationResponse>,
  patchLocation: (id: string, revision: number, body: T.LocationPatch, idem: Idem) =>
    ok(api.PATCH("/api/v1/locations/{id}", { params: { path: { id } }, body, headers: withRev(idem, revision) })) as Promise<T.LocationResponse>,

  listProviders: () => ok(api.GET("/api/v1/digital-providers", { params: { query: { limit: 200 } } })),
  getProvider: (id: string) => ok(api.GET("/api/v1/digital-providers/{id}", { params: { path: { id } } })),
  createProvider: (body: T.DigitalProviderCreate, idem: Idem) =>
    ok(api.POST("/api/v1/digital-providers", { body, headers: idem })) as Promise<T.DigitalProviderResponse>,
  patchProvider: (id: string, revision: number, body: T.DigitalProviderPatch, idem: Idem) =>
    ok(
      api.PATCH("/api/v1/digital-providers/{id}", { params: { path: { id } }, body, headers: withRev(idem, revision) }),
    ) as Promise<T.DigitalProviderResponse>,

  listSeriesGroups: () => ok(api.GET("/api/v1/series-groups", { params: { query: { limit: 200 } } })),
};
