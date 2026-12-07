import { StabilityGate, type StabilityOptions } from "./stability";
import { CameraError, classifyCameraError, hitToResult, type BarcodeScanner, type Decoder, type ScanResult } from "./types";

const FRAME_INTERVAL_MS = 120;

export interface CameraScannerOptions extends StabilityOptions {
  frameIntervalMs?: number;
  /** Called after any lifecycle change that affects the UI (camera list, torch support, paused...). */
  onStateChange?: () => void;
  /** Called when the camera cannot be (re)acquired after start (e.g. on returning to the tab). */
  onError?: (e: CameraError) => void;
}

/** Live camera scanner. Frames are decoded on-device and never leave it. */
export class CameraScanner implements BarcodeScanner {
  private stream: MediaStream | null = null;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private onResult: ((r: ScanResult) => void) | null = null;
  private running = false;
  private paused = false;
  private busy = false;
  /** Bumped by every closeCamera(); an open that started under an older value is stale. */
  private openGen = 0;
  private deviceId: string | null = null;
  private torchOn = false;
  private devices: MediaDeviceInfo[] = [];
  private readonly gate: StabilityGate;
  private readonly onVisibility = () => void this.handleVisibility();

  constructor(
    private readonly video: HTMLVideoElement,
    private readonly decoder: Decoder,
    private readonly opts: CameraScannerOptions = {},
  ) {
    this.gate = new StabilityGate(opts);
  }

  async start(onResult: (r: ScanResult) => void): Promise<void> {
    // Never touch getUserMedia outside a secure context.
    if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) throw new CameraError("insecure");
    this.onResult = onResult;
    this.running = true;
    this.paused = false;
    document.addEventListener("visibilitychange", this.onVisibility);
    try {
      await this.openCamera();
    } catch (e) {
      this.stop();
      throw classifyCameraError(e);
    }
    this.schedule();
  }

  private async openCamera(): Promise<void> {
    const video: MediaTrackConstraints = this.deviceId
      ? { deviceId: { exact: this.deviceId }, width: { ideal: 1280 }, height: { ideal: 720 } }
      : { facingMode: { ideal: "environment" }, width: { ideal: 1280 }, height: { ideal: 720 } };
    const gen = this.openGen;
    const stream = await navigator.mediaDevices.getUserMedia({ video, audio: false });
    if (!this.running || gen !== this.openGen) {
      // Stopped, hidden or switched while the permission prompt / device open was pending.
      stream.getTracks().forEach((t) => t.stop());
      return;
    }
    this.stream = stream;
    this.video.srcObject = stream;
    await this.video.play?.();
    try {
      this.devices = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === "videoinput");
    } catch {
      this.devices = [];
    }
    this.opts.onStateChange?.();
  }

  private closeCamera(): void {
    this.openGen++;
    this.stream?.getTracks().forEach((t) => t.stop());
    this.stream = null;
    this.video.srcObject = null;
    this.torchOn = false;
  }

  private track(): MediaStreamTrack | undefined {
    return this.stream?.getVideoTracks()[0];
  }

  private schedule(): void {
    clearTimeout(this.timer);
    if (!this.running) return;
    this.timer = setTimeout(() => void this.tick(), this.opts.frameIntervalMs ?? FRAME_INTERVAL_MS);
  }

  private async tick(): Promise<void> {
    if (!this.running) return;
    if (this.paused || this.gate.isLatched || this.busy || this.video.readyState < 2 || !this.video.videoWidth) {
      return this.schedule();
    }
    this.busy = true;
    try {
      const canvas = document.createElement("canvas");
      canvas.width = this.video.videoWidth;
      canvas.height = this.video.videoHeight;
      canvas.getContext("2d", { willReadFrequently: true })?.drawImage(this.video, 0, 0, canvas.width, canvas.height);
      const hits = await this.decoder.decode(canvas);
      if (this.running && !this.paused) {
        const stable = this.gate.push(hits[0] ?? null, performance.now());
        if (stable) this.onResult?.(hitToResult(stable, "camera"));
      }
    } catch {
      /* a failed frame is just a missed frame */
    } finally {
      this.busy = false;
    }
    this.schedule();
  }

  pause(): void {
    this.paused = true;
    this.opts.onStateChange?.();
  }

  async resume(): Promise<void> {
    if (!this.running) return;
    this.gate.reset();
    if (!this.stream && !document.hidden) {
      try {
        await this.openCamera();
      } catch (e) {
        this.opts.onError?.(classifyCameraError(e));
        return;
      }
    }
    this.paused = false;
    this.opts.onStateChange?.();
    this.schedule();
  }

  continue(): void {
    this.gate.continue();
  }

  /** Another input (typed, photo) owns the current item: do not emit camera reads until `continue()`. */
  hold(): void {
    this.gate.latch();
  }

  stop(): void {
    this.running = false;
    clearTimeout(this.timer);
    document.removeEventListener("visibilitychange", this.onVisibility);
    this.closeCamera();
  }

  /** Release the camera when the tab is hidden; reacquire when it returns. */
  private async handleVisibility(): Promise<void> {
    if (!this.running) return;
    if (document.hidden) {
      clearTimeout(this.timer);
      this.closeCamera();
      this.opts.onStateChange?.();
    } else if (!this.stream && !this.paused) {
      try {
        await this.openCamera();
        this.gate.reset();
        this.schedule();
      } catch (e) {
        this.opts.onError?.(classifyCameraError(e));
      }
    }
  }

  get isPaused(): boolean {
    return this.paused;
  }

  get canSwitchCamera(): boolean {
    return this.devices.length > 1;
  }

  async switchCamera(): Promise<void> {
    if (this.devices.length < 2) return;
    const current = this.track()?.getSettings?.().deviceId ?? this.deviceId;
    const idx = this.devices.findIndex((d) => d.deviceId === current);
    this.deviceId = this.devices[(idx + 1) % this.devices.length]!.deviceId;
    this.closeCamera();
    try {
      await this.openCamera();
    } catch (e) {
      throw classifyCameraError(e);
    }
    this.gate.reset();
  }

  supportsTorch(): boolean {
    const caps = this.track()?.getCapabilities?.() as { torch?: boolean } | undefined;
    return caps?.torch === true;
  }

  isTorchOn(): boolean {
    return this.torchOn;
  }

  async setTorch(enabled: boolean): Promise<void> {
    const t = this.track();
    if (!t || !this.supportsTorch()) return;
    await t.applyConstraints({ advanced: [{ torch: enabled } as MediaTrackConstraintSet] });
    this.torchOn = enabled;
    this.opts.onStateChange?.();
  }
}
