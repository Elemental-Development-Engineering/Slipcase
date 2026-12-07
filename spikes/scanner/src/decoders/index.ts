import type { Decoder } from "./types";

export type Backend = "a" | "b";

/** Each backend is a dynamic import so its bundle cost is a separate, measurable chunk. */
export async function loadDecoder(backend: Backend, forceWasm = false): Promise<Decoder> {
  if (backend === "a") return (await import("./a")).createDecoderA(forceWasm);
  return (await import("./b")).createDecoderB();
}
