import { queryKeys } from "@/lib/api/query-keys";
/**
 * The profile switch: whose activity the signed-in user is viewing or logging for.
 *
 * The choices are `GET /auth/me` `profiles` (the active people this user may view, with their
 * permission; admins get every active person). The Activity page also offers inactive people the
 * user still has a grant on (`GET /people?include_inactive=true` items with a non-null
 * `permission`), view-only and labelled "(inactive)": A18 keeps a retired person's history
 * readable by their grantees. Nothing else is ever offered, so an ungranted person cannot
 * appear. The choice is remembered per user in localStorage (best effort: storage can be missing
 * or throw), and the default is the user's linked person.
 */
import { useSyncExternalStore } from "react";
import { useQuery } from "@tanstack/react-query";
import { useAuth } from "@/features/auth/auth";
import { activityApi, type ProfileAccess } from "@/lib/api/activity";

/** A profile choice; `inactive` people are offered view-only (A18). */
export type Profile = ProfileAccess & { inactive?: boolean };

export function primaryProfileId(active: ProfileAccess[], linked?: string | null): string | null {
  if (linked && active.some((profile) => profile.person_id === linked)) return linked;
  return active.find((profile) => profile.permission === "edit")?.person_id ?? active[0]?.person_id ?? null;
}

/** The household view on the Activity page (every permitted person). */
export const EVERYONE = "all";

const listeners = new Set<() => void>();
let version = 0;
/** Used only when localStorage is unavailable, so a switch still holds within the page. */
const memory = new Map<string, string>();

const storageKey = (userId: string) => `slipcase.activity-profile.${userId}`;

function readStored(userId: string): string | null {
  try {
    return globalThis.localStorage.getItem(storageKey(userId));
  } catch {
    return memory.get(userId) ?? null;
  }
}

function writeStored(userId: string, value: string): void {
  try {
    globalThis.localStorage.setItem(storageKey(userId), value);
  } catch {
    memory.set(userId, value);
  }
  version += 1;
  for (const l of listeners) l();
}

function subscribe(cb: () => void): () => void {
  listeners.add(cb);
  return () => listeners.delete(cb);
}

export interface ProfileChoice {
  profiles: Profile[];
  /** Profiles this user may log for (`edit`, active). */
  editable: Profile[];
  /** The chosen person (never `EVERYONE`), or null when the user has no profiles. */
  personId: string | null;
  person: Profile | null;
  /** The raw choice: a person id or `EVERYONE` (household view). */
  choice: string | null;
  select: (personIdOrEveryone: string) => void;
}

/** Inactive people the caller holds a grant on (the server sets `permission` only then). */
function useInactiveGranted(enabled: boolean): Profile[] {
  const q = useQuery({
    queryKey: queryKeys.people.inactive,
    queryFn: () => activityApi.listPeople(true),
    enabled,
    retry: false,
  });
  if (!enabled || !q.data) return [];
  return q.data.items
    .filter((p) => !p.is_active && p.permission !== null)
    .map((p) => ({ person_id: p.id, display_name: p.display_name, permission: "view" as const, inactive: true }));
}

/**
 * `allowEveryone`: the Activity page offers a household view when there are permitted profiles;
 * other screens always resolve to one person. `includeInactive`: also offer inactive granted
 * people, view-only (the Activity page; never a place to log for someone).
 */
export function useProfileChoice({ allowEveryone = false, includeInactive = false }: { allowEveryone?: boolean; includeInactive?: boolean } = {}): ProfileChoice {
  const { me } = useAuth();
  useSyncExternalStore(subscribe, () => version);
  const active: Profile[] = me?.profiles ?? [];
  const inactive = useInactiveGranted(includeInactive && !!me?.effective_scopes.includes("activity:read"));
  const profiles: Profile[] = [...active, ...inactive.filter((p) => !active.some((a) => a.person_id === p.person_id))];
  const userId = me?.user?.id ?? me?.actor.id ?? "anonymous";
  const linked = me?.user?.person_id ?? null;
  const stored = readStored(userId);
  const known = (id: string | null | undefined): id is string => !!id && profiles.some((p) => p.person_id === id);
  const fallback = known(linked) ? linked : (primaryProfileId(active) ?? profiles[0]?.person_id ?? null);

  let choice: string | null;
  if (allowEveryone && stored === EVERYONE && profiles.length > 0) choice = EVERYONE;
  else choice = known(stored) ? stored : fallback;
  const personId = choice === EVERYONE ? fallback : choice;
  return {
    profiles,
    editable: profiles.filter((p) => p.permission === "edit" && !p.inactive),
    personId,
    person: profiles.find((p) => p.person_id === personId) ?? null,
    choice,
    select: (v: string) => {
      if (v === EVERYONE || known(v)) writeStored(userId, v);
    },
  };
}
