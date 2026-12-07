import type { Hit } from "./types";

export interface StabilityOptions {
  /** Identical consecutive reads required before emitting. */
  stableReads?: number;
  /** Same code is suppressed this long after it was last seen, even after `continue()`. */
  cooldownMs?: number;
}

/**
 * Pure decode-stability gate (M3-03). Feed it one entry per frame (the first hit or null).
 * It emits a code only after N identical consecutive reads, then stays latched until
 * `continue()`, and ignores the same code while it is still in view / within the cooldown.
 */
export class StabilityGate {
  private candidate = "";
  private count = 0;
  private latched = false;
  private lastEmitted = "";
  private lastSeenAt = Number.NEGATIVE_INFINITY;
  private readonly stableReads: number;
  private readonly cooldownMs: number;

  constructor(opts: StabilityOptions = {}) {
    this.stableReads = Math.max(1, opts.stableReads ?? 2);
    this.cooldownMs = opts.cooldownMs ?? 2000;
  }

  push(hit: Hit | null, now: number): Hit | null {
    if (this.latched) {
      if (hit && hit.rawValue === this.lastEmitted) this.lastSeenAt = now;
      return null;
    }
    if (!hit) {
      this.candidate = "";
      this.count = 0;
      return null;
    }
    if (hit.rawValue === this.lastEmitted && now - this.lastSeenAt < this.cooldownMs) {
      this.lastSeenAt = now; // still in view: keep suppressing
      return null;
    }
    this.count = hit.rawValue === this.candidate ? this.count + 1 : 1;
    this.candidate = hit.rawValue;
    if (this.count < this.stableReads) return null;
    this.latched = true;
    this.lastEmitted = hit.rawValue;
    this.lastSeenAt = now;
    this.candidate = "";
    this.count = 0;
    return hit;
  }

  /** The caller finished handling the emitted code; detection may fire again. */
  continue(): void {
    this.latched = false;
    this.candidate = "";
    this.count = 0;
  }

  /** Stop emitting until `continue()`: another input (typed, photo) now owns the current item. */
  latch(): void {
    this.latched = true;
    this.candidate = "";
    this.count = 0;
  }

  /** Clear candidate progress (e.g. after pause/resume) without forgetting the cooldown. */
  reset(): void {
    this.candidate = "";
    this.count = 0;
  }

  get isLatched(): boolean {
    return this.latched;
  }
}
