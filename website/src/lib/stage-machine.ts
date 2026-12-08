import { models } from "../data/stage-demos";
import type { commands, filters, people, samples, transports } from "../data/stage-demos";

export const STAGE_TABS = ["model", "scan", "agents", "history", "ops"] as const;
export type StageTabId = (typeof STAGE_TABS)[number];

export interface ScreenshotSlide {
  /** Replaces the vignette with the matching StageTabId. Sources are site-local asset paths. */
  id: string;
  label: string;
  caption: string;
  darkSrc: string;
  lightSrc?: string;
  alt: string;
}

type Example = keyof typeof models;
type Sample = keyof typeof samples;
type Transport = keyof typeof transports;
type Person = keyof typeof people;
type Filter = keyof typeof filters;
type Command = keyof typeof commands;
type Review = "pending" | "approved" | "rejected";
type Phase = "ready" | "resolved" | "confirmed";

export type VignetteState =
  | { tab: "model"; example: Example; selectedHoldingIndex: number }
  | { tab: "scan"; sample: Sample; phase: Phase }
  | { tab: "agents"; transport: Transport; review: Review }
  | { tab: "history"; person: Person; filter: Filter }
  | { tab: "ops"; command: Command };

export type PlaybackState =
  | { status: "playing" }
  | { status: "paused"; reason: "user" | "interaction" | "reduced_motion" };

export type StageState = { vignette: VignetteState; playback: PlaybackState; tabOrder: readonly StageTabId[] };

export type StageEvent =
  | { type: "SELECT_TAB"; tab: StageTabId; source: "user" | "auto" }
  | { type: "STEP_TAB"; direction: "next" | "prev" | "first" | "last" }
  | { type: "TICK_NEXT" } | { type: "TOGGLE_PLAYBACK" }
  | { type: "PAUSE"; reason: "interaction" | "reduced_motion" }
  | { type: "MODEL_SELECT_EXAMPLE"; example: Example }
  | { type: "MODEL_SELECT_HOLDING"; index: number }
  | { type: "SCAN_RUN_SAMPLE"; sample: Sample }
  | { type: "SCAN_CONFIRM" } | { type: "SCAN_RESET" }
  | { type: "AGENT_SET_TRANSPORT"; transport: Transport }
  | { type: "AGENT_DECIDE_PROPOSAL"; decision: Exclude<Review, "pending"> }
  | { type: "AGENT_RESET_PROPOSAL" }
  | { type: "HISTORY_SET_PERSON"; person: Person } | { type: "HISTORY_SET_FILTER"; filter: Filter }
  | { type: "OPS_SELECT_COMMAND"; command: Command };

function initialVignette(tab: StageTabId): VignetteState {
  switch (tab) {
    case "model": return { tab, example: "novel", selectedHoldingIndex: 0 };
    case "scan": return { tab, sample: "isbn_book", phase: "ready" };
    case "agents": return { tab, transport: "mcp", review: "pending" };
    case "history": return { tab, person: "maya", filter: "all" };
    case "ops": return { tab, command: "status" };
    default: return tab satisfies never;
  }
}

export function createInitialStageState(opts: { reducedMotion?: boolean; initialTab?: StageTabId } = {}): StageState {
  return {
    vignette: initialVignette(opts.initialTab ?? "model"),
    playback: opts.reducedMotion ? { status: "paused", reason: "reduced_motion" } : { status: "playing" },
    tabOrder: STAGE_TABS,
  };
}

function interact(state: StageState, vignette: VignetteState): StageState {
  return { ...state, vignette, playback: { status: "paused", reason: "interaction" } };
}

export function transitionStage(state: StageState, event: StageEvent): StageState {
  const v = state.vignette;
  switch (event.type) {
    case "SELECT_TAB": {
      if (!state.tabOrder.includes(event.tab)) return state;
      const next = event.tab === v.tab ? v : initialVignette(event.tab);
      if (event.source === "user") return interact(state, next);
      return state.playback.status === "playing" ? { ...state, vignette: next } : state;
    }
    case "TICK_NEXT":
    case "STEP_TAB": {
      if (event.type === "TICK_NEXT" && state.playback.status === "paused") return state;
      const order = state.tabOrder;
      const i = order.indexOf(v.tab);
      const direction = event.type === "TICK_NEXT" ? "next" : event.direction;
      const index = {
        first: 0, last: order.length - 1,
        next: (i + 1) % order.length, prev: (i + order.length - 1) % order.length,
      }[direction];
      return transitionStage(state, {
        type: "SELECT_TAB", tab: order[index], source: event.type === "TICK_NEXT" ? "auto" : "user",
      });
    }
    case "TOGGLE_PLAYBACK":
      return { ...state, playback: state.playback.status === "playing" ? { status: "paused", reason: "user" } : { status: "playing" } };
    case "PAUSE":
      return state.playback.status === "paused" ? state : { ...state, playback: { status: "paused", reason: event.reason } };
    case "MODEL_SELECT_EXAMPLE":
      if (v.tab !== "model") return state;
      return interact(state, v.example === event.example ? v : { ...v, example: event.example, selectedHoldingIndex: 0 });
    case "MODEL_SELECT_HOLDING":
      if (v.tab !== "model" || !Number.isInteger(event.index) || event.index < 0 ||
          event.index >= models[v.example].holdings.length) return state;
      return interact(state, { ...v, selectedHoldingIndex: event.index });
    case "SCAN_RUN_SAMPLE":
      if (v.tab !== "scan" || (event.sample === v.sample && v.phase === "confirmed")) return state;
      return interact(state, { ...v, sample: event.sample, phase: "resolved" });
    case "SCAN_CONFIRM":
      if (v.tab !== "scan" || v.phase !== "resolved" || v.sample === "mass_market_upc") return state;
      return interact(state, { ...v, phase: "confirmed" });
    case "SCAN_RESET":
      if (v.tab !== "scan" || v.phase === "ready") return state;
      return interact(state, { ...v, phase: "ready" });
    case "AGENT_SET_TRANSPORT":
      if (v.tab !== "agents") return state;
      return interact(state, { ...v, transport: event.transport });
    case "AGENT_DECIDE_PROPOSAL":
      if (v.tab !== "agents" || v.review !== "pending") return state;
      return interact(state, { ...v, review: event.decision });
    case "AGENT_RESET_PROPOSAL":
      if (v.tab !== "agents" || v.review === "pending") return state;
      return interact(state, { ...v, review: "pending" });
    case "HISTORY_SET_PERSON":
      if (v.tab !== "history") return state;
      return interact(state, { ...v, person: event.person });
    case "HISTORY_SET_FILTER":
      if (v.tab !== "history") return state;
      return interact(state, { ...v, filter: event.filter });
    case "OPS_SELECT_COMMAND":
      if (v.tab !== "ops") return state;
      return interact(state, { ...v, command: event.command });
    default: return event satisfies never;
  }
}
