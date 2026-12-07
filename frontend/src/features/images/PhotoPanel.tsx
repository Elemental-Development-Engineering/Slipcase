import { queryKeys } from "@/lib/api/query-keys";
import { useFormRequest } from "@/lib/form-request";
import { useEffect, useEffectEvent, useReducer, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, ArrowRight, Camera, ImagePlus, Sparkles, Star, Trash2 } from "lucide-react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/input";
import { ApiError, newUuid } from "@/lib/api/client";
import {
  IMAGE_MAX_BYTES,
  IMAGE_ROLES,
  describeImageError,
  hasVariant,
  images as imageApi,
  uploadImage,
  variantSrc,
  type ImageOwner,
  type ImageRole,
  type ImagesSummary,
  type ImageView,
} from "@/lib/api/images";
import { labelOf } from "@/lib/labels";
import { metadata } from "@/lib/api/metadata";
import { AiAssist } from "@/features/ai/AiAssist";
import { AiExistingReview } from "@/features/ai/AiReview";
import { UNUSABLE_REASONS } from "@/features/ai/ai-model";
import { useAiStatus } from "@/features/ai/useAiStatus";

/** Poll schedule for "variants not ready yet" (ms). Mutable for tests. */
export const PHOTO_POLL = { first: 800, base: 1000, cap: 8000, maxMs: 120_000 };

interface Item {
  view: ImageView;
  /** Local blob preview shown while the 320 variant is still being generated. */
  preview?: string | undefined;
}

/** The owner's detail query (`["work"|"release"|"holding", id]`) that carries `images`. */
const ownerKeys = { WORK: queryKeys.work, RELEASE: queryKeys.release, HOLDING: queryKeys.holding };

interface Upload {
  id: string;
  file: File;
  preview: string | undefined;
  role: ImageRole;
  primary: boolean;
  key: string;
  /**
   * Fixed at the first attempt (the idempotency fingerprint covers every form field): a retry
   * sends exactly the same form, even if sibling uploads changed the photo count meanwhile.
   */
  position: number | null;
  /** The photo this upload replaces (same owner), e.g. one whose preview could not be made. */
  replaces: string | null;
  phase: UploadPhase;
}

type UploadPhase =
  | { status: "queued" }
  | { status: "uploading"; progress: number }
  | { status: "failed_lost" | "failed_retryable" | "failed_maybe_added" | "rejected"; error: string };

type QueueAction =
  | { type: "add"; upload: Upload }
  | { type: "start"; id: string; position: number }
  | { type: "progress"; id: string; progress: number }
  | { type: "fail"; id: string; phase: Extract<UploadPhase, { error: string }> }
  | { type: "retry"; id: string; key: string }
  | { type: "remove"; id: string };

function queueReducer(queue: Upload[], action: QueueAction): Upload[] {
  if (action.type === "add") return [...queue, action.upload];
  if (action.type === "remove") return queue.filter((u) => u.id !== action.id);
  return queue.map((u): Upload => {
    if (u.id !== action.id) return u;
    switch (action.type) {
      case "start":
        return u.phase.status === "queued" ? { ...u, position: action.position, phase: { status: "uploading", progress: 0 } } : u;
      case "progress":
        return u.phase.status === "uploading" ? { ...u, phase: { status: "uploading", progress: action.progress } } : u;
      case "fail":
        return u.phase.status === "uploading" ? { ...u, phase: action.phase } : u;
      case "retry":
        if (u.phase.status !== "failed_retryable" && u.phase.status !== "failed_lost") return u;
        return { ...u, key: u.phase.status === "failed_lost" ? u.key : action.key, phase: { status: "queued" } };
    }
  });
}

type VariantState = { status: "ready" } | { status: "pending" } | { status: "stalled" } | { status: "failed" };

const roleLabel = (r: ImageRole): string => labelOf(IMAGE_ROLES, r);

function makePreview(file: File): string | undefined {
  try {
    return typeof URL.createObjectURL === "function" && file.type.startsWith("image/") && !/hei[cf]/i.test(file.type) ? URL.createObjectURL(file) : undefined;
  } catch {
    return undefined;
  }
}

