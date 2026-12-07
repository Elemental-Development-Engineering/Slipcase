/** M5-shaped builders (api-contract section 12). Override any field per test. */
import type { RecordedCall, MockReply } from "./helpers";
import { adminUser, meBody } from "./helpers";

import type { Schemas } from "@/lib/api/client";

export const ADA = { id: "p1", display_name: "Ada" };
export const BEN = { id: "p2", display_name: "Ben" };
export const CLEO = { id: "p3", display_name: "Cleo" };

export const profilesAll: Schemas["ProfileAccess"][] = [
  { person_id: "p1", display_name: "Ada", permission: "edit" },
  { person_id: "p2", display_name: "Ben", permission: "edit" },
  { person_id: "p3", display_name: "Cleo", permission: "view" },
];

/** A viewer (logs their own activity) linked to Ada, with the given profiles. */
export function activityMe(profiles: Schemas["ProfileAccess"][] = profilesAll, over: Partial<Schemas["Me"]> = {}): Schemas["Me"] {
  return {
    ...meBody,
    user: { ...adminUser, role: "viewer", person_id: "p1" },
    effective_scopes: ["catalog:read", "activity:read", "activity:write"],
    profiles,
    ...over,
  };
}

export const session = (over: Partial<Schemas["ActivitySession"]> = {}): Schemas["ActivitySession"] => ({
  id: "s1",
  person: ADA,
  work: { id: "w1", type: "BOOK", title: "The Lantern Keeper" },
  activity_type: "READ",
  state: "READING",
  tracking_level: "WORK",
  started_on: null,
  completed_on: null,
  release: null,
  holding: null,
  external_reference_url: null,
  is_current: true,
  allowed_transitions: ["PAUSED", "COMPLETED", "DID_NOT_FINISH"],
  can_edit: true,
  revision: 1,
  created_at: "2026-11-01T18:30:00.000Z",
  updated_at: "2026-11-01T18:30:00.000Z",
  created_by: "user:ada",
  modified_by: "user:ada",
  ui_url: "/works/w1",
  ...over,
});

export const sessionResponse = (over: Partial<Schemas["ActivitySessionResponse"]> = {}): Schemas["ActivitySessionResponse"] => ({ ...session(over), warnings: [] });

export const entry = (s: Schemas["ActivitySession"], over: Partial<Schemas["WorkActivityEntry"]> = {}): Schemas["WorkActivityEntry"] => ({
  person: s.person,
  is_active: true,
  permission: "edit",
  activity_type: s.activity_type,
  current_session: s,
  session_count: 1,
  completed_count: 0,
  last_completed_on: null,
  ...over,
});

export const summary = (over: Partial<Schemas["ActivitySummary"]> = {}): Schemas["ActivitySummary"] => ({
  year: 2026,
  today: "2026-11-07",
  current: { want_to_read: 0, reading: 0, paused: 0, plan_to_watch: 0, watching: 0 },
  completed_this_year: { read: 0, watch: 0 },
  session_count: 0,
  ...over,
});

/**
 * `GET /people/{id}/activity` over a fixed list of sessions per person: applies `state`,
 * `current` and `completed_year` like the server, and answers 403 for people not in `sessions`.
 */
export function personActivityHandler(sessions: Record<string, { person: Schemas["PersonRef"]; items: Schemas["ActivitySession"][]; permission?: Schemas["ProfileAccess"]["permission"] }>) {
  return (call: RecordedCall): MockReply => {
    const id = call.path.split("/")[4]!;
    const p = sessions[id];
    if (!p) return { status: 403, body: { error: { code: "PROFILE_FORBIDDEN", message: "Not shared.", details: {}, hint: null, request_id: "r" } } };
    let items = p.items;
    const states = call.query.get("state")?.split(",");
    if (states) items = items.filter((s) => states.includes(s.state));
    if (call.query.get("current") === "true") items = items.filter((s) => s["is_current"]);
    const year = call.query.get("completed_year");
    if (year) items = items.filter((s) => typeof s["completed_on"] === "string" && s.completed_on.startsWith(year));
    return {
      body: {
        person: p.person,
        permission: p.permission ?? "edit",
        summary: summary({ session_count: p.items.length }),
        items,
        total: items.length,
        limit: 50,
        offset: 0,
        ui_url: `/activity?person=${id}`,
      },
    };
  };
}

export const personView = (over: Partial<Schemas["PersonView"]> = {}): Schemas["PersonView"] => ({
  id: "p1",
  display_name: "Ada",
  notes: null,
  is_active: true,
  linked_user: null,
  permission: "edit",
  can_act_for: true,
  ...over,
});

export const userView = (over: Partial<Schemas["UserView"]> = {}): Schemas["UserView"] => ({
  id: "u2",
  username: "ben",
  display_name: "Ben",
  role: "viewer",
  can_review: false,
  is_active: true,
  person: BEN,
  person_access: [{ person_id: "p2", display_name: "Ben", permission: "edit" }],
  created_at: "2026-11-07T15:00:00.000Z",
  last_login_at: null,
  ...over,
});
