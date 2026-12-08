import type { VignetteState } from "../../lib/stage-machine";

type UnionKeys<T> = T extends unknown ? keyof T : never;
export type Field = UnionKeys<VignetteState>;

// Used on the server and in the browser so the first paint and first interaction agree.
export function matches(vignette: VignetteState, field: string, values: string): boolean {
  return Object.entries(vignette).some(([key, value]) => key === field && values.split(" ").includes(String(value)));
}

export function entries<T extends Record<string, unknown>>(data: T) {
  return Object.entries(data) as [keyof T & string, T[keyof T]][];
}
