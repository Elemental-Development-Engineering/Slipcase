import { useEffect, useReducer, useRef, useState, type FormEvent } from "react";
import { Camera, FlipHorizontal, Pause, Play, Zap } from "lucide-react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input, Select } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Link } from "react-router";
import { ApiError } from "@/lib/api/client";
import { intake, type MediaHint, type ResolveResult } from "@/lib/api/intake";
import { decodePhoto, loadDecoder, parseTypedCode, useResolveOnce, type ScanResult } from "@/lib/scanner";
import { useCameraScanner } from "./useCameraScanner";
import { IntakePanel, InvalidCodePanel, type Finished } from "./IntakePanel";
import { clearSession, recordItem, setBeep, signalSuccess, updateItem, useScanSession, type RecentItem } from "./session";

/** `id` is a stable per-lookup identity (used as the panel key and to drop stale responses). */
type Resolution =
  | { status: "idle" }
  | { status: "decoding"; id: number }
  | { status: "loading"; id: number; scan: ScanResult }
  | { status: "done"; id: number; scan: ScanResult; result: ResolveResult }
  | { status: "invalid"; id: number; scan: ScanResult; message: string; expected: string | null }
  | { status: "error"; id: number; scan: ScanResult; message: string };

const HINTS: Array<{ value: "" | MediaHint; label: string }> = [
  { value: "", label: "Any" },
  { value: "BOOK", label: "Book" },
  { value: "FILM", label: "Film" },
  { value: "TV_SERIES", label: "TV" },
];

