import type { Hit } from "./types";

export interface StabilityOptions {
  /** Identical consecutive reads required before emitting. */
  stableReads?: number;
  /** Same code is suppressed this long after it was last seen, even after `continue()`. */
  cooldownMs?: number;
}

type LastRead = { code: string; at: number };
type Gate =
  | { status: "idle" }
  | { status: "accumulating"; code: string; count: number; last: LastRead | null }
  | { status: "latched"; last: LastRead | null }
  | { status: "cooldown"; last: LastRead };

function released(last: LastRead | null): Gate {
  return last ? { status: "cooldown", last } : { status: "idle" };
}

function frame(state: Gate, hit: Hit | null, now: number, required: number, cooldown: number): Gate {
  const last = state.status === "idle" ? null : state.last;
  if (state.status === "latched") {
    return last && last.code === hit?.rawValue ? { status: "latched", last: { ...last, at: now } } : state;
  }
  if (!hit) return released(last);
  if (last?.code === hit.rawValue && now - last.at < cooldown) return { status: "cooldown", last: { ...last, at: now } };
  const count = state.status === "accumulating" && state.code === hit.rawValue ? state.count + 1 : 1;
  return count >= required
    ? { status: "latched", last: { code: hit.rawValue, at: now } }
    : { status: "accumulating", code: hit.rawValue, count, last };
}

export class StabilityGate {
  private state: Gate = { status: "idle" };
  constructor(private readonly opts: StabilityOptions = {}) {}

  push(hit: Hit | null, now: number): Hit | null {
    const previous = this.state;
    this.state = frame(previous, hit, now, this.opts.stableReads ?? 2, this.opts.cooldownMs ?? 2000);
    return previous.status !== "latched" && this.state.status === "latched" ? hit : null;
  }

  continue() {
    this.state = released(this.state.status === "idle" ? null : this.state.last);
  }

  latch() {
    this.state = { status: "latched", last: this.state.status === "idle" ? null : this.state.last };
  }

  reset() {
    if (this.state.status === "accumulating") this.state = released(this.state.last);
  }

  get isLatched() { return this.state.status === "latched"; }
}
