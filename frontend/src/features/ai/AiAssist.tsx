import { useEffect, useReducer, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Camera } from "lucide-react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Select, Textarea } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError, NETWORK_ERROR_MESSAGE, SubmissionKey, type Warning } from "@/lib/api/client";
import { ai, type AiAnalysis, type AiAnalysisCreate, type AiAnalysisResponse, type AiImageKind, type AiStatus } from "@/lib/api/ai";
import { describeImageError } from "@/lib/api/images";
import type { WorkType } from "@/lib/api/types";
import { WORK_TYPES } from "@/lib/labels";
import { PLAIN_HTTP_WARNING, UNUSABLE_REASONS, failureMessage } from "./ai-model";
import { useAiStatus } from "./useAiStatus";

/** Poll schedule for a running analysis (ms). Mutable for tests. */
export const AI_POLL = { interval: 1000, maxMs: 5 * 60_000 };

/**
 * What the person is sending: a photo already uploaded to an item, a description they type, or a photo
 * of a new item taken or picked just now (sent with the request; kept only if they choose to, I19).
 */
export type AiSource = { kind: "image"; imageId: string; label: string } | { kind: "text" } | { kind: "photo"; file: File };

export const IMAGE_KINDS: { value: AiImageKind; label: string }[] = [
  { value: "COVER", label: "Front cover" },
  { value: "BACK", label: "Back" },
  { value: "SPINE", label: "Spine" },
];

/** True when this server lets a person send a new photo to the AI model. */
export const photoAllowed = (status: AiStatus | undefined): boolean => status?.enabled === true && status.usable && status.image_transfer === "confirm";

/**
 * "Use a photo": the phone camera (or a file picker on a computer). Shown only while the server allows
 * photos to go to the AI model; nothing is sent until the person confirms the notice.
 */
export function AiPhotoButton({ onFile, label = "Use a photo" }: { onFile: (file: File) => void; label?: string }) {
  const input = useRef<HTMLInputElement>(null);
  return (
    <>
      <Button type="button" variant="outline" onClick={() => input.current?.click()}>
        <Camera className="size-4" aria-hidden /> {label}
      </Button>
      {/* Visually hidden, driven by the button (a hidden input is not keyboard-reachable on its own). */}
      <input
        ref={input}
        type="file"
        accept="image/*"
        capture="environment"
        className="sr-only"
        tabIndex={-1}
        aria-hidden
        data-testid="ai-photo-input"
        onChange={(e) => {
          const file = e.target.files?.[0];
          e.target.value = "";
          if (file) onFile(file);
        }}
      />
    </>
  );
}

function PhotoPreview({ file }: { file: File }) {
  const [src, setSrc] = useState<string | null>(null);
  useEffect(() => {
    if (typeof URL.createObjectURL !== "function") return;
    const url = URL.createObjectURL(file);
    let live = true;
    // Set after this render pass (the URL is created and revoked by this effect alone).
    void Promise.resolve().then(() => live && setSrc(url));
    return () => {
      live = false;
      URL.revokeObjectURL(url);
    };
  }, [file]);
  return (
    <div className="flex items-center gap-3 text-sm" data-testid="ai-photo-preview">
      {src && <img src={src} alt="The photo you chose" className="size-20 rounded-md border object-cover" />}
      <p className="min-w-0 break-words">
        {file.name} ({Math.max(1, Math.round(file.size / 1024))} KB)
      </p>
    </div>
  );
}

type Phase =
  | { type: "editing" | "sending" }
  | { type: "send_error"; message: string }
  | { type: "running"; id: string; warnings: Warning[] }
  | { type: "failed"; analysis: AiAnalysis | null; message: string; warnings: Warning[] }
  | { type: "done"; analysis: AiAnalysis; warnings: Warning[] };

function advance(current: Phase, next: Phase) {
  switch (next.type) {
    case "editing": return current.type === "sending" || current.type === "failed" || current.type === "send_error" ? next : current;
    case "sending": return current.type === "editing" || current.type === "send_error" ? next : current;
    case "send_error":
    case "running": return current.type === "sending" ? next : current;
    default: return current.type === "running" ? next : current;
  }
}

