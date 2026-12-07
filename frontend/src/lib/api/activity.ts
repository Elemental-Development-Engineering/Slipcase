/**
 * Typed wrappers for the M5 routes (api-contract section 12): people, users and grants, the
 * password change, and activity sessions. Shapes come from the generated schema; CSRF, the
 * Idempotency-Key (except on the password-bearing routes, A20) and error mapping come from the
 * shared client.
 */
import { api, ifMatch, ok, type Schemas } from "./client";
import { cleanQuery } from "./m2";
import type { paths } from "./schema";

type Idem = { "Idempotency-Key": string };

export type ActivitySession = Schemas["ActivitySession"];
export type ActivityState = ActivitySession["state"];
export type ActivityType = ActivitySession["activity_type"];
/** `alongside_open` / `complete_open` default to false on the server (A7, A25); sent only when chosen. */
export type ActivitySessionCreate = Omit<Schemas["ActivitySessionCreate"], "alongside_open" | "complete_open"> & {
  alongside_open?: boolean;
  complete_open?: boolean;
};
export type ActivitySessionPatch = Schemas["ActivitySessionPatch"];
export type ActivitySessionPage = Schemas["ActivitySessionPage"];
export type ActivitySessionResponse = Schemas["ActivitySessionResponse"];
export type PersonActivityPage = Schemas["PersonActivityPage"];
export type ActivitySummary = Schemas["ActivitySummary"];
export type WorkActivityEntry = Schemas["WorkActivityEntry"];
export type ProfileAccess = Schemas["ProfileAccess"];
export type Permission = ProfileAccess["permission"];
export type PersonView = Schemas["PersonView"];
export type PersonCreate = Schemas["PersonCreate"];
export type PersonPatch = Schemas["PersonPatch"];
export type UserView = Schemas["UserView"];
export type UserCreate = Schemas["UserCreate"];
export type UserPatch = Schemas["UserPatch"];
export type Role = UserView["role"];
export type PersonGrantInput = Schemas["PersonGrantInput"];

/** Query of GET /activity-sessions; list values (state, person_id, work_type) are comma-joined strings. */
export type SessionQuery = NonNullable<paths["/api/v1/activity-sessions"]["get"]["parameters"]["query"]>;
/** Query of GET /people/{id}/activity: the same without `person_id`. */
export type PersonActivityQuery = Omit<SessionQuery, "person_id">;

export const activityApi = {
  listPeople: (includeInactive = false) =>
    ok(api.GET("/api/v1/people", { params: { query: { include_inactive: includeInactive ? "true" : "false", limit: 200 } } })),
  createPerson: (body: PersonCreate, idem: Idem) => ok(api.POST("/api/v1/people", { body, headers: idem })),
  /** People have no revision (A19): no If-Match. */
  patchPerson: (id: string, body: PersonPatch, idem: Idem) => ok(api.PATCH("/api/v1/people/{id}", { params: { path: { id } }, body, headers: idem })),

  listUsers: () => ok(api.GET("/api/v1/users", { params: { query: { include_inactive: "true", limit: 200 } } })),
  getUser: (id: string) => ok(api.GET("/api/v1/users/{id}", { params: { path: { id } } })),
  /** Password-bearing: never an Idempotency-Key (A20; the client leaves it off for this path). */
  createUser: (body: UserCreate) => ok(api.POST("/api/v1/users", { body })),
  patchUser: (id: string, body: UserPatch, idem: Idem) => ok(api.PATCH("/api/v1/users/{id}", { params: { path: { id } }, body, headers: idem })),
  /** Replaces the user's whole grant set. */
  putPersonAccess: (id: string, grants: PersonGrantInput[], idem: Idem) =>
    ok(api.PUT("/api/v1/users/{id}/person-access", { params: { path: { id } }, body: { grants }, headers: idem })),
  /** Password-bearing: never an Idempotency-Key (A20). 204; other sessions are signed out. */
  changePassword: (current_password: string, new_password: string) => ok(api.POST("/api/v1/auth/password", { body: { current_password, new_password } })),

  listSessions: (q: SessionQuery) => ok(api.GET("/api/v1/activity-sessions", { params: { query: cleanQuery(q) as SessionQuery } })),
  personActivity: (id: string, q: PersonActivityQuery = {}) =>
    ok(api.GET("/api/v1/people/{id}/activity", { params: { path: { id }, query: cleanQuery(q) as PersonActivityQuery } })),
  getSession: (id: string) => ok(api.GET("/api/v1/activity-sessions/{id}", { params: { path: { id } } })),
  /** The generated type marks the defaulted flags as required; the server defaults them. */
  createSession: (body: ActivitySessionCreate, idem: Idem) => ok(api.POST("/api/v1/activity-sessions", { body: body as Schemas["ActivitySessionCreate"], headers: idem })),
  /** `If-Match` is required (A9). */
  patchSession: (id: string, revision: number, body: ActivitySessionPatch, idem: Idem) =>
    ok(api.PATCH("/api/v1/activity-sessions/{id}", { params: { path: { id } }, body, headers: { ...idem, ...ifMatch(revision) } })),
};
