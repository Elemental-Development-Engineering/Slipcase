import type { PersonActivityQuery } from "./activity";
import type { SearchParams } from "./types";

function resource<Name extends string>(name: Name) {
  return {
    all: [name] as const,
    detail: (id: string | null | undefined) => [name, id] as const,
  };
}

export const queryKeys = {
  me: ["me"],
  setup: ["setup-status"],
  settings: ["settings"],
  reference: ["reference-data"],
  locations: ["locations"],
  providers: ["providers"],
  formats: ["media-formats"],
  series: ["series-groups"],
  people: { all: ["people"], admin: ["people", "admin"], inactive: ["people", "inactive-granted"] },
  users: ["users"],
  tokens: ["agent-tokens"],
  token: {
    detail: (id: string) => ["agent-token", id] as const,
    snippets: (id: string) => ["agent-token", id, "snippets"] as const,
    audit: (id: string, offset: number) => ["agent-token", id, "audit", offset] as const,
  },
  library: { all: ["library"], search: (q: SearchParams) => ["library", q] as const },
  work: resource("work"),
  release: resource("release"),
  holding: resource("holding"),
  location: resource("location"),
  provider: resource("provider"),
  user: resource("user"),
  image: resource("image"),
  workPicker: (term: string) => ["work-picker", term] as const,
  candidates: {
    all: ["candidates"],
    list: (workId?: string, releaseId?: string) => ["candidates", { workId, releaseId }] as const,
  },
  aiStatus: ["ai", "status"],
  backups: ["admin", "backups"],
  activity: {
    all: ["activity"],
    person: (personId: string, query: PersonActivityQuery) => ["activity", "person", personId, query] as const,
    work: (workId: string, personId: string) => ["activity", "work", workId, personId] as const,
  },
  session: resource("activity-session"),
  proposals: {
    pending: ["proposals", "pending-count"],
    list: (status: string, offset: number) => ["proposals", "list", status, offset] as const,
    detail: (id: string) => ["proposals", "one", id] as const,
  },
} as const;
