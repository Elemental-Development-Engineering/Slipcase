import { afterEach, describe, expect, it, vi } from "vitest";
import {
  CameraScanner,
  ResolveOnce,
  StabilityGate,
  classifyCameraError,
  decodePhoto,
  parseTypedCode,
  type Decoder,
  type Hit,
  type ScanResult,
} from "@/lib/scanner";

const hit = (v: string, format = "ean_13"): Hit => ({ rawValue: v, format });

describe("StabilityGate", () => {
  it("needs two consecutive identical reads", () => {
    const g = new StabilityGate();
    expect(g.push(hit("A"), 0)).toBeNull();
    expect(g.push(hit("B"), 100)).toBeNull();
    expect(g.push(hit("B"), 200)).toEqual(hit("B"));
  });

  it("a gap resets progress", () => {
    const g = new StabilityGate();
    g.push(hit("A"), 0);
    g.push(null, 100);
    expect(g.push(hit("A"), 200)).toBeNull();
  });

  it("emits once and stays latched until continue()", () => {
    const g = new StabilityGate();
    const out = [0, 100, 200, 300, 400, 500].map((t) => g.push(hit("A"), t)).filter(Boolean);
    expect(out).toHaveLength(1);
    expect(g.isLatched).toBe(true);
  });

  it("dedupes the same code within the cooldown even after continue()", () => {
    const g = new StabilityGate({ cooldownMs: 2000 });
    g.push(hit("A"), 0);
    g.push(hit("A"), 100);
    g.continue();
    expect(g.push(hit("A"), 200)).toBeNull();
    expect(g.push(hit("A"), 300)).toBeNull();
    // gone from view long enough: allowed again
    expect(g.push(hit("A"), 5000)).toBeNull(); // first read of a new run
    expect(g.push(hit("A"), 5100)).toEqual(hit("A"));
  });

  it("a suppressed read interrupts accumulation of a different barcode", () => {
    const gate = new StabilityGate({ stableReads: 2 });
    gate.push(hit("A"), 0);
    gate.push(hit("A"), 10);
    gate.continue();
    gate.push(hit("B"), 20);
    gate.push(hit("A"), 30);
    expect(gate.push(hit("B"), 40)).toBeNull();
    expect(gate.push(hit("B"), 50)).toEqual(hit("B"));
  });

  it("a different code is not suppressed by the cooldown", () => {
    const g = new StabilityGate();
    g.push(hit("A"), 0);
    g.push(hit("A"), 100);
    g.continue();
    g.push(hit("B"), 200);
    expect(g.push(hit("B"), 300)).toEqual(hit("B"));
  });
});

describe("ResolveOnce", () => {
  it("never runs two in-flight tasks for one key", async () => {
    const once = new ResolveOnce<string>();
    let resolve!: (v: string) => void;
    const task = vi.fn(() => new Promise<string>((r) => (resolve = r)));
    const a = once.run("k", task);
    const b = once.run("k", task);
    expect(task).toHaveBeenCalledTimes(1);
    expect(once.size).toBe(1);
    resolve("x");
    await expect(Promise.all([a, b])).resolves.toEqual(["x", "x"]);
    expect(once.size).toBe(0);
    once.run("k", async () => "y");
    expect(task).toHaveBeenCalledTimes(1);
  });

  it("releases the key after a failure", async () => {
    const once = new ResolveOnce<string>();
    await expect(once.run("k", () => Promise.reject(new Error("no")))).rejects.toThrow("no");
    await expect(once.run("k", async () => "ok")).resolves.toBe("ok");
  });
});

function fakeVideo(): HTMLVideoElement {
  return Object.assign(document.createElement("video"), {}) as HTMLVideoElement;
}

function makeTrack(caps: Record<string, unknown> | undefined, id = "cam1") {
  return {
    stop: vi.fn(),
    getCapabilities: caps ? () => caps : undefined,
    getSettings: () => ({ deviceId: id }),
    applyConstraints: vi.fn(async () => {}),
  };
}

function stubMedia(track: ReturnType<typeof makeTrack>, devices: Array<{ deviceId: string }> = [{ deviceId: "cam1" }]) {
  const stream = { getTracks: () => [track], getVideoTracks: () => [track] };
  const getUserMedia = vi.fn(async () => stream);
  vi.stubGlobal("navigator", {
    mediaDevices: { getUserMedia, enumerateDevices: async () => devices.map((d) => ({ ...d, kind: "videoinput" })) },
  });
  return getUserMedia;
}

