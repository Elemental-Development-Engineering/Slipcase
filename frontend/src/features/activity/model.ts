/**
 * Activity vocabulary for the UI (api-contract section 12): state and action labels per Work type,
 * and the client-side mirror of two server rules used only to shape forms (dates on planned and
 * terminal states). Which moves a session may make always comes from its `allowed_transitions`.
 *
 * TV is series-level (A14, M5-06): every TV label speaks of "the series" and none mentions
 * seasons or episodes.
 */
import type { ActivitySession, ActivityState, ActivityType } from "@/lib/api/activity";
import type { WorkType } from "@/lib/api/client";

export const READ_STATES: ActivityState[] = ["WANT_TO_READ", "READING", "PAUSED", "COMPLETED", "DID_NOT_FINISH"];
export const WATCH_STATES: ActivityState[] = ["PLAN_TO_WATCH", "WATCHING", "COMPLETED", "STOPPED"];
export const TERMINAL_STATES: ReadonlySet<ActivityState> = new Set(["COMPLETED", "DID_NOT_FINISH", "STOPPED"]);
export const PLANNED_STATES: ReadonlySet<ActivityState> = new Set(["WANT_TO_READ", "PLAN_TO_WATCH"]);
export const IN_PROGRESS_STATES: ActivityState[] = ["READING", "PAUSED", "WATCHING"];

/**
 * Mirror of the state machine (domain-model section 4.5; `domain/activity.py` TRANSITIONS), used
 * only where the move is not on a loaded session's `allowed_transitions`: ending the open
 * session a 409 names (its `details.state`). Keep in step with section 4.5.
 */
const MOVES: Partial<Record<ActivityState, ActivityState[]>> = {
  WANT_TO_READ: ["READING", "COMPLETED"],
  READING: ["PAUSED", "COMPLETED", "DID_NOT_FINISH"],
  PAUSED: ["READING", "COMPLETED", "DID_NOT_FINISH"],
  PLAN_TO_WATCH: ["WATCHING", "COMPLETED"],
  WATCHING: ["COMPLETED", "STOPPED"],
};
export const canMove = (from: ActivityState, to: ActivityState): boolean => MOVES[from]?.includes(to) ?? false;

export const activityTypeOf = (t: WorkType): ActivityType => (t === "BOOK" ? "READ" : "WATCH");
export const statesFor = (t: WorkType): ActivityState[] => (t === "BOOK" ? READ_STATES : WATCH_STATES);
export const isTerminal = (s: ActivityState): boolean => TERMINAL_STATES.has(s);
export const isPlanned = (s: ActivityState): boolean => PLANNED_STATES.has(s);

const BOOK: Partial<Record<ActivityState, string>> = {
  WANT_TO_READ: "Want to read",
  READING: "Reading",
  PAUSED: "Paused",
  COMPLETED: "Read",
  DID_NOT_FINISH: "Did not finish",
};
const FILM: Partial<Record<ActivityState, string>> = {
  PLAN_TO_WATCH: "Plan to watch",
  WATCHING: "Watching",
  COMPLETED: "Watched",
  STOPPED: "Stopped watching",
};
const SERIES: Partial<Record<ActivityState, string>> = {
  PLAN_TO_WATCH: "Plan to watch the series",
  WATCHING: "Watching the series",
  COMPLETED: "Watched (whole series)",
  STOPPED: "Stopped watching the series",
};

/** "Reading", "Watched", "Watched (whole series)". */
export function stateLabel(state: ActivityState, workType: WorkType): string {
  const table = workType === "BOOK" ? BOOK : workType === "TV_SERIES" ? SERIES : FILM;
  return table[state] ?? state;
}

/** The button text for moving a session from `from` to `to` (one of its `allowed_transitions`). */
export function transitionLabel(to: ActivityState, from: ActivityState, workType: WorkType): string {
  const tv = workType === "TV_SERIES";
  switch (to) {
    case "READING":
      return from === "PAUSED" ? "Resume reading" : "Start reading";
    case "PAUSED":
      return "Pause";
    case "COMPLETED":
      return workType === "BOOK" ? "Mark finished" : tv ? "Mark the series watched" : "Mark watched";
    case "DID_NOT_FINISH":
      return "Did not finish";
    case "WATCHING":
      return tv ? "Start watching the series" : "Start watching";
    case "STOPPED":
      return "Stop watching";
    default:
      return stateLabel(to, workType);
  }
}

/** A new session after a terminal one (A8): a reread or rewatch. */
export const againLabel = (t: WorkType): string => (t === "BOOK" ? "Read again" : t === "TV_SERIES" ? "Watch the series again" : "Watch again");
/** The state a reread or rewatch starts in. */
export const againState = (t: WorkType): ActivityState => (t === "BOOK" ? "READING" : "WATCHING");

/** One-click logs for a person with no session on the Work yet. */
export function quickStarts(t: WorkType): { state: ActivityState; label: string }[] {
  if (t === "BOOK")
    return [
      { state: "READING", label: "Start reading" },
      { state: "WANT_TO_READ", label: "Want to read" },
      { state: "COMPLETED", label: "Already read it" },
    ];
  if (t === "TV_SERIES")
    return [
      { state: "WATCHING", label: "Start watching the series" },
      { state: "PLAN_TO_WATCH", label: "Plan to watch" },
      { state: "COMPLETED", label: "Already watched the series" },
    ];
  return [
    { state: "WATCHING", label: "Start watching" },
    { state: "PLAN_TO_WATCH", label: "Plan to watch" },
    { state: "COMPLETED", label: "Already watched it" },
  ];
}

export const SERIES_NOTE = "Tracked for the series as a whole, as each person reports it. It says nothing about seasons or episodes.";

/** "Started 2026-11-01 · finished 2026-11-20", or the honest "no dates recorded". Dates are never invented. */
export function datesText(s: Pick<ActivitySession, "started_on" | "completed_on" | "state">): string {
  const bits: string[] = [];
  if (s.started_on) bits.push(`started ${formatDay(s.started_on)}`);
  if (s.completed_on) bits.push(`${s.state === "COMPLETED" ? "finished" : "ended"} ${formatDay(s.completed_on)}`);
  else if (isTerminal(s.state)) bits.push("end date not recorded");
  if (bits.length === 0) return "No dates recorded";
  const text = bits.join(" · ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** `YYYY-MM-DD` shown as a readable date without any time-zone shift. */
export function formatDay(iso: string): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso);
  if (!m) return iso;
  const d = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3])));
  return d.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric", timeZone: "UTC" });
}

/** The browser's local date as `YYYY-MM-DD`, for an explicit "Today" shortcut only (never a default). */
export function localToday(now: Date = new Date()): string {
  const p = (n: number) => String(n).padStart(2, "0");
  return `${now.getFullYear()}-${p(now.getMonth() + 1)}-${p(now.getDate())}`;
}

/** Copy context text for a session ("Paperback, physical copy"), or null when there is none. */
export function contextText(s: Pick<ActivitySession, "release" | "holding">): string | null {
  if (!s.release && !s.holding) return null;
  const kind = s.holding ? { PHYSICAL: "physical copy", OWNED_FILE: "owned file", STOREFRONT_ENTITLEMENT: "storefront licence" }[s.holding.ownership_kind] : null;
  return [s.release?.label, kind].filter(Boolean).join(", ");
}
