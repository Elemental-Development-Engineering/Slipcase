// Scanner abstraction from implementation plan section 9.2. Everything converges on ScanResult.
import type { Decoder, Hit } from "./decoders/types";

export interface ScanResult {
  rawValue: string;
  symbology: string;
  capturedAt: string;
}

export interface BarcodeScanner {
  start(onDetected: (result: ScanResult) => void): Promise<void>;
  pause(): void;
  resume(): Promise<void>;
  stop(): void;
  supportsTorch(): boolean;
  setTorch?(enabled: boolean): Promise<void>;
}

export interface ScanHooks {
  /** Called after every decode attempt with its duration. */
  onDecodeTime?: (ms: number) => void;
  log?: (msg: string) => void;
}

function toResult(h: Hit): ScanResult {
  return { rawValue: h.rawValue, symbology: h.symbology, capturedAt: new Date().toISOString() };
}

function canvasFrom(src: CanvasImageSource, w: number, h: number): HTMLCanvasElement {
  const c = document.createElement("canvas");
  c.width = w;
  c.height = h;
  c.getContext("2d", { willReadFrequently: true })!.drawImage(src, 0, 0, w, h);
  return c;
}

async function timedDecode(decoder: Decoder, canvas: HTMLCanvasElement, hooks: ScanHooks): Promise<Hit[]> {
  const t0 = performance.now();
  const hits = await decoder.decode(canvas);
  hooks.onDecodeTime?.(performance.now() - t0);
  return hits;
}

const FRAME_INTERVAL_MS = 120;
const STABLE_READS = 2; // identical value on N consecutive frames = "stable"
const REPEAT_SUPPRESS_MS = 1500; // same code still in view after Continue is ignored

/** Live rear-camera scanner. Pauses itself on the first stable read; resume() = "Continue". */
export class CameraScanner implements BarcodeScanner {
  private stream: MediaStream | null = null;
  private timer: number | undefined;
  private onDetected: ((r: ScanResult) => void) | null = null;
  private paused = false;
  private running = false;
  private candidate = "";
  private candidateCount = 0;
  private lastEmitted = "";
  private lastSeenAt = 0;
  private torchOn = false;
  private readonly onVisibility = () => void this.handleVisibility();

  constructor(
    private readonly video: HTMLVideoElement,
    private readonly decoder: Decoder,
    private readonly hooks: ScanHooks = {},
  ) {}