export function ScanPage() {
  const secure = typeof window !== "undefined" && window.isSecureContext;
  const [hint, setHint] = useState<"" | MediaHint>("");
  const hintRef = useRef(hint);
  useEffect(() => {
    hintRef.current = hint;
  }, [hint]);
  const [resolution, setResolutionState] = useReducer((_: Resolution, next: Resolution) => next, { status: "idle" });
  // Mirrors `resolution` synchronously so event handlers and camera frames see the latest value.
  const resolutionRef = useRef<Resolution>({ status: "idle" });
  const lookupSeq = useRef(0);
  const holdCamera = useRef<() => void>(() => {});
  function setResolution(next: Resolution) {
    resolutionRef.current = next;
    setResolutionState(next);
  }
  const [notice, setNotice] = useState<string | null>(null);
  const [typed, setTyped] = useState("");
  const [typedError, setTypedError] = useState<string | null>(null);
  const [showTyped, setShowTyped] = useState(!secure);
  const busyPhoto = resolution.status === "decoding";
  const photoInput = useRef<HTMLInputElement>(null);
  const resolveOnce = useResolveOnce<ResolveResult>();

  /**
   * Single entry point: camera, photo and typed results all land here. One input owns the current
   * item: while a confirmation is open (or a camera read would interrupt anything but "idle") new
   * input is ignored, so a late camera read can never unmount a half-filled form. Explicit typed or
   * photo input may replace a lookup that is still loading or has failed; the latest lookup wins.
   */
  function onResult(scan: ScanResult) {
    const status = resolutionRef.current.status;
    // An invalid code has no form to lose, so a corrected typed/photo code may replace it (R2-07).
    const replaceable =
      scan.source !== "camera" && (status === "loading" || status === "error" || status === "invalid");
    if (status !== "idle" && !replaceable) {
      if (scan.source !== "camera") setNotice("Finish or skip the current item before looking up another code.");
      return;
    }
    setNotice(null);
    if (scan.source !== "camera") holdCamera.current(); // the camera stays quiet until scanNext
    const id = ++lookupSeq.current;
    const stale = () => lookupSeq.current !== id;
    setResolution({ status: "loading", id, scan });
    const media_hint = hintRef.current || null;
    const key = `${scan.raw_code}|${scan.symbology ?? ""}|${scan.addon ?? ""}|${media_hint ?? ""}`;
    resolveOnce(key, () => intake.resolve({ raw_code: scan.raw_code, symbology: scan.symbology, addon: scan.addon, media_hint })).then(
      (result) => {
        if (!stale()) setResolution({ status: "done", id, scan, result });
      },
      (e: unknown) => {
        if (stale()) return;
        if (e instanceof ApiError && e.code === "INVALID_IDENTIFIER") {
          const d = e.details["expected_check_digit"];
          return setResolution({ status: "invalid", id, scan, message: e.message, expected: typeof d === "string" ? d : null });
        }
        setResolution({
          status: "error",
          id,
          scan,
          message: e instanceof ApiError ? e.message : "Could not reach the server. Try the code again.",
        });
      },
    );
  }

  const { videoRef, state: cam, actions: camera } = useCameraScanner(secure, onResult);
  useEffect(() => {
    holdCamera.current = camera.holdScanning;
  }, [camera]);

  const session = useScanSession();
  const [toast, setToast] = useState<string | null>(null);
  const toastTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => {
    const invalidateLookup = () => { lookupSeq.current++; };
    return () => {
      invalidateLookup();
      if (toastTimer.current) clearTimeout(toastTimer.current);
    };
  }, []);

  function scanNext() {
    setNotice(null);
    lookupSeq.current++; // anything still in flight is stale
    setResolution({ status: "idle" });
    camera.continueScanning();
  }

  /** An item is finished (added, skipped or saved for later): record it and re-arm the camera. */
  function finish(scan: ScanResult, f: Finished) {
    recordItem({ code: scan.raw_code, ...f });
    if (f.outcome === "added" || f.outcome === "copy") {
      signalSuccess(session.beep);
      setToast(`${f.outcome === "copy" ? "Copy added" : "Added"}: ${f.title ?? scan.raw_code}`);
      if (toastTimer.current) clearTimeout(toastTimer.current);
      toastTimer.current = setTimeout(() => setToast(null), 3000);
    }
    scanNext();
  }

  async function onPhoto(file: File | undefined) {
    if (!file) return;
    if (resolutionRef.current.status === "done" || resolutionRef.current.status === "decoding") {
      setNotice("Finish or skip the current item before looking up another code.");
      return;
    }
    const id = ++lookupSeq.current;
    camera.holdScanning();
    setResolution({ status: "decoding", id });
    setNotice(null);
    try {
      const scan = await decodePhoto(file, await loadDecoder());
      if (lookupSeq.current !== id) return;
      setResolution({ status: "idle" });
      if (scan) onResult(scan);
      else setNotice("No barcode was found in that photo. Retake it closer, in better light, or type the code.");
    } catch {
      if (lookupSeq.current === id) setNotice("That image could not be read. Try another photo or type the code.");
    } finally {
      if (lookupSeq.current === id) {
        setResolution({ status: "idle" });
        camera.continueScanning();
      }
      if (photoInput.current) photoInput.current.value = ""; // the image is discarded
    }
  }

  function onTypedSubmit(e: FormEvent) {
    e.preventDefault();
    const parsed = parseTypedCode(typed);
    if (!parsed.ok) return setTypedError(parsed.error);
    setTypedError(null);
    onResult(parsed.result);
  }

  const cameraFailed = secure && cam.status === "error";

  return (
    <div className="mx-auto flex max-w-xl flex-col gap-4">
      <h1 className="font-serif text-2xl">Scan</h1>

      {!secure && (
        <Alert className="flex flex-col gap-3">
          <p>
            Live scanning needs a secure (HTTPS) connection, and this page was loaded over plain HTTP. Take a photo of the barcode or
            type the code. To enable the live camera, set up HTTPS with Tailscale Serve or a reverse proxy.
          </p>
          {/* A block link of its own: inline, its 44px phone tap height would spread the sentence's lines apart. */}
          <Link className="inline-flex min-h-11 items-center self-start underline" to="/help/https">
            HTTPS setup guide
          </Link>
        </Alert>
      )}
      {cameraFailed && cam.error && <Alert variant="danger">{cam.error.message}</Alert>}
      {notice && <Alert variant="warning">{notice}</Alert>}

      {secure && !cameraFailed && (
        <div className="relative aspect-[4/3] w-full overflow-hidden rounded-lg bg-black" data-testid="viewfinder">
          <video ref={videoRef} className="size-full object-cover" playsInline muted aria-label="Camera preview" />
          <div aria-hidden className="pointer-events-none absolute inset-0 flex items-center justify-center">
            <div className="h-1/3 w-4/5 rounded-md border-2 border-white/80 shadow-[0_0_0_9999px_rgba(0,0,0,0.35)]" />
          </div>
          {(cam.status === "opening" || cam.status === "idle") && <p className="absolute inset-x-0 bottom-2 text-center text-sm text-white">Starting camera…</p>}
          {(cam.status === "paused") && <p className="absolute inset-x-0 top-2 text-center text-sm text-white">Paused</p>}
          <div className="absolute inset-x-0 bottom-2 flex justify-center gap-2">
            <Button variant="outline" size="sm" onClick={camera.togglePause} disabled={cam.status !== "live" && cam.status !== "paused"}>
              {(cam.status === "paused") ? <Play className="size-4" aria-hidden /> : <Pause className="size-4" aria-hidden />}
              {(cam.status === "paused") ? "Resume" : "Pause"}
            </Button>
            {cam.torchSupported && (
              <Button variant="outline" size="sm" onClick={camera.toggleTorch} aria-pressed={cam.torchOn}>
                <Zap className="size-4" aria-hidden /> Torch
              </Button>
            )}
            {cam.canSwitch && (
              <Button variant="outline" size="sm" onClick={camera.switchCamera}>
                <FlipHorizontal className="size-4" aria-hidden /> Switch camera
              </Button>
            )}
          </div>
        </div>
      )}

      <div className="flex flex-wrap items-end gap-2">
        <div className="flex flex-col gap-1">
          <Label htmlFor="media-hint">Looking for</Label>
          <Select id="media-hint" value={hint} onChange={(e) => setHint(e.target.value as "" | MediaHint)}>
            {HINTS.map((h) => (
              <option key={h.value} value={h.value}>
                {h.label}
              </option>
            ))}
          </Select>
        </div>
        <Button variant="outline" onClick={() => photoInput.current?.click()} disabled={busyPhoto}>
          <Camera className="size-4" aria-hidden /> {busyPhoto ? "Reading photo…" : "Take or upload barcode photo"}
        </Button>
        <input
          ref={photoInput}
          type="file"
          accept="image/*"
          capture="environment"
          className="hidden"
          aria-label="Barcode photo"
          onChange={(e) => void onPhoto(e.target.files?.[0])}
        />
        {secure && !showTyped && (
          <Button variant="outline" onClick={() => setShowTyped(true)}>
            Enter code
          </Button>
        )}
      </div>

      {(showTyped || !secure || cameraFailed) && (
        <form onSubmit={onTypedSubmit} className="flex flex-col gap-2" noValidate>
          <Label htmlFor="typed-code">Enter code</Label>
          <div className="flex gap-2">
            <Input
              id="typed-code"
              autoComplete="off"
              placeholder="978-0-00-000000-0"
              value={typed}
              aria-invalid={typedError ? true : undefined}
              onChange={(e) => setTyped(e.target.value)}
            />
            <Button type="submit">Look up</Button>
          </div>
          {typedError && <p className="text-sm text-danger">{typedError}</p>}
        </form>
      )}

      <p className="text-sm" aria-live="polite">
        Added this session: <strong data-testid="added-count">{session.addedCount}</strong>
      </p>
      {toast && (
        <Alert data-testid="toast" className="border-emerald-600">
          {toast}
        </Alert>
      )}

      <section aria-label="Result" aria-live="polite" className="rounded-lg border bg-card p-4">
        {resolution.status === "idle" && <p className="text-sm text-muted-foreground">Point the camera at a barcode, or enter a code. The result appears here.</p>}
        {resolution.status === "loading" && <p className="text-sm">Looking up {resolution.scan.raw_code}…</p>}
        {resolution.status === "error" && (
          <div className="flex flex-col gap-2">
            <p className="text-sm text-danger">{resolution.message}</p>
            <Button variant="outline" onClick={scanNext}>
              Scan next
            </Button>
          </div>
        )}
        {resolution.status === "invalid" && (
          <InvalidCodePanel
            key={resolution.id}
            scan={resolution.scan}
            hint={hint || null}
            message={resolution.message}
            expected={resolution.expected}
            onRescan={scanNext}
            onFinished={(f) => finish(resolution.scan, f)}
          />
        )}
        {resolution.status === "done" && (
          <IntakePanel
            key={resolution.id}
            scan={resolution.scan}
            hint={hint || null}
            result={resolution.result}
            onRescan={scanNext}
            onFinished={(f) => finish(resolution.scan, f)}
          />
        )}
      </section>

      <RecentList items={session.items} beep={session.beep} />
    </div>
  );
}