function liveVideo(): HTMLVideoElement {
  const v = fakeVideo();
  Object.defineProperty(v, "readyState", { value: 4 });
  Object.defineProperty(v, "videoWidth", { value: 640 });
  Object.defineProperty(v, "videoHeight", { value: 480 });
  v.play = vi.fn(async () => {});
  return v;
}

describe("CameraScanner with a fake decoder", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("decoder repeats emit exactly one result and one resolve", async () => {
    vi.useFakeTimers();
    stubMedia(makeTrack({}));
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
    const decoder: Decoder = { label: "fake", native: false, decode: vi.fn(async () => [hit("9780000000026")]) };
    const scanner = new CameraScanner(liveVideo(), decoder, { frameIntervalMs: 10 });
    const once = new ResolveOnce<void>();
    const resolveSpy = vi.fn(() => new Promise<void>((r) => setTimeout(r, 1000)));
    const results: ScanResult[] = [];
    await scanner.start((r) => {
      results.push(r);
      void once.run(r.raw_code, resolveSpy);
    });
    await vi.advanceTimersByTimeAsync(500);
    expect(results).toHaveLength(1);
    expect(results[0]).toEqual({ raw_code: "9780000000026", symbology: "EAN_13", addon: null, source: "camera" });
    expect(resolveSpy).toHaveBeenCalledTimes(1);
    expect(once.size).toBe(1);

    // continue(): the code is still in view, so the cooldown keeps it suppressed.
    scanner.continue();
    await vi.advanceTimersByTimeAsync(500);
    expect(results).toHaveLength(1);
    expect(resolveSpy).toHaveBeenCalledTimes(1);
    scanner.stop();
  });

  it("is secure-context gated: never calls getUserMedia when insecure", async () => {
    const gum = stubMedia(makeTrack({}));
    vi.spyOn(window, "isSecureContext", "get").mockReturnValue(false);
    const scanner = new CameraScanner(liveVideo(), { label: "f", native: false, decode: async () => [] });
    await expect(scanner.start(() => {})).rejects.toMatchObject({ kind: "insecure" });
    expect(gum).not.toHaveBeenCalled();
  });

  it("asks for the rear camera and releases it on stop", async () => {
    const track = makeTrack({});
    const gum = stubMedia(track);
    const scanner = new CameraScanner(liveVideo(), { label: "f", native: false, decode: async () => [] });
    await scanner.start(() => {});
    expect(gum).toHaveBeenCalledWith({ video: expect.objectContaining({ facingMode: { ideal: "environment" } }), audio: false });
    scanner.stop();
    expect(track.stop).toHaveBeenCalled();
  });

  it("detects torch capability only when the track reports it", async () => {
    const withTorch = new CameraScanner(liveVideo(), { label: "f", native: false, decode: async () => [] });
    stubMedia(makeTrack({ torch: true }));
    await withTorch.start(() => {});
    expect(withTorch.supportsTorch()).toBe(true);
    withTorch.stop();

    const noTorch = new CameraScanner(liveVideo(), { label: "f", native: false, decode: async () => [] });
    stubMedia(makeTrack({}));
    await noTorch.start(() => {});
    expect(noTorch.supportsTorch()).toBe(false);
    noTorch.stop();

    const noCaps = new CameraScanner(liveVideo(), { label: "f", native: false, decode: async () => [] });
    stubMedia(makeTrack(undefined));
    await noCaps.start(() => {});
    expect(noCaps.supportsTorch()).toBe(false);
    noCaps.stop();
  });

  it("offers camera switching only with more than one video input", async () => {
    const one = new CameraScanner(liveVideo(), { label: "f", native: false, decode: async () => [] });
    stubMedia(makeTrack({}), [{ deviceId: "cam1" }]);
    await one.start(() => {});
    expect(one.canSwitchCamera).toBe(false);
    one.stop();

    const two = new CameraScanner(liveVideo(), { label: "f", native: false, decode: async () => [] });
    stubMedia(makeTrack({}), [{ deviceId: "cam1" }, { deviceId: "cam2" }]);
    await two.start(() => {});
    expect(two.canSwitchCamera).toBe(true);
    two.stop();
  });

  it("restarting releases the previous stream and ignores a late play failure", async () => {
    const first = makeTrack({});
    stubMedia(first);
    const video = liveVideo();
    let rejectPlay!: (e: Error) => void;
    vi.mocked(video.play).mockImplementationOnce(() => new Promise<void>((_, reject) => { rejectPlay = reject; }));
    const scanner = new CameraScanner(video, { label: "fake", native: false, decode: async () => [] });
    const stale = scanner.start(() => {});
    await vi.waitFor(() => expect(video.play).toHaveBeenCalled());
    const second = makeTrack({});
    stubMedia(second);
    await scanner.start(() => {});
    rejectPlay(new Error("First device closed"));
    await stale;
    expect(first.stop).toHaveBeenCalledTimes(1);
    expect(second.stop).not.toHaveBeenCalled();
    expect(scanner.state.status).toBe("live");
    scanner.stop();
  });

  it("ignores device enumeration after stop", async () => {
    const track = makeTrack({});
    stubMedia(track);
    let finish!: (devices: MediaDeviceInfo[]) => void;
    const enumerate = vi.spyOn(navigator.mediaDevices, "enumerateDevices").mockImplementation(
      () => new Promise((resolve) => { finish = resolve; }),
    );
    const scanner = new CameraScanner(liveVideo(), { label: "fake", native: false, decode: async () => [] });
    const opening = scanner.start(() => {});
    await vi.waitFor(() => expect(enumerate).toHaveBeenCalled());
    scanner.stop();
    finish([]);
    await opening;
    expect(scanner.state.status).toBe("stopped");
    expect(track.stop).toHaveBeenCalledTimes(1);
  });

  it("ignores a torch constraint that settles on a released track", async () => {
    const track = makeTrack({ torch: true });
    let applied!: () => void;
    track.applyConstraints.mockImplementationOnce(() => new Promise((resolve) => { applied = resolve; }));
    stubMedia(track);
    const scanner = new CameraScanner(liveVideo(), { label: "fake", native: false, decode: async () => [] });
    await scanner.start(() => {});
    const pending = scanner.setTorch(true);
    scanner.stop();
    applied();
    await pending;
    expect(scanner.isTorchOn()).toBe(false);
    expect(scanner.state.status).toBe("stopped");
  });

  it("a failed switch closes the stream and stays in error until restarted", async () => {
    const track = makeTrack({});
    const open = stubMedia(track, [{ deviceId: "cam1" }, { deviceId: "cam2" }]);
    const video = liveVideo();
    const scanner = new CameraScanner(video, { label: "fake", native: false, decode: async () => [] });
    await scanner.start(() => {});
    open.mockRejectedValueOnce(new Error("Camera unavailable"));
    await expect(scanner.switchCamera()).rejects.toThrow();
    expect(scanner.state.status).toBe("error");
    expect(scanner.canSwitchCamera).toBe(false);
    expect(video.srcObject).toBeNull();
    await scanner.resume();
    expect(open).toHaveBeenCalledTimes(2);
    scanner.stop();
  });

  it("maps a permission denial to explanatory copy that names the fallbacks", async () => {
    const err = Object.assign(new Error("denied"), { name: "NotAllowedError" });
    vi.stubGlobal("navigator", { mediaDevices: { getUserMedia: vi.fn(async () => Promise.reject(err)) } });
    const scanner = new CameraScanner(liveVideo(), { label: "f", native: false, decode: async () => [] });
    const e = await scanner.start(() => {}).catch((x: unknown) => x);
    expect(e).toMatchObject({ kind: "permission_denied" });
    expect((e as Error).message).toMatch(/denied/i);
    expect((e as Error).message).toMatch(/photo|type/i);
  });
});