  async start(onDetected: (r: ScanResult) => void): Promise<void> {
    if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
      throw new Error("Live camera needs a secure context (HTTPS)");
    }
    this.onDetected = onDetected;
    this.running = true;
    this.paused = false;
    document.addEventListener("visibilitychange", this.onVisibility);
    await this.openCamera();
    this.schedule();
  }

  private async openCamera(): Promise<void> {
    this.stream = await navigator.mediaDevices.getUserMedia({
      video: { facingMode: { ideal: "environment" }, width: { ideal: 1280 }, height: { ideal: 720 } },
      audio: false,
    });
    this.video.srcObject = this.stream;
    await this.video.play();
    this.hooks.log?.(`camera open: ${this.track()?.label ?? "?"}`);
  }

  private closeCamera(): void {
    this.stream?.getTracks().forEach((t) => t.stop());
    this.stream = null;
    this.video.srcObject = null;
    this.torchOn = false;
  }

  private track(): MediaStreamTrack | undefined {
    return this.stream?.getVideoTracks()[0];
  }

  private schedule(): void {
    window.clearTimeout(this.timer);
    if (!this.running) return;
    this.timer = window.setTimeout(() => void this.tick(), FRAME_INTERVAL_MS);
  }

  private async tick(): Promise<void> {
    if (!this.running) return;
    if (this.paused || this.video.readyState < 2 || !this.video.videoWidth) return this.schedule();
    try {
      const canvas = canvasFrom(this.video, this.video.videoWidth, this.video.videoHeight);
      const hits = await timedDecode(this.decoder, canvas, this.hooks);
      this.handleHits(hits);
    } catch (e) {
      this.hooks.log?.(`decode error: ${String(e)}`);
    }
    this.schedule();
  }

  private handleHits(hits: Hit[]): void {
    const hit = hits[0];
    if (!hit) {
      this.candidate = "";
      this.candidateCount = 0;
      return;
    }
    const now = performance.now();
    if (hit.rawValue === this.lastEmitted && now - this.lastSeenAt < REPEAT_SUPPRESS_MS) {
      this.lastSeenAt = now; // still in view: keep suppressing
      return;
    }
    this.candidateCount = hit.rawValue === this.candidate ? this.candidateCount + 1 : 1;
    this.candidate = hit.rawValue;
    if (this.candidateCount >= STABLE_READS) {
      this.lastEmitted = hit.rawValue;
      this.lastSeenAt = now;
      this.paused = true; // stay paused until the UI calls resume() ("Continue")
      this.candidate = "";
      this.candidateCount = 0;
      this.onDetected?.(toResult(hit));
    }
  }

  pause(): void {
    this.paused = true;
  }

  async resume(): Promise<void> {
    if (!this.running) return;
    if (!this.stream) await this.openCamera();
    this.candidate = "";
    this.candidateCount = 0;
    this.paused = false;
    this.schedule();
  }

  stop(): void {
    this.running = false;
    window.clearTimeout(this.timer);
    document.removeEventListener("visibilitychange", this.onVisibility);
    this.closeCamera();
  }

  /** Release the camera when the tab is backgrounded; reacquire when it returns. */
  private async handleVisibility(): Promise<void> {
    if (!this.running) return;
    if (document.hidden) {
      this.hooks.log?.("tab hidden: releasing camera");
      window.clearTimeout(this.timer);
      this.closeCamera();
    } else if (!this.stream) {
      this.hooks.log?.("tab visible: reacquiring camera");
      try {
        await this.openCamera();
        this.schedule();
      } catch (e) {
        this.hooks.log?.(`reacquire failed: ${String(e)}`);
      }
    }
  }

  supportsTorch(): boolean {
    const caps = this.track()?.getCapabilities?.() as { torch?: boolean } | undefined;
    return caps?.torch === true;
  }

  async setTorch(enabled: boolean): Promise<void> {
    const t = this.track();
    if (!t || !this.supportsTorch()) return;
    await t.applyConstraints({ advanced: [{ torch: enabled } as MediaTrackConstraintSet] });
    this.torchOn = enabled;
  }

  isTorchOn(): boolean {
    return this.torchOn;
  }
}

/** Still-image path: `<input type=file accept="image/*" capture="environment">`. Works on plain HTTP. */
export class UploadedImageDecoder {
  constructor(
    private readonly decoder: Decoder,
    private readonly hooks: ScanHooks = {},
  ) {}

  async decodeFile(file: Blob): Promise<ScanResult | null> {
    const bmp = await createImageBitmap(file);
    try {
      const hits = await timedDecode(this.decoder, canvasFrom(bmp, bmp.width, bmp.height), this.hooks);
      return hits[0] ? toResult(hits[0]) : null;
    } finally {
      bmp.close();
    }
  }
}

/** Typed entry. Validates digits + GS1 check digit; symbology is inferred from length. */
export class ManualCodeInput {
  static parse(text: string): ScanResult | { error: string } {
    const code = text.replace(/[\s-]/g, "");
    const symbology = ({ 13: "ean_13", 12: "upc_a", 8: "ean_8" } as Record<number, string>)[code.length];
    if (!/^\d+$/.test(code) || !symbology) return { error: "Expected 8, 12 or 13 digits" };
    const body = code.slice(0, -1);
    const sum = [...body].reverse().reduce((a, d, i) => a + Number(d) * (i % 2 === 0 ? 3 : 1), 0);
    if (String((10 - (sum % 10)) % 10) !== code.slice(-1)) return { error: "Check digit does not match" };
    return { rawValue: code, symbology, capturedAt: new Date().toISOString() };
  }
}
