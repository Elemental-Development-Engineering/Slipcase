import { useEffect, useReducer, useRef, useState, type FormEvent, type RefObject } from "react";
import { Camera, FlipHorizontal, History, Pause, Play, Zap } from "lucide-react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input, Select } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Sheet } from "@/components/ui/sheet";
import { Link } from "react-router";
import { ApiError } from "@/lib/api/client";
import { intake, type MediaHint, type ResolveResult } from "@/lib/api/intake";
import { decodePhoto, loadDecoder, parseTypedCode, useResolveOnce, type ScanResult } from "@/lib/scanner";
import { useCameraScanner } from "./useCameraScanner";
import { IntakePanel, InvalidCodePanel, type DismissConfirmation, type Finished } from "./IntakePanel";
import { clearSession, recordItem, setBeep, signalSuccess, updateItem, useScanSession, type RecentItem } from "./session";

/** `id` is a stable per-lookup identity (used as the panel key and to drop stale responses). */
type Resolution =
  | { status: "idle" }
  | { status: "decoding"; id: number }
  | { status: "loading"; id: number; scan: ScanResult }
  | { status: "done"; id: number; scan: ScanResult; result: ResolveResult }
  | { status: "invalid"; id: number; scan: ScanResult; message: string; expected: string | null }
  | { status: "error"; id: number; scan: ScanResult; message: string };

function resolutionReducer(current: Resolution, next: Resolution): Resolution {
  switch (next.status) {
    case "done":
    case "invalid":
    case "error":
      return current.status === "loading" && current.id === next.id ? next : current;
    default:
      return next;
  }
}

type ScanPanelOverlay = { kind: "closed" } | { kind: "recent" };
type ScanPanelOverlayAction = { type: "open-recent" } | { type: "close" };

function overlayReducer(_: ScanPanelOverlay, action: ScanPanelOverlayAction): ScanPanelOverlay {
  return action.type === "open-recent" ? { kind: "recent" } : { kind: "closed" };
}

type TypedEntry =
  | { kind: "closed"; code: string }
  | { kind: "editing"; code: string }
  | { kind: "invalid"; code: string; message: string };

type TypedEntryAction =
  | { type: "toggle" }
  | { type: "edit"; code: string }
  | { type: "invalid"; message: string }
  | { type: "clear-error" };