function setHidden(hidden: boolean) {
  Object.defineProperty(document, "hidden", { value: hidden, configurable: true });
  document.dispatchEvent(new Event("visibilitychange"));
}

describe("CameraScanner lifecycle (R1-07)", () => {
  afterEach(() => {
    setHidden(false);
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("releases the camera when the tab is hidden and reopens it when visible", async () => {
    const track = makeTrack({});
    const gum = stubMedia(track);
    const video = liveVideo();
    const scanner = new CameraScanner(video, { label: "f", native: false, decode: async () => [] });
    await scanner.start(() => {});
    expect(video.srcObject).not.toBeNull();
    setHidden(true);
    expect(track.stop).toHaveBeenCalledTimes(1);
    expect(video.srcObject).toBeNull();
    setHidden(false);
    await vi.waitFor(() => expect(gum).toHaveBeenCalledTimes(2));
    await vi.waitFor(() => expect(video.srcObject).not.toBeNull());
    scanner.stop();
  });

  it("stops a stream that arrives after the tab went hidden", async () => {
    const track = makeTrack({});
    const stream = { getTracks: () => [track], getVideoTracks: () => [track] };
    let deliver!: (s: typeof stream) => void;
    const gum = vi.fn(() => new Promise<typeof stream>((r) => (deliver = r)));
    vi.stubGlobal("navigator", { mediaDevices: { getUserMedia: gum, enumerateDevices: async () => [] } });
    const video = liveVideo();
    const scanner = new CameraScanner(video, { label: "f", native: false, decode: async () => [] });
    const started = scanner.start(() => {});
    setHidden(true); // permission prompt still open
    deliver(stream);
    await started;
    expect(track.stop).toHaveBeenCalled();
    expect(video.srcObject).toBeNull();
    scanner.stop();
  });

  it("resume reports a failed reacquire through onError instead of throwing", async () => {
    const track = makeTrack({});
    stubMedia(track);
    const onError = vi.fn();
    const scanner = new CameraScanner(liveVideo(), { label: "f", native: false, decode: async () => [] }, { onError });
    await scanner.start(() => {});
    scanner.pause();
    setHidden(true); // releases the stream while paused
    vi.stubGlobal("navigator", { mediaDevices: { getUserMedia: vi.fn(async () => Promise.reject(Object.assign(new Error("x"), { name: "NotReadableError" }))) } });
    Object.defineProperty(document, "hidden", { value: false, configurable: true }); // visible again, no event
    await expect(scanner.resume()).resolves.toBeUndefined();
    expect(onError).toHaveBeenCalledWith(expect.objectContaining({ kind: "in_use" }));
    scanner.stop();
  });
});

describe("classifyCameraError", () => {
  it.each([
    ["NotAllowedError", "permission_denied"],
    ["NotFoundError", "no_camera"],
    ["NotReadableError", "in_use"],
    ["OverconstrainedError", "unsatisfiable"],
    ["WeirdError", "unknown"],
  ])("%s -> %s", (name, kind) => {
    expect(classifyCameraError(Object.assign(new Error("x"), { name })).kind).toBe(kind);
  });
});

describe("typed entry", () => {
  it("accepts separators and sends symbology null", () => {
    expect(parseTypedCode("978-0 00-000002-6")).toEqual({
      ok: true,
      result: { raw_code: "9780000000026", symbology: null, addon: null, source: "typed" },
    });
  });

  it("does not guess UPC-E vs EAN-8 from an 8-digit length", () => {
    const r = parseTypedCode("01234565");
    expect(r.ok && r.result.symbology).toBeNull();
  });

  it("accepts a trailing X on an ISBN-10, any case or separators, normalised to uppercase (R1-01)", () => {
    for (const text of ["0-8044-2957-X", "080442957x", "0 8044 2957 x"]) {
      expect(parseTypedCode(text)).toEqual({ ok: true, result: { raw_code: "080442957X", symbology: null, addon: null, source: "typed" } });
    }
  });

  it("allows X only as the last of exactly 10 characters (R1-01)", () => {
    expect(parseTypedCode("12345678X").ok).toBe(false); // 9 chars
    expect(parseTypedCode("0804429X57").ok).toBe(false); // X not last
    expect(parseTypedCode("9780804429X7").ok).toBe(false);
    expect(parseTypedCode("08044295XX").ok).toBe(false);
    expect(parseTypedCode("X").ok).toBe(false);
  });

  it("rejects non-digits and bad lengths", () => {
    expect(parseTypedCode("12ab5678").ok).toBe(false);
    expect(parseTypedCode("123").ok).toBe(false);
    expect(parseTypedCode("").ok).toBe(false);
  });
});

describe("photo path", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("decodes on-device with the shared decoder and closes the bitmap", async () => {
    const close = vi.fn();
    vi.stubGlobal("createImageBitmap", vi.fn(async () => ({ close })));
    const decoder: Decoder = { label: "f", native: false, decode: async () => [hit("036000291452", "upc_a")] };
    const r = await decodePhoto(new Blob(["x"]), decoder);
    expect(r).toEqual({ raw_code: "036000291452", symbology: "UPC_A", addon: null, source: "photo" });
    expect(close).toHaveBeenCalled();
  });

  it("returns null when nothing is found", async () => {
    vi.stubGlobal("createImageBitmap", vi.fn(async () => ({ close: vi.fn() })));
    expect(await decodePhoto(new Blob(["x"]), { label: "f", native: false, decode: async () => [] })).toBeNull();
  });
});
