import "./style.css";
import { loadDecoder, type Backend } from "./decoders";
import type { Decoder, Hit } from "./decoders/types";
import { CameraScanner, ManualCodeInput, UploadedImageDecoder, type ScanResult } from "./scanner";

const $ = <T extends HTMLElement>(id: string): T => document.getElementById(id) as T;

let count = 0;
let decoder: Decoder | null = null;
let scanner: CameraScanner | null = null;

function log(msg: string): void {
  const line = `${new Date().toLocaleTimeString()}  ${msg}\n`;
  const el = $("log");
  el.textContent = line + el.textContent;
}

function setTime(ms: number): void {
  $("s-time").textContent = `${ms.toFixed(1)} ms`;
}

function show(r: ScanResult, source: string): void {
  count += 1;
  $("s-result").textContent = r.rawValue;
  $("s-symbology").textContent = r.symbology;
  $("s-source").textContent = source;
  $("s-count").textContent = String(count);
  log(`${source}: ${r.rawValue} (${r.symbology})`);
}

function selected(): Backend {
  return (document.querySelector<HTMLInputElement>('input[name="backend"]:checked')?.value ?? "a") as Backend;
}

async function currentDecoder(): Promise<Decoder> {
  const d = await loadDecoder(selected(), $<HTMLInputElement>("force-wasm").checked);
  decoder = d;
  $("s-decoder").textContent = d.label;
  $("s-native").textContent = "BarcodeDetector" in globalThis ? "present" : "absent";
  return d;
}

function setCameraButtons(running: boolean): void {
  $<HTMLButtonElement>("btn-start").disabled = running;
  $<HTMLButtonElement>("btn-stop").disabled = !running;
  $<HTMLButtonElement>("btn-continue").disabled = true;
  $("btn-torch").hidden = true;
}

async function stopCamera(): Promise<void> {
  scanner?.stop();
  scanner = null;
  setCameraButtons(false);
}

$("btn-start").addEventListener("click", async () => {
  if (!window.isSecureContext) return; // never call getUserMedia without a secure context
  await stopCamera();
  const d = await currentDecoder();
  const s = new CameraScanner($("video") as HTMLVideoElement, d, { onDecodeTime: setTime, log });
  scanner = s;
  try {
    await s.start((r) => {
      show(r, "camera");
      $<HTMLButtonElement>("btn-continue").disabled = false;
    });
    setCameraButtons(true);
    $("btn-torch").hidden = !s.supportsTorch();
    log(`torch supported: ${s.supportsTorch()}`);
  } catch (e) {
    log(`camera failed: ${String(e)}; use photo or typed entry`);
    await stopCamera();
  }
});

$("btn-continue").addEventListener("click", async () => {
  $<HTMLButtonElement>("btn-continue").disabled = true;
  await scanner?.resume();
  log("continue");
});
$("btn-stop").addEventListener("click", () => void stopCamera());
$("btn-torch").addEventListener("click", () => {
  if (scanner) void scanner.setTorch(!scanner.isTorchOn()).catch((e) => log(`torch failed: ${String(e)}`));
});

$("file").addEventListener("change", async (ev) => {
  const input = ev.target as HTMLInputElement;
  const file = input.files?.[0];
  if (!file) return;
  const d = await currentDecoder();
  try {
    const r = await new UploadedImageDecoder(d, { onDecodeTime: setTime }).decodeFile(file);
    if (r) show(r, "photo");
    else log(`photo: no barcode found (${file.name}, ${file.size} bytes)`);
  } catch (e) {
    log(`photo decode failed: ${String(e)}`);
  }
  input.value = "";
});

$("manual").addEventListener("submit", (ev) => {
  ev.preventDefault();
  const r = ManualCodeInput.parse($<HTMLInputElement>("manual-code").value);
  if ("error" in r) log(`typed: ${r.error}`);
  else show(r, "typed");
});

document.querySelectorAll('input[name="backend"], #force-wasm').forEach((el) =>
  el.addEventListener("change", () => {
    void stopCamera();
    void currentDecoder().then((d) => log(`decoder: ${d.label}`));
  }),
);

if (!window.isSecureContext) {
  $("insecure").hidden = false;
  $<HTMLButtonElement>("btn-start").disabled = true;
  log("insecure context: live camera disabled (photo + typed entry only)");
}
void currentDecoder().then((d) => log(`decoder: ${d.label}`));

// Hook for the automated benchmark (scripts/bench.ts). Not used by the UI.
declare global {
  interface Window {
    __bench: {
      hasNative(): boolean;
      nativeFormats(): Promise<string[] | string>;
      decode(backend: Backend, forceWasm: boolean, bytes: number[]): Promise<{ label: string; hits: Hit[]; ms: number[]; initMs: number }>;
    };
  }
}
window.__bench = {
  hasNative: () => "BarcodeDetector" in globalThis,
  nativeFormats: async () => {
    const C = (globalThis as { BarcodeDetector?: { getSupportedFormats?: () => Promise<string[]> } }).BarcodeDetector;
    try {
      return (await C?.getSupportedFormats?.()) ?? [];
    } catch (e) {
      return String(e);
    }
  },
  async decode(backend, forceWasm, bytes) {
    const t0 = performance.now();
    const d = await loadDecoder(backend, forceWasm);
    const bmp = await createImageBitmap(new Blob([new Uint8Array(bytes)]));
    const c = document.createElement("canvas");
    c.width = bmp.width;
    c.height = bmp.height;
    c.getContext("2d", { willReadFrequently: true })!.drawImage(bmp, 0, 0);
    let hits = await d.decode(c); // first call includes wasm instantiation: report as init
    const initMs = performance.now() - t0;
    const ms: number[] = [];
    for (let i = 0; i < 5; i++) {
      const s = performance.now();
      hits = await d.decode(c);
      ms.push(performance.now() - s);
    }
    return { label: d.label, hits, ms, initMs };
  },
};