export function WarningsBlock({ warnings }: { warnings: Warning[] }) {
  if (warnings.length === 0) return null;
  return (
    <Alert variant="warning" data-testid="ai-warnings">
      <ul className="flex flex-col gap-1">
        {warnings.map((w) => (
          <li key={`${w.code}-${w.message}`} data-code={w.code}>
            <strong>{w.code === "AI_PLAIN_HTTP_ENDPOINT" ? "Plain HTTP: " : ""}</strong>
            {w.message}
          </li>
        ))}
      </ul>
    </Alert>
  );
}

/** The outbound notice: shown plainly, before anything is sent (M7-06). */
export function OutboundNotice({ status, what }: { status: AiStatus; what: string }) {
  return (
    <section className="flex flex-col gap-2 rounded-md border bg-muted p-3 text-sm" aria-label="What will be sent" data-testid="ai-notice">
      <p className="font-medium">Before you send</p>
      <p data-testid="ai-notice-text">{status.notice}</p>
      <p>
        Your {what} will be sent to <strong data-testid="ai-endpoint-host">{status.endpoint_host ?? "the configured server"}</strong>
        {status.model ? ` (model ${status.model})` : ""}. Unless that is a model server on your own network, it leaves your homelab.
      </p>
      {status.plain_http && (
        <Alert variant="warning" data-testid="ai-plain-http" data-code="AI_PLAIN_HTTP_ENDPOINT">
          <strong>Plain HTTP: </strong>
          {PLAIN_HTTP_WARNING}
        </Alert>
      )}
    </section>
  );
}

function describeSendError(e: unknown): string {
  if (!(e instanceof ApiError)) return NETWORK_ERROR_MESSAGE;
  const codes = [e.code, ...e.fieldIssues.map((i) => i.code)];
  // The photo checks of the image upload route (413, 415, an unreadable or huge photo, 429).
  if (e.status === 413 || e.status === 415 || e.status === 429 || codes.includes("image_decode_failed") || codes.includes("image_too_many_pixels")) return describeImageError(e);
  if (codes.includes("image_transfer_disabled")) return "This server does not send photos to the AI model. Describe it in words instead.";
  if (codes.includes("image_too_large_for_ai")) return "That photo is too large to send to the AI model.";
  if (e.code === "AI_UNAVAILABLE") {
    const reason = e.details["reason"];
    return (typeof reason === "string" && UNUSABLE_REASONS[reason]) || "AI assistance is not available right now.";
  }
  if (e.code === "HUMAN_REQUIRED" || e.status === 403) return "Only a signed-in person can ask the AI model, not an agent.";
  return e.hint ? `${e.message} ${e.hint}` : e.message;
}

/**
 * The whole "ask AI" interaction for one photo or description: outbound notice and explicit
 * confirmation, the send, progress with a way to stop waiting, a clear failure with a way to carry on
 * by hand, and finally `renderResult` for the host to show the suggestion. Nothing is sent until the
 * person ticks the box and presses Send; nothing is applied here.
 */