function Thumb({ item, label, onReady, onOpen, onFailed }: { item: Item; label: string; onReady: (v: ImageView) => void; onOpen: () => void; onFailed: () => void }) {
  const { view } = item;
  const pending = !hasVariant(view, 320);
  const [variant, setVariant] = useReducer((_: VariantState, next: VariantState) => next, { status: pending ? "pending" : "ready" });
  const onReadyRef = useRef(onReady);
  const onFailedRef = useRef(onFailed);
  useEffect(() => {
    onReadyRef.current = onReady;
    onFailedRef.current = onFailed;
  });
  useEffect(() => {
    if (!pending) return;
    let stop = false;
    let attempt = 0;
    let timer: ReturnType<typeof setTimeout>;
    const began = Date.now();
    const fail = () => {
      setVariant({ status: "failed" });
      onFailedRef.current();
    };
    const tick = async () => {
      try {
        const v = await imageApi.get(view.id);
        if (stop) return;
        if (hasVariant(v, 320)) {
          setVariant({ status: "ready" });
          return onReadyRef.current(v);
        }
        // While variants are empty, `variants_job_id` is the latest variants job, so a FAILED one shows.
        const jobId = v.variants_job_id ?? view.variants_job_id;
        if (jobId) {
          try {
            const job = await metadata.getJob(jobId);
            if (stop) return;
            if (job.state === "FAILED" || job.state === "CANCELLED") return fail();
          } catch {
            // The job is readable with catalog:read (contract 11.5) unless it or the image is gone: keep polling the image.
            if (stop) return;
          }
        }
      } catch (e) {
        if (stop) return;
        if (e instanceof ApiError && e.status === 404) return fail();
      }
      if (Date.now() - began > PHOTO_POLL.maxMs) return setVariant({ status: "stalled" });
      timer = setTimeout(() => void tick(), Math.min(PHOTO_POLL.cap, Math.round(PHOTO_POLL.base * 1.5 ** attempt++)));
    };
    timer = setTimeout(() => void tick(), PHOTO_POLL.first);
    return () => {
      stop = true;
      clearTimeout(timer);
    };
  }, [pending, view.id, view.variants_job_id]);

  const alt = `${roleLabel(view.role)} photo`;
  if (pending && variant.status === "stalled") {
    return (
      <div className="relative flex aspect-[2/3] w-full items-center justify-center overflow-hidden rounded-md border bg-muted p-2 text-center text-xs text-muted-foreground" role="status">
        Still preparing the preview — reload later
      </div>
    );
  }
  if (pending && variant.status === "failed") {
    return (
      <div className="relative flex aspect-[2/3] w-full items-center justify-center overflow-hidden rounded-md border bg-muted p-2 text-center text-xs" role="status">
        Preview could not be made
      </div>
    );
  }
  return (
    <button type="button" onClick={onOpen} aria-label={`Open ${label}`} className="relative block aspect-[2/3] w-full overflow-hidden rounded-md border bg-muted">
      {pending ? (
        <>
          {item.preview && <img src={item.preview} alt="" className="size-full object-cover opacity-50" />}
          <span role="status" className="absolute inset-0 flex items-center justify-center p-2 text-center text-xs text-muted-foreground">
            Preparing preview…
          </span>
        </>
      ) : (
        <img src={variantSrc(view, 320)} alt={alt} loading="lazy" className="size-full object-cover" />
      )}
    </button>
  );
}

/**
 * Photos of a Work, Release or Holding (contract 11.6): capture or pick, role, upload with progress,
 * thumbnails (320), lightbox (1200), re-role, main photo, reorder and delete. Works at phone width.
 */
interface PhotoProps { owner: ImageOwner; images: ImagesSummary; canWrite: boolean }

export function PhotoPanel(props: PhotoProps) {
  return <OwnerPhotos key={props.owner.kind + props.owner.id} {...props} />;
}

