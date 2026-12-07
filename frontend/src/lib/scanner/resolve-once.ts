import { useCallback, useRef } from "react";

/**
 * At most one in-flight task per key (M3-03). A repeat call for a key already in flight
 * returns the same promise instead of starting a second request.
 */
export class ResolveOnce<T> {
  private readonly inFlight = new Map<string, Promise<T>>();

  run(key: string, task: () => Promise<T>): Promise<T> {
    const existing = this.inFlight.get(key);
    if (existing) return existing;
    const p = task().finally(() => {
      this.inFlight.delete(key);
    });
    this.inFlight.set(key, p);
    return p;
  }

  has(key: string): boolean {
    return this.inFlight.has(key);
  }

  get size(): number {
    return this.inFlight.size;
  }
}

export function useResolveOnce<T>() {
  const ref = useRef<ResolveOnce<T> | null>(null);
  ref.current ??= new ResolveOnce<T>();
  const guard = ref.current;
  return useCallback((key: string, task: () => Promise<T>) => guard.run(key, task), [guard]);
}
