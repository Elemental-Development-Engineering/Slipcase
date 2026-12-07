import { StabilityGate, type StabilityOptions } from "./stability";
import { CameraError, classifyCameraError, hitToResult, type BarcodeScanner, type Decoder, type ScanResult } from "./types";

export type CameraState =
  | { status: "idle" | "opening" | "live" | "paused" | "stopped" }
  | { status: "switching" | "backgrounded"; resumeAs: "live" | "paused" }
  | { status: "error"; error: CameraError };

/** Opening, backgrounding, failure and stop can interrupt an outstanding operation. */
function advance(current: CameraState, next: CameraState): CameraState {
  switch (next.status) {
    case "idle": return current;
    case "live":
      return current.status === "opening" || current.status === "switching" || current.status === "paused" ? next : current;
    case "paused":
      return current.status === "live" || current.status === "switching" || current.status === "backgrounded" ? next : current;
    case "switching":
      return current.status === "live" || current.status === "paused" ? next : current;
    default: return next;
  }
}

export interface CameraScannerOptions extends StabilityOptions {
  frameIntervalMs?: number;
  onStateChange?: () => void;
  onError?: (e: CameraError) => void;
}

export class CameraScanner implements BarcodeScanner {
  private phase: CameraState = { status: "idle" };
  private stream: MediaStream | null = null;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private onResult?: (r: ScanResult) => void;
  private deviceId: string | null = null;
  private torchOn = false;
  private devices: MediaDeviceInfo[] = [];
  private readonly gate: StabilityGate;
  private frameGeneration = 0;

  constructor(private readonly video: HTMLVideoElement, private readonly decoder: Decoder, private readonly opts: CameraScannerOptions = {}) {
    this.gate = new StabilityGate(opts);
  }

  get state(): CameraState { return this.phase; }

  private transition(next: CameraState) {
    const phase = advance(this.phase, next);
    if (phase === this.phase) return;
    clearTimeout(this.timer);
    this.phase = phase;
    this.opts.onStateChange?.();
    if (next.status === "live") this.schedule();
  }

  private release() {
    this.stream?.getTracks().forEach((t) => t.stop());
    this.stream = null;
    this.video.srcObject = null;
    this.torchOn = false;
  }

  private fail(e: unknown) {
    const error = classifyCameraError(e);
    this.release();
    document.removeEventListener("visibilitychange", this.onVisibility);
    this.transition({ status: "error", error });
    this.opts.onError?.(error);
    return error;
  }