const OUTCOME_LABEL: Record<RecentItem["outcome"], string> = {
  added: "Added",
  copy: "Copy added",
  skipped: "Skipped",
  pending: "Not confirmed",
  failed: "Failed",
};

function RecentList({ items, beep }: { items: RecentItem[]; beep: boolean }) {
  type Retry = { status: "idle" } | { status: "sending"; id: string };
  const [attempt, dispatch] = useReducer((_: Retry, next: Retry) => next, { status: "idle" });

  async function retry(item: RecentItem) {
    if (item.outcome !== "pending" && item.outcome !== "failed") return;
    if (attempt.status === "sending") return;
    dispatch({ status: "sending", id: item.id });
    try {
      const res = await intake.commit(item.retry.body, { "Idempotency-Key": item.retry.key });
      updateItem(item.id, { title: item.title, outcome: res.created.release ? "added" : "copy", link: `/releases/${res.release.id}`, detail: "" });
      signalSuccess(beep);
    } catch (e) {
      if (e instanceof ApiError) updateItem(item.id, { ...item, outcome: "failed", detail: e.message });
      else updateItem(item.id, { ...item, outcome: "pending", detail: "Still no response from the server. Retry again." });
    } finally {
      dispatch({ status: "idle" });
    }
  }

  if (items.length === 0) return null;
  return (
    <section aria-label="Recent results" className="flex flex-col gap-2">
      <div className="flex items-center justify-between">
        <h2 className="text-base font-semibold">Recent</h2>
        <div className="flex items-center gap-3">
          <label className="flex items-center gap-1 text-sm">
            <input type="checkbox" checked={beep} onChange={(e) => setBeep(e.target.checked)} /> Beep
          </label>
          <Button type="button" variant="ghost" size="sm" onClick={clearSession}>
            Clear list
          </Button>
        </div>
      </div>
      <ul className="flex flex-col gap-1" data-testid="recent-list">
        {items.map((i) => (
          <li key={i.id} className="flex flex-wrap items-center justify-between gap-2 rounded-md border px-3 py-2 text-sm">
            <div>
              <p>
                <code>{i.code}</code> {i.title ? <span>{i.title}</span> : null}
              </p>
              <p className="text-muted-foreground" data-outcome={i.outcome}>
                {OUTCOME_LABEL[i.outcome]}
                {i.detail ? `: ${i.detail}` : ""}
              </p>
            </div>
            <div className="flex gap-2">
              {(i.outcome === "added" || i.outcome === "copy") && i.link && (
                <Button asChild variant="outline" size="sm">
                  <Link to={i.link}>Open</Link>
                </Button>
              )}
              {(i.outcome === "added" || i.outcome === "copy") && i.titleLink && (
                <Button asChild variant="outline" size="sm">
                  <Link to={i.titleLink}>Open title</Link>
                </Button>
              )}
              {(i.outcome === "pending" || i.outcome === "failed") && i.retry && (
                <Button type="button" size="sm" disabled={attempt.status === "sending"} onClick={() => void retry(i)}>
                  {attempt.status === "sending" && attempt.id === i.id ? "Retrying…" : "Retry"}
                </Button>
              )}
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}