export function AiAssist({
  source,
  workTypeHint,
  onClose,
  renderResult,
}: {
  source: AiSource;
  workTypeHint?: WorkType | undefined;
  /** "Continue manually": leave the flow; the host's form is untouched. */
  onClose: () => void;
  renderResult: (analysis: AiAnalysis) => ReactNode;
}) {
  const { status, enabled, usable } = useAiStatus();
  const [phase, setPhase] = useReducer(advance, { type: "editing" });
  const [ack, setAck] = useState(false);
  const [description, setDescription] = useState("");
  const [hint, setHint] = useState<WorkType | "">(workTypeHint ?? "");
  const [imageKind, setImageKind] = useState<AiImageKind>("COVER");
  const busy = phase.type === "sending";
  const error = phase.type === "send_error" ? phase.message : null;
  const keys = useRef(new SubmissionKey());

  // A photo is only offered while the server allows photo transfer; otherwise this is a description.
  const photoBlocked = source.kind !== "text" && status?.image_transfer === "none";
  const asText = source.kind === "text" || photoBlocked;

  useEffect(() => {
    if (phase.type !== "running") return;
    let stop = false;
    let timer: ReturnType<typeof setTimeout>;
    const began = Date.now();
    const tick = async () => {
      try {
        const a = await ai.get(phase.id);
        if (stop) return;
        if (a.state === "SUCCEEDED") return setPhase({ type: "done", warnings: phase.warnings, analysis: a });
        if (a.state === "FAILED" || a.state === "CANCELLED") {
          return setPhase({ type: "failed", warnings: phase.warnings, analysis: a, message: a.error ? failureMessage(a.error.code) : "The AI analysis was cancelled." });
        }
      } catch (e) {
        if (stop) return;
        if (e instanceof ApiError && (e.status === 404 || e.status === 403)) return setPhase({ type: "failed", warnings: phase.warnings, analysis: null, message: "That analysis can no longer be read." });
        // A lost response: keep polling.
      }
      if (Date.now() - began > AI_POLL.maxMs) {
        return setPhase({ type: "failed", warnings: phase.warnings, analysis: null, message: "The AI model is taking too long, so this screen stopped waiting. Nothing was applied." });
      }
      timer = setTimeout(() => void tick(), AI_POLL.interval);
    };
    timer = setTimeout(() => void tick(), AI_POLL.interval);
    return () => {
      stop = true;
      clearTimeout(timer);
    };
  }, [phase]);

  if (!status || !enabled) return null;
  if (!usable) {
    return (
      <div className="flex flex-col gap-3" data-testid="ai-unusable">
        <Alert variant="warning">{(status.reason && UNUSABLE_REASONS[status.reason]) || "AI assistance is not available right now."}</Alert>
        <Button type="button" variant="outline" className="self-start" onClick={onClose}>
          Continue manually
        </Button>
      </div>
    );
  }

  const body = (): AiAnalysisCreate | null => {
    const base = { send_to_ai: true as const, ...(hint && { work_type: hint }) };
    if (asText) {
      const d = description.trim();
      return d === "" ? null : { ...base, description: d };
    }
    return source.kind === "image" ? { ...base, image_id: source.imageId } : null;
  };
  const sendsPhoto = source.kind === "photo" && !asText;
  const ready = sendsPhoto || body() !== null;

  async function post(): Promise<AiAnalysisResponse | null> {
    if (source.kind === "photo" && !asText) {
      const fields = { image_kind: imageKind, work_type: hint || undefined };
      const f = source.file;
      return ai.analysePhoto(f, fields, keys.current.for({ photo: [f.name, f.size, f.lastModified], ...fields }));
    }
    const b = body();
    return b ? ai.analyse(b, keys.current.for(b)) : null;
  }

  async function send(e: FormEvent) {
    e.preventDefault();
    // The explicit confirmation is the only way to a request: no box, no POST.
    if (!ack || !ready || (phase.type !== "editing" && phase.type !== "send_error")) return;
    setPhase({ type: "sending" });
    try {
      const res = await post();
      if (!res) return setPhase({ type: "editing" });
      keys.current.reset();
      setPhase({ type: "running", id: res.analysis.id, warnings: res.warnings });
    } catch (err) {
      setPhase({ type: "send_error", message: describeSendError(err) });
    }
  }

  if (phase.type === "running") {
    return (
      <div className="flex flex-col gap-3" data-testid="ai-running">
        <WarningsBlock warnings={phase.warnings} />
        <p role="status" className="text-sm">
          Waiting for the AI model to read your {asText ? "description" : "photo"}… This can take up to a minute.
        </p>
        <p className="text-xs text-muted-foreground">Stopping the wait does not undo the send; nothing is applied to your catalog either way.</p>
        <Button
          type="button"
          variant="outline"
          className="self-start"
          onClick={() => {
            keys.current.reset();
            setAck(false);
            setPhase({ type: "failed", warnings: phase.warnings, analysis: null, message: "You stopped waiting. Nothing was applied." });
          }}
        >
          Stop waiting
        </Button>
      </div>
    );
  }

  if (phase.type === "failed") {
    const serverMessage = phase.analysis?.error?.message;
    return (
      <div className="flex flex-col gap-3" data-testid="ai-failed">
        <WarningsBlock warnings={phase.warnings} />
        <Alert variant="danger">
          <p className="font-medium">{phase.message}</p>
          {serverMessage && <p className="mt-1">{serverMessage}</p>}
          <p className="mt-1">Nothing was saved. You can always finish the entry by hand{asText && description ? "; what you typed is kept here if you want to try again" : ""}.</p>
        </Alert>
        <div className="flex flex-wrap gap-2">
          <Button type="button" onClick={onClose}>
            Continue manually
          </Button>
          <Button
            type="button"
            variant="outline"
            onClick={() => {
              setAck(false);
              setPhase({ type: "editing" });
            }}
          >
            Try again
          </Button>
        </div>
      </div>
    );
  }

  if (phase.type === "done") {
    return (
      <div className="flex flex-col gap-3" data-testid="ai-done">
        <WarningsBlock warnings={phase.warnings} />
        {renderResult(phase.analysis)}
      </div>
    );
  }

  const what = asText ? "text" : "photo";
  return (
    <form onChangeCapture={() => { if (phase.type === "send_error") setPhase({ type: "editing" }); }} onSubmit={(e) => void send(e)} className="flex flex-col gap-3" aria-label="Ask AI" data-testid="ai-gate">
      {photoBlocked && (
        <Alert data-testid="ai-no-images">This server does not send photos to an AI model. You can describe the item in words instead.</Alert>
      )}
      {source.kind === "image" && !photoBlocked && <p className="text-sm">The {source.label} will be read by the AI model to suggest details. Nothing is saved until you accept it.</p>}
      {sendsPhoto && source.kind === "photo" && (
        <>
          <PhotoPreview file={source.file} />
          <p className="text-sm">The AI model reads this photo to suggest details for a new entry. It is not added to your catalog unless you choose to keep it when you save. If you don't keep it, the server deletes it within about a day.</p>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="ai-image-kind">This photo shows</Label>
            <Select disabled={busy} id="ai-image-kind" value={imageKind} onChange={(e) => setImageKind(e.target.value as AiImageKind)}>
              {IMAGE_KINDS.map((k) => (
                <option key={k.value} value={k.value}>
                  {k.label}
                </option>
              ))}
            </Select>
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="ai-photo-type">Kind of item (optional hint)</Label>
            <Select disabled={busy} id="ai-photo-type" value={hint} onChange={(e) => setHint(e.target.value as WorkType | "")}>
              <option value="">Not sure</option>
              {WORK_TYPES.map((t) => (
                <option key={t.value} value={t.value}>
                  {t.label}
                </option>
              ))}
            </Select>
          </div>
        </>
      )}
      <OutboundNotice status={status} what={what} />
      {asText && (
        <>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="ai-description">Describe it</Label>
            <Textarea
              disabled={busy}
              id="ai-description"
              value={description}
              maxLength={2000}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="For example: paperback, green cover, “The Glass Orchard” by Mira Example"
            />
            <p className="text-xs text-muted-foreground">Up to 2000 characters. Only this text is sent, nothing else from your catalog.</p>
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="ai-type">Kind of item (optional hint)</Label>
            <Select disabled={busy} id="ai-type" value={hint} onChange={(e) => setHint(e.target.value as WorkType | "")}>
              <option value="">Not sure</option>
              {WORK_TYPES.map((t) => (
                <option key={t.value} value={t.value}>
                  {t.label}
                </option>
              ))}
            </Select>
          </div>
        </>
      )}
      <label className="flex min-h-11 items-start gap-2 text-sm">
        <input disabled={busy} type="checkbox" className="mt-1 size-5" checked={ack} onChange={(e) => setAck(e.target.checked)} />
        <span>
          I understand, and I want to send this {what} to {status.endpoint_host ?? "the AI server"}
        </span>
      </label>
      {error && <Alert variant="danger">{error}</Alert>}
      <div className="flex flex-wrap gap-2">
        <Button type="submit" disabled={!ack || busy || !ready}>
          {busy ? "Sending…" : "Send to AI"}
        </Button>
        <Button type="button" variant="outline" onClick={onClose}>
          Not now
        </Button>
      </div>
    </form>
  );
}
