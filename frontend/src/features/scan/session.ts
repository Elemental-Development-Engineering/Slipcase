/**
 * Scan-session state that must survive route navigation inside the tab (M3-07): the recent-results
 * list, the added count, the add-form defaults and the beep preference. Kept in sessionStorage
 * (per tab, gone when the tab closes), every access wrapped because storage can be blocked.
 */
import { useSyncExternalStore } from "react";
import type { IntakeCommitRequest } from "@/lib/api/intake";

export type Outcome = "added" | "copy" | "skipped" | "pending" | "failed";

export interface RecentItem {
  id: string;
  at: number;
  code: string;
  title: string | null;
  outcome: Outcome;
  detail?: string;
  /** In-app path of the saved Release, when there is one. */
  link?: string;
  /** In-app path of the title (Work) of a saved disc: its "Find metadata" is there. */
  titleLink?: string;
  /** What to resend for `pending`/`failed` items; the key is reused so a retry never duplicates. */
  retry?: { body: IntakeCommitRequest; key: string };
}

export interface Defaults {
  ownership_kind: "PHYSICAL" | "OWNED_FILE" | "STOREFRONT_ENTITLEMENT";
  location_id: string;
  digital_provider_id: string;
  condition: string;
  formats: string[];
}

interface SessionState {
  items: RecentItem[];
  defaults: Defaults;
  beep: boolean;
}

const KEY_PREFIX = "accession.scan.session.v1";
/** The storage key is scoped by user id: retry bodies and idempotency keys belong to one account. */
const keyFor = (userId: string): string => `${KEY_PREFIX}.${userId}`;
const MAX_ITEMS = 50;

const EMPTY: SessionState = {
  items: [],
  defaults: { ownership_kind: "PHYSICAL", location_id: "", digital_provider_id: "", condition: "", formats: [] },
  beep: false,
};

function load(userId: string): SessionState {
  try {
    const raw = sessionStorage.getItem(keyFor(userId));
    if (!raw) return EMPTY;
    const parsed = JSON.parse(raw) as Partial<SessionState>;
    return {
      items: Array.isArray(parsed.items) ? parsed.items : [],
      defaults: { ...EMPTY.defaults, ...(parsed.defaults ?? {}) },
      beep: parsed.beep === true,
    };
  } catch {
    return EMPTY;
  }
}

let state: SessionState = EMPTY;
/** The signed-in user the in-memory state belongs to; null until `bindSessionUser`. */
let boundUser: string | null = null;
const listeners = new Set<() => void>();

function set(next: SessionState): void {
  state = next;
  try {
    if (boundUser) sessionStorage.setItem(keyFor(boundUser), JSON.stringify(next));
  } catch {
    /* storage blocked or full: the in-memory state still works for this page view */
  }
  listeners.forEach((l) => l());
}

/** Remove stored scan sessions (all users, or all but `keep`), including the old unscoped key. */
function purgeStorage(keep?: string): void {
  try {
    for (const k of Object.keys(sessionStorage)) {
      if (k.startsWith(KEY_PREFIX) && k !== keep) sessionStorage.removeItem(k);
    }
  } catch {
    /* storage blocked */
  }
}

/** Called once the signed-in user is known: load that user's session. Any other user's stored
 * session (and the unscoped legacy key) is dropped, so retries never cross accounts. */
export function bindSessionUser(userId: string): void {
  if (boundUser === userId) return;
  purgeStorage(keyFor(userId));
  boundUser = userId;
  state = load(userId);
  listeners.forEach((l) => l());
}

/** Session loss (401): forget the in-memory state but keep this user's stored list, so their
 * pending retries (and idempotency keys) survive re-login. A different user binding purges it. */
export function unbindSessionUser(): void {
  boundUser = null;
  state = EMPTY;
  listeners.forEach((l) => l());
}

/** Explicit sign-out: drop the list, retry bodies and keys from memory and storage. */
export function clearSessionForLogout(): void {
  boundUser = null;
  state = EMPTY;
  purgeStorage();
  listeners.forEach((l) => l());
}

function subscribe(l: () => void): () => void {
  listeners.add(l);
  return () => listeners.delete(l);
}

export function useScanSession(): SessionState & { addedCount: number } {
  const s = useSyncExternalStore(subscribe, () => state);
  return { ...s, addedCount: countAdded(s.items) };
}

export const countAdded = (items: RecentItem[]): number => items.filter((i) => i.outcome === "added" || i.outcome === "copy").length;

let seq = 0;
export function recordItem(item: Omit<RecentItem, "id" | "at">): string {
  const id = `${Date.now().toString(36)}-${seq++}`;
  set({ ...state, items: [{ ...item, id, at: Date.now() }, ...state.items].slice(0, MAX_ITEMS) });
  return id;
}

export function updateItem(id: string, patch: Partial<RecentItem>): void {
  set({ ...state, items: state.items.map((i) => (i.id === id ? { ...i, ...patch } : i)) });
}

export function setDefaults(patch: Partial<Defaults>): void {
  set({ ...state, defaults: { ...state.defaults, ...patch } });
}

export function setBeep(beep: boolean): void {
  set({ ...state, beep });
}

export function clearSession(): void {
  set({ ...EMPTY, defaults: state.defaults, beep: state.beep });
}

export function getDefaults(): Defaults {
  return state.defaults;
}

/** Test hook: reload from storage (after a simulated navigation) or reset. */
export function resetSessionForTests(next?: SessionState): void {
  state = next ?? EMPTY;
  boundUser = null;
  purgeStorage();
  listeners.forEach((l) => l());
}

/** Success feedback: a short vibration where supported, and an optional beep. */
export function signalSuccess(beep: boolean): void {
  try {
    navigator.vibrate?.(60);
  } catch {
    /* unsupported */
  }
  if (!beep) return;
  try {
    const Ctx = window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!Ctx) return;
    const ctx = new Ctx();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.frequency.value = 880;
    gain.gain.value = 0.05;
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + 0.12);
    osc.onended = () => void ctx.close();
  } catch {
    /* autoplay blocked or unsupported */
  }
}