function OwnerPhotos({ owner, images, canWrite }: PhotoProps) {
  const qc = useQueryClient();
  const [uploads, dispatch] = useReducer(queueReducer, []);
  const [role, setRole] = useState<ImageRole>("COVER");
  const [primary, setPrimary] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  type Modal = { kind: "closed" | "text" } | { kind: "view" | "delete"; id: string } | { kind: "image"; view: ImageView; label: string };
  const [modal, setModal] = useReducer((_: Modal, next: Modal) => next, { kind: "closed" });
  const askAi = modal.kind === "image" || modal.kind === "text" ? modal : null;
  const closeModal = () => setModal({ kind: "closed" });
  const management = useFormRequest();
  const busy = management.busy;
  const aiStatus = useAiStatus();
  /** Views fetched by polling, shown until the owner query catches up. */
  const [fresh, setFresh] = useState<Record<string, ImageView>>({});
  /** Blob previews of photos uploaded in this session, by image id. */
  const [previewOf, setPreviewOf] = useState<Record<string, string>>({});
  const camera = useRef<HTMLInputElement>(null);
  const library = useRef<HTMLInputElement>(null);
  const replacer = useRef<HTMLInputElement>(null);
  const replaceTarget = useRef<ImageView | null>(null);
  /** Photos whose variants job FAILED or was CANCELLED: no preview will come. */
  const [failedJobs, setFailedJobs] = useState<Record<string, string | null>>({});
  const countRef = useRef(0);
  const previews = useRef<string[]>([]);
  const items: Item[] = images.items.map((view) => ({ view: fresh[view.id] ?? view, preview: previewOf[view.id] }));
  useEffect(() => {
    countRef.current = images.items.length;
  }, [images.items.length]);
  useEffect(
    () => () => {
      for (const p of previews.current) {
        try {
          URL.revokeObjectURL(p);
        } catch {
          /* unsupported */
        }
      }
    },
    [],
  );

  const refresh = () => qc.invalidateQueries({ queryKey: ownerKeys[owner.kind].detail(owner.id) });
  const nextId = (uploads.find((u) => u.phase.status === "uploading") ?? uploads.find((u) => u.phase.status === "queued"))?.id;
  const run = useEffectEvent(async (id: string, signal: AbortSignal) => {
    const u = uploads.find((upload) => upload.id === id);
    if (!u) return;
    const position = u.position ?? Math.min(999, countRef.current);
    dispatch({ type: "start", id, position });
    try {
      const fields = { owner, role: u.role, is_primary: u.primary, position, ...(u.replaces && { replaces_image_id: u.replaces }) };
      const res = await uploadImage(u.file, fields, u.key, (progress) => {
        if (!signal.aborted) dispatch({ type: "progress", id, progress });
      }, signal);
      if (signal.aborted) return;
      if (u.preview) setPreviewOf((p) => ({ ...p, [res.id]: u.preview! }));
      if (!u.replaces) countRef.current += 1;
      await refresh();
      if (signal.aborted) return;
      setNotice(u.replaces ? "Photo replaced." : `Photo added (${roleLabel(u.role).toLowerCase()}).`);
      dispatch({ type: "remove", id });
    } catch (e) {
      if (signal.aborted) return;
      if (e instanceof ApiError && e.code === "IDEMPOTENCY_MISMATCH") {
        await refresh();
        if (!signal.aborted) dispatch({ type: "fail", id, phase: {
          status: "failed_maybe_added", error: "This photo may already have been added. Check the photos below before adding it again.",
        } });
      } else {
        dispatch({ type: "fail", id, phase: { status: e instanceof ApiError ? "failed_retryable" : "failed_lost", error: describeImageError(e) } });
      }
    }
  });

  useEffect(() => {
    if (!nextId) return;
    const controller = new AbortController();
    void run(nextId, controller.signal);
    return () => controller.abort();
  }, [nextId]);

  /** `target`: replace that photo, keeping its role, main-photo flag and position. */
  function onFiles(list: FileList | null, target?: ImageView) {
    if (!list) return;
    for (const [n, file] of Array.from(list).entries()) {
      const form = target
        ? { role: target.role, primary: target.is_primary, position: target.position, replaces: target.id }
        : // "Use as the main photo" means one photo: the first of a multi-select, not the last to finish.
          { role, primary: primary && n === 0, position: null, replaces: null };
      const base = { id: newUuid(), file, ...form, key: newUuid() } as const;
      if (file.size > IMAGE_MAX_BYTES) {
        // Checked before any bytes are sent; the server enforces the same limit (413).
        dispatch({ type: "add", upload: { ...base, preview: undefined, phase: { status: "rejected", error: `“${file.name}” is ${(file.size / 1024 / 1024).toFixed(1)} MB. The limit is 15 MB per photo; use a smaller photo or lower the camera quality.` } } });
        continue;
      }
      const preview = makePreview(file);
      if (preview) previews.current.push(preview);
      dispatch({ type: "add", upload: { ...base, preview, phase: { status: "queued" } } });
    }
    if (!target) setPrimary(false);
  }

  function startReplace(view: ImageView) {
    replaceTarget.current = view;
    replacer.current?.click();
  }

  async function edit(id: string, patch: Parameters<typeof imageApi.patch>[1]) {
    management.begin();
    setNotice(null);
    try {
      await imageApi.patch(id, patch);
      setFresh({});
      await refresh();
      management.succeed();
    } catch (e) {
      management.fail(describeImageError(e));
    }
  }

  /**
   * The server orders photos primary first, then by `position` (contract 11.6), so only the
   * non-primary photos can be reordered: renumber them 0..n-1 in the new order and patch only those
   * whose position changes (stored positions may have gaps or ties).
   */
  const canMove = (index: number, d: -1 | 1): boolean => {
    const a = items[index];
    const b = items[index + d];
    return !!a && !!b && !a.view.is_primary && !b.view.is_primary;
  };
  const move = async (index: number, d: -1 | 1) => {
    if (!canMove(index, d)) return;
    const order = items.filter((it) => !it.view.is_primary);
    const at = order.indexOf(items[index]!);
    [order[at], order[at + d]] = [order[at + d]!, order[at]!];
    const changes = order.map((it, position) => ({ it, position })).filter(({ it, position }) => it.view.position !== position);
    management.begin();
    setNotice(null);
    try {
      try {
        for (const { it, position } of changes) await imageApi.patch(it.view.id, { position });
      } finally {
        setFresh({});
        await refresh();
      }
      management.succeed();
    } catch (e) {
      management.fail(describeImageError(e));
    }
  };

  async function remove(id: string) {
    management.begin();
    try {
      await imageApi.remove(id);
      await refresh();
      management.succeed();
      setNotice("Photo deleted.");
    } catch (e) {
      management.fail(describeImageError(e));
    } finally {
      closeModal();
    }
  }

  const viewing = modal.kind === "view" ? items.find((i) => i.view.id === modal.id) : undefined;
  const deleting = modal.kind === "delete" && items.find((i) => i.view.id === modal.id);
  const where = owner.kind === "WORK" ? "title" : owner.kind === "RELEASE" ? "edition" : "copy";

  return (
    <section className="flex flex-col gap-3" aria-label="Photos">
      <h2 className="text-lg font-medium">Photos</h2>

      {canWrite && (
        <div className="flex flex-col gap-3 rounded-md border bg-card p-3">
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor={`photo-role-${owner.id}`}>What the photo shows</Label>
              <Select id={`photo-role-${owner.id}`} value={role} onChange={(e) => setRole(e.target.value as ImageRole)}>
                {IMAGE_ROLES.map((r) => (
                  <option key={r.value} value={r.value}>
                    {r.label}
                  </option>
                ))}
              </Select>
            </div>
            <label className="flex min-h-11 items-center gap-2 self-end text-sm">
              <input type="checkbox" className="size-5" checked={primary} onChange={(e) => setPrimary(e.target.checked)} />
              Use as the main photo of this {where}
            </label>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button type="button" onClick={() => camera.current?.click()}>
              <Camera className="size-4" aria-hidden /> Take photo
            </Button>
            <Button type="button" variant="outline" onClick={() => library.current?.click()}>
              <ImagePlus className="size-4" aria-hidden /> Choose from library
            </Button>
          </div>
          {/* Visually hidden, driven by the buttons above (a hidden input is not keyboard-reachable on its own). */}
          <input ref={camera} type="file" accept="image/*" capture="environment" className="sr-only" tabIndex={-1} aria-hidden data-testid="photo-input-camera" onChange={(e) => { onFiles(e.target.files); e.target.value = ""; }} />
          <input ref={library} type="file" accept="image/*" multiple className="sr-only" tabIndex={-1} aria-hidden data-testid="photo-input-library" onChange={(e) => { onFiles(e.target.files); e.target.value = ""; }} />
          <input ref={replacer} type="file" accept="image/*" className="sr-only" tabIndex={-1} aria-hidden data-testid="photo-input-replace" onChange={(e) => { if (replaceTarget.current) onFiles(e.target.files, replaceTarget.current); replaceTarget.current = null; e.target.value = ""; }} />
          <p className="text-xs text-muted-foreground">JPEG, PNG, WebP or HEIC, up to 15 MB each. Location data is removed from stored photos.</p>
        </div>
      )}

      {canWrite && aiStatus.enabled && !aiStatus.usable && (
        <p className="text-sm text-muted-foreground" data-testid="ai-unusable-note">
          AI assistance is unavailable: {(aiStatus.status?.reason && UNUSABLE_REASONS[aiStatus.status.reason]) || "it is not ready."}
        </p>
      )}
      {canWrite && aiStatus.usable && owner.kind !== "HOLDING" && (
        <div className="flex flex-wrap items-center gap-2">
          <Button type="button" variant="outline" onClick={() => setModal({ kind: "text" })}>
            <Sparkles className="size-4" aria-hidden /> Describe it to AI
          </Button>
        </div>
      )}

      {(management.error || notice) && <Alert data-testid="photo-notice">{management.error ?? notice}</Alert>}

      {uploads.length > 0 && (
        <ul className="flex flex-col gap-2" aria-label="Uploads">
          {uploads.map((u) => (
            <li key={u.id} className="flex flex-col gap-1 rounded-md border bg-card p-3 text-sm" data-testid="upload">
              <p className="break-all font-medium">{u.file.name}</p>
              {u.phase.status === "queued" ? <p role="status">Queued…</p> : u.phase.status === "uploading" ? (
                <>
                  <progress className="w-full" max={1} value={u.phase.progress} aria-label={`Uploading ${u.file.name}`} />
                  <p className="text-xs text-muted-foreground">Uploading… {Math.round(u.phase.progress * 100)}%</p>
                </>
              ) : (
                <>
                  <p role="alert" className="text-danger">
                    {u.phase.error}
                  </p>
                  <div className="flex gap-2">
                    {(u.phase.status === "failed_lost" || u.phase.status === "failed_retryable") && (
                      <Button type="button" size="sm" variant="outline" onClick={() => dispatch({ type: "retry", id: u.id, key: newUuid() })}>
                        Try again
                      </Button>
                    )}
                    <Button type="button" size="sm" variant="ghost" onClick={() => dispatch({ type: "remove", id: u.id })}>
                      Dismiss
                    </Button>
                  </div>
                </>
              )}
            </li>
          ))}
        </ul>
      )}

      {items.length === 0 && uploads.length === 0 ? (
        <p className="text-sm text-muted-foreground">No photos yet.</p>
      ) : (
        <ul className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4">
          {items.map((it, i) => (
            <li key={it.view.id} className="flex flex-col gap-2" data-testid="photo">
              <Thumb
                key={String(it.view.variants_job_id) + hasVariant(it.view, 320)}
                item={it}
                label={`${roleLabel(it.view.role).toLowerCase()} photo ${i + 1} of ${items.length}`}
                onOpen={() => setModal({ kind: "view", id: it.view.id })}
                onReady={(v) => {
                  setFresh((f) => ({ ...f, [v.id]: v }));
                  void refresh();
                }}
                onFailed={() => setFailedJobs((jobs) => ({ ...jobs, [it.view.id]: it.view.variants_job_id }))}
              />
              {canWrite && failedJobs[it.view.id] === it.view.variants_job_id && !hasVariant(it.view, 320) && (
                <div className="flex flex-wrap gap-1" data-testid="photo-failed">
                  <Button type="button" size="sm" variant="outline" aria-label={`Replace photo ${i + 1}`} disabled={busy} onClick={() => startReplace(it.view)}>
                    Replace
                  </Button>
                  <Button type="button" size="sm" variant="ghost" aria-label={`Delete photo ${i + 1}`} disabled={busy} onClick={() => setModal({ kind: "delete", id: it.view.id })}>
                    Delete
                  </Button>
                </div>
              )}
              <p className="text-xs">
                {roleLabel(it.view.role)}
                {it.view.id === images.cover_id && <span className="ml-1 rounded-full border px-1.5">Main</span>}
              </p>
              {it.view.attribution && <p className="text-xs text-muted-foreground">{it.view.attribution}</p>}
              {canWrite && aiStatus.usable && aiStatus.status?.image_transfer === "confirm" && hasVariant(it.view, 320) && ["COVER", "SPINE", "BACK"].includes(it.view.role) && (
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  className="self-start"
                  aria-label={`Ask AI to suggest details from photo ${i + 1}`}
                  onClick={() => setModal({ kind: "image", view: it.view, label: `${roleLabel(it.view.role).toLowerCase()} photo` })}
                >
                  <Sparkles className="size-4" aria-hidden /> Ask AI to suggest details
                </Button>
              )}
              {canWrite && (
                <div className="flex flex-col gap-1">
                  <Select
                    aria-label={`Role of photo ${i + 1}`}
                    value={it.view.role}
                    disabled={busy}
                    className="text-sm sm:min-h-9"
                    onChange={(e) => void edit(it.view.id, { role: e.target.value as ImageRole })}
                  >
                    {IMAGE_ROLES.map((r) => (
                      <option key={r.value} value={r.value}>
                        {r.label}
                      </option>
                    ))}
                  </Select>
                  <div className="flex flex-wrap gap-1">
                    <Button type="button" size="sm" variant="ghost" aria-label={`Move photo ${i + 1} earlier`} disabled={busy || !canMove(i, -1)} onClick={() => void move(i, -1)}>
                      <ArrowLeft className="size-4" aria-hidden />
                    </Button>
                    <Button type="button" size="sm" variant="ghost" aria-label={`Move photo ${i + 1} later`} disabled={busy || !canMove(i, 1)} onClick={() => void move(i, 1)}>
                      <ArrowRight className="size-4" aria-hidden />
                    </Button>
                    {!it.view.is_primary && (
                      <Button
                        type="button"
                        size="sm"
                        variant="ghost"
                        aria-label={`Make photo ${i + 1} the main photo`}
                        disabled={busy}
                        onClick={() => void edit(it.view.id, { is_primary: true })}
                      >
                        <Star className="size-4" aria-hidden />
                      </Button>
                    )}
                    {!(failedJobs[it.view.id] === it.view.variants_job_id && !hasVariant(it.view, 320)) && (
                      <Button type="button" size="sm" variant="ghost" aria-label={`Delete photo ${i + 1}`} disabled={busy} onClick={() => setModal({ kind: "delete", id: it.view.id })}>
                        <Trash2 className="size-4" aria-hidden />
                      </Button>
                    )}
                  </div>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}

      <Dialog open={!!viewing} onClose={closeModal} title={viewing ? `${roleLabel(viewing.view.role)} photo` : "Photo"} className="max-w-3xl">
        {viewing &&
          (hasVariant(viewing.view, 1200) ? (
            <img src={variantSrc(viewing.view, 1200)} alt={`${roleLabel(viewing.view.role)} photo, large`} className="mx-auto max-h-[70dvh] w-auto max-w-full object-contain" />
          ) : hasVariant(viewing.view, 320) ? (
            <img src={variantSrc(viewing.view, 320)} alt={`${roleLabel(viewing.view.role)} photo`} className="mx-auto max-h-[70dvh] w-auto max-w-full object-contain" />
          ) : (
            <p role="status" className="text-sm text-muted-foreground">
              Preparing the large version…
            </p>
          ))}
        {viewing?.view.attribution && <p className="text-xs text-muted-foreground">{viewing.view.attribution}</p>}
        <Button type="button" variant="outline" className="self-end" onClick={closeModal} data-autofocus>
          Close
        </Button>
      </Dialog>

      <Dialog open={askAi !== null} onClose={closeModal} title={askAi?.kind === "image" ? "Ask AI to suggest details" : "Describe it to AI"} className="max-w-2xl">
        {askAi && (
          <AiAssist
            key={askAi.kind === "image" ? askAi.view.id : "text"}
            source={askAi.kind === "image" ? { kind: "image", imageId: askAi.view.id, label: askAi.label } : { kind: "text" }}
            onClose={closeModal}
            renderResult={(analysis) => (
              <AiExistingReview
                analysis={analysis}
                target={{ workId: owner.kind === "WORK" ? owner.id : undefined, releaseId: owner.kind === "RELEASE" ? owner.id : undefined }}
                onClose={closeModal}
              />
            )}
          />
        )}
      </Dialog>

      <Dialog open={!!deleting} onClose={() => { if (!busy) closeModal(); }} title="Delete this photo?">
        <p className="text-sm">This removes the photo from this {where}. It cannot be undone.</p>
        <div className="flex justify-end gap-2">
          <Button type="button" variant="outline" onClick={() => { if (!busy) closeModal(); }} data-autofocus disabled={busy}>
            Cancel
          </Button>
          <Button type="button" variant="danger" disabled={busy} onClick={() => deleting && void remove(deleting.view.id)}>
            {busy ? "Deleting…" : "Delete photo"}
          </Button>
        </div>
      </Dialog>
    </section>
  );
}