  async start(onResult: (r: ScanResult) => void): Promise<void> {
    this.release();
    this.gate.continue();
    this.devices = [];
    this.onResult = onResult;
    if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) throw this.fail(new CameraError("insecure"));
    document.addEventListener("visibilitychange", this.onVisibility);
    if (document.hidden) return this.transition({ status: "backgrounded", resumeAs: "live" });
    await this.open({ status: "opening" });
  }

  private async open(operation: { status: "opening" } | { status: "switching"; resumeAs: "live" | "paused" }) {
    this.transition(operation);
    const video: MediaTrackConstraints = {
      ...(this.deviceId ? { deviceId: { exact: this.deviceId } } : { facingMode: { ideal: "environment" } }),
      width: { ideal: 1280 }, height: { ideal: 720 },
    };
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ video, audio: false });
      if (this.phase !== operation) {
        stream.getTracks().forEach((t) => t.stop());
        return;
      }
      this.stream = stream;
      this.video.srcObject = stream;
      await this.video.play();
      if (this.phase !== operation) return;
      const devices = await navigator.mediaDevices.enumerateDevices().catch(() => []);
      if (this.phase !== operation) return;
      this.devices = devices.filter((d) => d.kind === "videoinput");
      this.gate.reset();
      this.transition({ status: operation.status === "switching" ? operation.resumeAs : "live" });
    } catch (e) {
      if (this.phase === operation) throw this.fail(e);
    }
  }

  private schedule() {
    this.timer = setTimeout(() => void this.tick(), this.opts.frameIntervalMs ?? 120);
  }

  private async tick() {
    const phase = this.phase;
    const generation = this.frameGeneration;
    if (phase.status !== "live") return;
    try {
      if (!this.gate.isLatched && this.video.readyState >= 2 && this.video.videoWidth) {
        const canvas = document.createElement("canvas");
        canvas.width = this.video.videoWidth;
        canvas.height = this.video.videoHeight;
        canvas.getContext("2d", { willReadFrequently: true })?.drawImage(this.video, 0, 0, canvas.width, canvas.height);
        const hits = await this.decoder.decode(canvas);
        if (this.phase === phase && this.frameGeneration === generation) {
          const stable = this.gate.push(hits[0] ?? null, performance.now());
          if (stable) this.onResult?.(hitToResult(stable, "camera"));
        }
      }
    } catch {
      /* A missed frame can be retried on the next tick. */
    }
    if (this.phase === phase) this.schedule();
  }

  pause() {
    if (this.phase.status === "live") this.transition({ status: "paused" });
  }

  async resume() {
    if (!this.isPaused) return;
    this.gate.reset();
    if (document.hidden) return this.transition({ status: "backgrounded", resumeAs: "live" });
    if (this.stream) return this.transition({ status: "live" });
    await this.open({ status: "opening" }).catch(() => {}); // open reports errors through onError
  }

  continue() { this.frameGeneration++; this.gate.continue(); }
  hold() { this.frameGeneration++; this.gate.latch(); }

  stop() {
    document.removeEventListener("visibilitychange", this.onVisibility);
    this.release();
    this.transition({ status: "stopped" });
  }

  private readonly onVisibility = () => {
    const phase = this.phase;
    if (phase.status === "stopped" || phase.status === "idle" || phase.status === "error") return;
    if (document.hidden && phase.status !== "backgrounded") {
      const resumeAs = phase.status === "switching" ? phase.resumeAs : phase.status === "paused" ? "paused" : "live";
      this.release();
      this.transition({ status: "backgrounded", resumeAs });
    } else if (!document.hidden && phase.status === "backgrounded") {
      if (phase.resumeAs === "paused") this.transition({ status: "paused" });
      else void this.open({ status: "opening" }).catch(() => {});
    }
  };

  get isPaused() {
    return this.phase.status === "paused" || (this.phase.status === "backgrounded" && this.phase.resumeAs === "paused");
  }

  get canSwitchCamera() {
    return (this.phase.status === "live" || this.phase.status === "paused") && this.devices.length > 1;
  }

  async switchCamera() {
    const phase = this.phase;
    if (!this.canSwitchCamera || (phase.status !== "live" && phase.status !== "paused")) return;
    const current = this.track()?.getSettings?.().deviceId ?? this.deviceId;
    const idx = this.devices.findIndex((d) => d.deviceId === current);
    this.deviceId = this.devices[(idx + 1) % this.devices.length]!.deviceId;
    this.release();
    await this.open({ status: "switching", resumeAs: phase.status });
  }

  private track() { return this.stream?.getVideoTracks()[0]; }
  supportsTorch() {
    const caps = this.track()?.getCapabilities?.() as { torch?: boolean } | undefined;
    return caps?.torch === true;
  }
  isTorchOn() { return this.torchOn; }

  async setTorch(enabled: boolean) {
    const track = this.track();
    const phase = this.phase;
    if (!track || !this.supportsTorch() || (phase.status !== "live" && phase.status !== "paused")) return;
    try {
      await track.applyConstraints({ advanced: [{ torch: enabled } as MediaTrackConstraintSet] });
      if (this.phase !== phase) return;
      this.torchOn = enabled;
      this.opts.onStateChange?.();
    } catch (e) {
      if (this.phase === phase) throw this.fail(e);
    }
  }
}