function typedEntryReducer(state: TypedEntry, action: TypedEntryAction): TypedEntry {
  switch (action.type) {
    case "toggle":
      return { kind: state.kind === "closed" ? "editing" : "closed", code: state.code };
    case "edit":
      return { kind: "editing", code: action.code };
    case "invalid":
      return { kind: "invalid", code: state.code, message: action.message };
    case "clear-error":
      return state.kind === "invalid" ? { kind: "editing", code: state.code } : state;
  }
}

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
  const [resolution, setResolutionState] = useReducer(resolutionReducer, { status: "idle" });
  // Mirrors `resolution` synchronously so event handlers and camera frames see the latest value.
  const resolutionRef = useRef<Resolution>({ status: "idle" });
  const lookupSeq = useRef(0);
  const holdCamera = useRef<() => void>(() => {});
  function setResolution(next: Resolution) {
    resolutionRef.current = resolutionReducer(resolutionRef.current, next);
    setResolutionState(next);
  }
  const [notice, setNotice] = useState<string | null>(null);
  const [typed, dispatchTyped] = useReducer(typedEntryReducer, { kind: "closed", code: "" });
  const [overlay, dispatchOverlay] = useReducer(overlayReducer, { kind: "closed" });
  const busyPhoto = resolution.status === "decoding";
  const photoInput = useRef<HTMLInputElement>(null);
  const recentTrigger = useRef<HTMLButtonElement>(null);
  const scanHeading = useRef<HTMLHeadingElement>(null);
  const dismissConfirmation = useRef<DismissConfirmation>(null);
  const resolveOnce = useResolveOnce<ResolveResult>();

  /**
   * Single entry point: camera, photo and typed results all land here. One input owns the current
   * item: while a confirmation is open (or a camera read would interrupt anything but "idle") new
   * input is ignored, so a late camera read can never unmount a half-filled form. Explicit typed or
   * photo input may replace a lookup that is still loading or has failed; the latest lookup wins.
   */
  function onResult(scan: ScanResult) {
    if (overlay.kind === "recent") return;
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

  function notify(message: string) {
    setToast(message);
    if (toastTimer.current) clearTimeout(toastTimer.current);
    toastTimer.current = setTimeout(() => setToast(null), 3000);
  }

  function closeIntake() {
    if (dismissConfirmation.current && !dismissConfirmation.current()) return;
    scanNext();
    notify("Ready to scan");
  }

  /** An item is finished (added, skipped or saved for later): record it and re-arm the camera. */
  function finish(scan: ScanResult, f: Finished) {
    recordItem({ code: scan.raw_code, ...f });
    if (f.outcome === "added" || f.outcome === "copy") {
      signalSuccess(session.beep);
      notify(`${f.outcome === "copy" ? "Copy added" : "Added"}: ${f.title ?? scan.raw_code}`);
    } else if (f.outcome === "skipped") {
      notify(`Skipped: ${f.title ?? scan.raw_code}`);
    } else if (f.outcome === "pending") {
      notify("Saved for later. Retry from Recent.");
    }
    scanNext();
  }

  function openRecent() {
    if (resolutionRef.current.status !== "idle") return;
    camera.holdScanning();
    dispatchOverlay({ type: "open-recent" });
  }

  function closeRecent() {
    dispatchOverlay({ type: "close" });
    camera.continueScanning();
  }

  async function onPhoto(file: File | undefined) {
    if (!file) return;
    if (overlay.kind === "recent" || dismissConfirmation.current || resolutionRef.current.status === "done" || resolutionRef.current.status === "decoding") {
      setNotice("Finish or skip the current item before looking up another code.");
      if (photoInput.current) photoInput.current.value = "";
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
    const parsed = parseTypedCode(typed.code);
    if (!parsed.ok) return dispatchTyped({ type: "invalid", message: parsed.error });
    dispatchTyped({ type: "clear-error" });
    onResult(parsed.result);
  }

  const cameraFailed = secure && cam.status === "error";
  const live = secure && !cameraFailed;
  const showTyped = typed.kind !== "closed";
  const intakeOpen = resolution.status !== "idle" && resolution.status !== "decoding";
  const replaceable = resolution.status === "loading" || resolution.status === "error";
  const recentOpen = overlay.kind === "recent";
  const paused = cam.status === "paused";
  const cameraStatus = paused ? "Paused" : cam.status === "opening" || cam.status === "idle" ? "Starting camera…" : null;

  const hintSelect = (
    <Select id="media-hint" value={hint} onChange={(e) => setHint(e.target.value as "" | MediaHint)}>
      {HINTS.map((h) => <option key={h.value} value={h.value}>{h.label}</option>)}
    </Select>
  );
  const photoLabel = busyPhoto ? "Reading photo…" : "Take or upload barcode photo";
  const photoButton = (compact = false) => (
    <Button
      type="button"
      variant="outline"
      title={photoLabel}
      className={compact ? "shrink-0 px-0 sm:px-3" : "h-auto min-w-0 whitespace-normal"}
      onClick={() => photoInput.current?.click()}
      disabled={busyPhoto}
    >
      <Camera className="size-4 shrink-0" aria-hidden />
      {compact ? (
        <>
          <span className="sr-only sm:hidden">{photoLabel}</span>
          <span className="hidden sm:inline">{busyPhoto ? "Reading…" : "Photo"}</span>
        </>
      ) : photoLabel}
    </Button>
  );
  const typedForm = (
    <form onSubmit={onTypedSubmit} className="flex min-w-0 flex-col gap-1" noValidate>
      <Label htmlFor="typed-code">Enter code</Label>
      <div className="flex min-w-0 gap-2">
        <Input
          id="typed-code"
          autoComplete="off"
          placeholder="978-0-00-000000-0"
          value={typed.code}
          aria-invalid={typed.kind === "invalid" || undefined}
          aria-describedby={typed.kind === "invalid" ? "typed-code-error" : undefined}
          onChange={(e) => dispatchTyped({ type: "edit", code: e.target.value })}
        />
        <Button type="submit" className="shrink-0">Look up</Button>
      </div>
      {typed.kind === "invalid" && <p id="typed-code-error" className="text-sm text-danger">{typed.message}</p>}
    </form>
  );
  const replacement = (
    <div className="flex flex-col gap-2 border-t pt-3">
      {typedForm}
      <div>{photoButton()}</div>
    </div>
  );
  const addedCount = <strong data-testid="added-count">{session.addedCount}</strong>;
  const recentButton = (
    <Button
      ref={recentTrigger}
      type="button"
      variant="outline"
      className="shrink-0 gap-1 rounded-full px-3"
      aria-haspopup="dialog"
      aria-expanded={recentOpen}
      disabled={busyPhoto}
      onClick={openRecent}
    >
      <History className="hidden size-4 sm:block" aria-hidden />
      {!live && session.items.length > 0 ? `Recent (${session.items.length})` : "Recent"}
      {live && session.items.length > 0 && (
        <span className="rounded-full bg-muted px-1.5 text-xs tabular-nums">{session.items.length}</span>
      )}
    </Button>
  );

  return (
    <div className="mx-auto max-w-xl">
      <div className="flex min-w-0 flex-col gap-3" inert={intakeOpen || recentOpen} aria-hidden={intakeOpen || recentOpen || undefined}>
        <h1 ref={scanHeading} tabIndex={-1} className="font-serif text-2xl">Scan</h1>
        {!secure && (
          <Alert className="flex flex-col gap-2">
            <p>Live scanning needs a secure (HTTPS) connection. On plain HTTP, take a barcode photo or enter the code.</p>
            <Link className="flex min-h-11 min-w-11 items-center self-start underline" to="/help/https">
              HTTPS setup guide
            </Link>
          </Alert>
        )}
        {cameraFailed && <Alert variant="danger">{cam.error.message}</Alert>}

        {live ? (
          <div
            className="relative isolate h-[min(56dvh,26rem)] w-full overflow-hidden rounded-2xl border border-white/15 bg-neutral-950 sm:aspect-[4/3] sm:h-auto"
            data-testid="viewfinder"
          >
            <video ref={videoRef} className="absolute inset-0 size-full object-cover" playsInline muted aria-label="Camera preview" />
            <div aria-hidden className="pointer-events-none absolute inset-0 flex items-center justify-center">
              <div className="h-1/3 w-4/5 rounded-xl border-2 border-white/80 shadow-[0_0_0_9999px_rgba(0,0,0,0.35)]" />
            </div>

            <div className="absolute inset-x-2 top-2 flex items-center gap-1 rounded-xl bg-card/95 p-1 shadow-md sm:inset-x-3 sm:top-3 sm:gap-2">
              <div className="flex min-w-0 flex-1 flex-col gap-1 sm:flex-row sm:items-center sm:gap-2">
                <Label htmlFor="media-hint" className="pl-1 text-xs sm:shrink-0 sm:pl-2 sm:text-sm">Looking for</Label>
                {hintSelect}
              </div>
              {cam.torchSupported && (
                <Button type="button" variant="ghost" className="shrink-0 p-0" onClick={camera.toggleTorch} aria-label="Torch" title="Torch" aria-pressed={cam.torchOn}>
                  <Zap className="size-5" aria-hidden />
                </Button>
              )}
              {cam.canSwitch && (
                <Button type="button" variant="ghost" className="shrink-0 p-0" onClick={camera.switchCamera} aria-label="Switch camera" title="Switch camera">
                  <FlipHorizontal className="size-5" aria-hidden />
                </Button>
              )}
              <Button
                type="button"
                variant="ghost"
                className="shrink-0 p-0 sm:px-3"
                aria-label={paused ? "Resume" : "Pause"}
                title={paused ? "Resume" : "Pause"}
                onClick={camera.togglePause}
                disabled={cam.status !== "live" && !paused}
              >
                {paused ? <Play className="size-5" aria-hidden /> : <Pause className="size-5" aria-hidden />}
                <span className="hidden sm:inline">{paused ? "Resume" : "Pause"}</span>
              </Button>
            </div>

            {cameraStatus && (
              <p role="status" className="absolute top-[5.5rem] left-1/2 sm:top-[4.5rem] -translate-x-1/2 whitespace-nowrap rounded-full bg-neutral-950/90 px-3 py-1 text-sm text-white">
                {cameraStatus}
              </p>
            )}

            <div className="absolute inset-x-2 bottom-2 flex flex-col gap-2 sm:inset-x-3 sm:bottom-3">
              {!intakeOpen && showTyped && (
                <div className="rounded-xl bg-card p-2 shadow-md" id="scan-typed-entry">{typedForm}</div>
              )}
              <p className="self-end rounded-full bg-neutral-950/90 px-2 py-1 text-xs text-white" aria-live="polite">{addedCount} added</p>
              <div className="flex items-center justify-between gap-1 rounded-xl bg-card/95 p-1 shadow-md sm:p-2">
                {photoButton(true)}
                <Button
                  type="button"
                  variant="ghost"
                  className="px-2 sm:px-3"
                  aria-expanded={showTyped}
                  aria-controls={showTyped && !intakeOpen ? "scan-typed-entry" : undefined}
                  onClick={() => dispatchTyped({ type: "toggle" })}
                >
                  Enter code
                </Button>
                {recentButton}
              </div>
            </div>
          </div>
        ) : (
          <>
            <div className="flex min-w-0 flex-col gap-3 rounded-xl border bg-card p-3">
              <div className="grid min-w-0 grid-cols-[minmax(5.5rem,1fr)_minmax(0,2fr)] items-end gap-2">
                <div className="flex min-w-0 flex-col gap-1">
                  <Label htmlFor="media-hint">Looking for</Label>
                  {hintSelect}
                </div>
                {photoButton()}
              </div>
              {!intakeOpen && typedForm}
            </div>
            <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
              <p aria-live="polite">Added this session: {addedCount}</p>
              {session.items.length > 0 && recentButton}
            </div>
          </>
        )}
        {notice && <Alert variant="warning">{notice}</Alert>}
      </div>

      <input
        ref={photoInput}
        type="file"
        accept="image/*"
        capture="environment"
        className="hidden"
        aria-label="Barcode photo"
        onChange={(e) => void onPhoto(e.target.files?.[0])}
      />
      {toast && (
        <Alert data-testid="toast" className="pointer-events-none fixed inset-x-4 bottom-[calc(4.5rem+env(safe-area-inset-bottom))] z-30 mx-auto max-w-xl border-emerald-600 shadow-md md:bottom-4">
          {toast}
        </Alert>
      )}

      <Sheet
        open={intakeOpen}
        onClose={closeIntake}
        title={resolution.status === "loading" ? "Barcode lookup" : "Scan result"}
        fallbackFocus={scanHeading}
      >
        <div className="flex min-w-0 flex-col gap-3 wrap-anywhere">
          {resolution.status === "loading" && <p role="status" className="text-sm">Looking up {resolution.scan.raw_code}…</p>}
          {resolution.status === "error" && (
            <div className="flex flex-col gap-2">
              <p className="text-sm text-danger">{resolution.message}</p>
              <Button type="button" variant="outline" className="self-start" onClick={scanNext}>Scan next</Button>
            </div>
          )}
          {resolution.status === "invalid" && (
            <InvalidCodePanel
              key={resolution.id}
              scan={resolution.scan}
              hint={hint || null}
              message={resolution.message}
              expected={resolution.expected}
              dismissRef={dismissConfirmation}
              onRescan={scanNext}
              onFinished={(f) => finish(resolution.scan, f)}
              replacement={replacement}
            />
          )}
          {resolution.status === "done" && (
            <IntakePanel
              key={resolution.id}
              scan={resolution.scan}
              hint={hint || null}
              result={resolution.result}
              dismissRef={dismissConfirmation}
              onRescan={scanNext}
              onFinished={(f) => finish(resolution.scan, f)}
            />
          )}
          {replaceable && replacement}
        </div>
      </Sheet>

      <RecentScans
        items={session.items}
        beep={session.beep}
        open={recentOpen}
        onClose={closeRecent}
        fallbackFocus={recentTrigger}
        onSuccess={(title) => notify(`Copy saved: ${title}`)}
      />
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

function RecentScans({ items, beep, open, onClose, fallbackFocus, onSuccess }: {
  items: RecentItem[];
  beep: boolean;
  open: boolean;
  onClose: () => void;
  fallbackFocus: RefObject<HTMLElement | null>;
  onSuccess: (title: string) => void;
}) {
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
      onSuccess(item.title ?? item.code);
    } catch (e) {
      if (e instanceof ApiError) updateItem(item.id, { ...item, outcome: "failed", detail: e.message });
      else updateItem(item.id, { ...item, outcome: "pending", detail: "Still no response from the server. Retry again." });
    } finally {
      dispatch({ status: "idle" });
    }
  }

  return (
    <Sheet open={open} onClose={onClose} fallbackFocus={fallbackFocus} title="Recent scans">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <label className="flex min-h-11 min-w-11 items-center gap-2 text-sm">
          <input type="checkbox" className="size-5" checked={beep} onChange={(e) => setBeep(e.target.checked)} /> Beep
        </label>
        <Button type="button" variant="ghost" size="sm" disabled={items.length === 0 || attempt.status === "sending"} onClick={clearSession}>
          Clear list
        </Button>
      </div>
      {items.length === 0 && <p className="mb-2 text-sm text-muted-foreground">No scans yet.</p>}
      <ul className="flex flex-col gap-2" data-testid="recent-list">
        {items.map((i) => (
          <li key={i.id} className="flex flex-wrap items-center justify-between gap-2 rounded-md border px-3 py-2 text-sm">
            <div className="min-w-0 wrap-anywhere">
              <p>
                <code>{i.code}</code> {i.title ? <span>{i.title}</span> : null}
              </p>
              <p className="text-muted-foreground" data-outcome={i.outcome}>
                {OUTCOME_LABEL[i.outcome]}
                {i.detail ? `: ${i.detail}` : ""}
              </p>
            </div>
            <div className="flex flex-wrap gap-2">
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
    </Sheet>
  );
}
