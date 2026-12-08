import { queryKeys } from "@/lib/api/query-keys";
import { useFormRequest } from "@/lib/form-request";
import { useEffect, useEffectEvent, useReducer, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Camera, ImagePlus, Plus, Sparkles } from "lucide-react";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Sheet } from "@/components/ui/sheet";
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

type VariantState = { status: "ready" } | { status: "pending" } | { status: "stalled" } | { status: "failed" } | { status: "missing" };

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
        if (e instanceof ApiError && e.status === 404) return setVariant({ status: "missing" });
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
  if (pending && variant.status === "missing") {
    return <div role="status" className="rounded-lg border bg-muted p-3 text-sm">Photo unavailable. Reload to update the gallery.</div>;
  }
  if (pending && variant.status === "failed") {
    return (
      <div className="relative flex aspect-[2/3] w-full items-center justify-center overflow-hidden rounded-md border bg-muted p-2 text-center text-xs" role="status">
        Preview could not be made
      </div>
    );
  }
  return (
    <div className="relative">
      <button type="button" onClick={onOpen} aria-label={`Open ${label}`} aria-haspopup="dialog" className="block aspect-[2/3] min-h-11 w-full min-w-11 overflow-hidden rounded-lg border bg-muted">
        {pending ? (
          item.preview && <img src={item.preview} alt="" className="size-full object-cover opacity-50" />
        ) : (
          <img src={variantSrc(view, 320)} alt={alt} loading="lazy" className="size-full object-cover" />
        )}
      </button>
      {pending && (
        <span role="status" className="pointer-events-none absolute inset-0 flex items-center justify-center p-2 text-center text-xs text-muted-foreground">
          {variant.status === "stalled" ? "Still preparing the preview — reload later" : "Preparing preview…"}
        </span>
      )}
    </div>
  );
}

type PhotoModal =
  | { kind: "closed" }
  | { kind: "upload"; role: ImageRole; main: "main" | "secondary" }
  | { kind: "view"; id: string }
  | { kind: "delete"; id: string; back: "view" | "closed" }
  | { kind: "image"; view: ImageView; label: string }
  | { kind: "text" };

type PhotoModalAction =
  | { type: "show"; modal: PhotoModal }
  | { type: "role"; role: ImageRole }
  | { type: "main"; main: "main" | "secondary" };

function modalReducer(state: PhotoModal, action: PhotoModalAction): PhotoModal {
  if (action.type === "show") return action.modal;
  if (state.kind !== "upload") return state;
  return action.type === "role" ? { ...state, role: action.role } : { ...state, main: action.main };
}

function PhotoRoleOptions() {
  return IMAGE_ROLES.map((r) => <option key={r.value} value={r.value}>{r.label}</option>);
}

/**
 * Photos of a Work, Release or Holding (contract 11.6): capture or pick, role, upload with progress,
 * thumbnails (320), lightbox (1200), re-role, main photo, reorder and delete. Works at phone width.
 */
interface PhotoProps { owner: ImageOwner; images: ImagesSummary; canWrite: boolean; active?: boolean }

export function PhotoPanel(props: PhotoProps) {
  return <OwnerPhotos key={props.owner.kind + props.owner.id} {...props} />;
}

function OwnerPhotos({ owner, images, canWrite, active = true }: PhotoProps) {
  const qc = useQueryClient();
  const [uploads, dispatch] = useReducer(queueReducer, []);
  const [notice, setNotice] = useState<string | null>(null);
  const [modal, dispatchModal] = useReducer(modalReducer, { kind: "closed" });
  const setModal = (next: PhotoModal) => dispatchModal({ type: "show", modal: next });
  const closeModal = () => setModal({ kind: "closed" });
  const askAi = modal.kind === "image" || modal.kind === "text" ? modal : null;
  const management = useFormRequest();
  const busy = management.busy;

  // Back/forward may leave this tab while a sheet is open. Keep uploads running.
  if (!active && modal.kind !== "closed") closeModal();
  const aiStatus = useAiStatus();
  /** Views fetched by polling, shown until the owner query catches up. */
  const [fresh, setFresh] = useState<Record<string, ImageView>>({});
  /** Blob previews of photos uploaded in this session, by image id. */
  const [previewOf, setPreviewOf] = useState<Record<string, string>>({});
  const camera = useRef<HTMLInputElement>(null);
  const library = useRef<HTMLInputElement>(null);
  const replacer = useRef<HTMLInputElement>(null);
  const addPhoto = useRef<HTMLButtonElement>(null);
  const replaceTarget = useRef<ImageView | null>(null);
  /** Photos whose variants job FAILED or was CANCELLED: no preview will come. */
  const [failedJobs, setFailedJobs] = useState<Record<string, string | null>>({});
  const countRef = useRef(0);
  const previews = useRef<string[]>([]);
  const items: Item[] = images.items.map((view) => ({ view: hasVariant(view, 320) ? view : fresh[view.id] ?? view, preview: previewOf[view.id] }));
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
    if (!list?.length) return;
    for (const [n, file] of Array.from(list).entries()) {
      const form = target
        ? { role: target.role, primary: target.is_primary, position: target.position, replaces: target.id }
        : // "Use as the main photo" means one photo: the first of a multi-select, not the last to finish.
          { role: modal.kind === "upload" ? modal.role : "COVER", primary: modal.kind === "upload" && modal.main === "main" && n === 0, position: null, replaces: null };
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
    if (!target && modal.kind === "upload") closeModal();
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
      closeModal();
    } catch (e) {
      management.fail(describeImageError(e));
    }
  }

  const viewIndex = modal.kind === "view" ? items.findIndex((i) => i.view.id === modal.id) : -1;
  const viewing = items[viewIndex]?.view;
  const largeSrc = viewing && (variantSrc(viewing, 1200) ?? variantSrc(viewing, 320));
  const canAskAboutPhoto = viewing && aiStatus.usable && aiStatus.status?.image_transfer === "confirm"
    && hasVariant(viewing, 320) && ["COVER", "SPINE", "BACK"].includes(viewing.role);
  const cancelDelete = () => {
    if (busy || modal.kind !== "delete") return;
    management.reset();
    setModal(modal.back === "view" ? { kind: "view", id: modal.id } : { kind: "closed" });
  };
  const deleting = modal.kind === "delete" && items.find((i) => i.view.id === modal.id);
  const photoNotice = (modal.kind === "closed" ? management.error : null) ?? notice;
  const where = owner.kind === "WORK" ? "title" : owner.kind === "RELEASE" ? "edition" : "copy";

  return (
    <section className="flex min-w-0 flex-col gap-3 wrap-anywhere" aria-label="Photos">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="font-serif text-lg font-semibold">Photos</h2>
        {canWrite && (
          <div className="flex flex-wrap gap-2">
            <Button ref={addPhoto} type="button" size="sm" aria-haspopup="dialog" onClick={() => setModal({ kind: "upload", role: "COVER", main: "secondary" })}>
              <Plus className="size-4" aria-hidden /> Add photo
            </Button>
            {aiStatus.usable && owner.kind !== "HOLDING" && (
              <Button type="button" size="sm" variant="outline" onClick={() => setModal({ kind: "text" })}>
                <Sparkles className="size-4" aria-hidden /> Describe it to AI
              </Button>
            )}
          </div>
        )}
      </div>
      {canWrite && (
        <>
          {/* Kept in the panel so picking a file never depends on mounting an input in a sheet. */}
          <input ref={camera} type="file" accept="image/*" capture="environment" className="sr-only" tabIndex={-1} aria-hidden data-testid="photo-input-camera" onChange={(e) => { onFiles(e.target.files); e.target.value = ""; }} />
          <input ref={library} type="file" accept="image/*" multiple className="sr-only" tabIndex={-1} aria-hidden data-testid="photo-input-library" onChange={(e) => { onFiles(e.target.files); e.target.value = ""; }} />
          <input ref={replacer} type="file" accept="image/*" className="sr-only" tabIndex={-1} aria-hidden data-testid="photo-input-replace" onChange={(e) => { if (replaceTarget.current) onFiles(e.target.files, replaceTarget.current); replaceTarget.current = null; e.target.value = ""; }} />
        </>
      )}

      {canWrite && aiStatus.enabled && !aiStatus.usable && (
        <p className="text-sm text-muted-foreground" data-testid="ai-unusable-note">
          AI assistance is unavailable: {(aiStatus.status?.reason && UNUSABLE_REASONS[aiStatus.status.reason]) || "it is not ready."}
        </p>
      )}

      {photoNotice && <Alert data-testid="photo-notice">{photoNotice}</Alert>}

      <Sheet open={active && canWrite && modal.kind === "upload"} onClose={closeModal} title="Add photo">
        {modal.kind === "upload" && (
          <div className="flex flex-col gap-3">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor={`photo-role-${owner.id}`}>What the photo shows</Label>
              <Select id={`photo-role-${owner.id}`} value={modal.role} onChange={(e) => dispatchModal({ type: "role", role: e.target.value as ImageRole })}>
                <PhotoRoleOptions />
              </Select>
            </div>
            <label className="flex min-h-11 items-center gap-2 text-sm">
              <input type="checkbox" className="size-5 shrink-0" checked={modal.main === "main"} onChange={(e) => dispatchModal({ type: "main", main: e.target.checked ? "main" : "secondary" })} />
              Use as the main photo of this {where}
            </label>
            <div className="flex flex-wrap gap-2">
              <Button type="button" onClick={() => camera.current?.click()}><Camera className="size-4" aria-hidden /> Take photo</Button>
              <Button type="button" variant="outline" onClick={() => library.current?.click()}><ImagePlus className="size-4" aria-hidden /> Choose from library</Button>
            </div>
            <p className="text-xs text-muted-foreground">JPEG, PNG, WebP or HEIC, up to 15 MB each. Location data is removed from stored photos.</p>
          </div>
        )}
      </Sheet>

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
                  <div className="flex flex-wrap gap-2">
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
            <li key={it.view.id} className="flex min-w-0 flex-col gap-1.5" data-testid="photo">
              <Thumb
                key={String(it.view.variants_job_id) + hasVariant(it.view, 320)}
                item={it}
                label={`${roleLabel(it.view.role).toLowerCase()} photo ${i + 1} of ${items.length}`}
                onOpen={() => { management.reset(); setModal({ kind: "view", id: it.view.id }); }}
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
                  <Button type="button" size="sm" variant="ghost" aria-label={`Delete photo ${i + 1}`} disabled={busy} onClick={() => { management.reset(); setModal({ kind: "delete", id: it.view.id, back: "closed" }); }}>
                    Delete
                  </Button>
                </div>
              )}
              <p className="text-xs">
                {roleLabel(it.view.role)}
                {it.view.id === images.cover_id && <span className="ml-1 rounded-full border px-1.5">Main</span>}
              </p>
              {it.view.attribution && <p className="text-xs text-muted-foreground">{it.view.attribution}</p>}
            </li>
          ))}
        </ul>
      )}

      <Sheet open={active && !!viewing} onClose={closeModal} title={viewing ? `${roleLabel(viewing.role)} photo` : "Photo"} className="md:max-w-xl" fallbackFocus={addPhoto}>
        {viewing && (
          <div className="flex flex-col gap-3 wrap-anywhere">
            {largeSrc ? (
              <img src={largeSrc} alt={`${roleLabel(viewing.role)} photo`} className="mx-auto max-h-[46dvh] w-auto max-w-full rounded-lg object-contain md:max-h-[58dvh]" />
            ) : (
              <p role="status" className="text-sm text-muted-foreground">Preparing the large version…</p>
            )}
            {viewing.attribution && <p className="text-xs text-muted-foreground">{viewing.attribution}</p>}
            {management.error && <Alert variant="danger" data-testid="photo-notice">{management.error}</Alert>}
            {canWrite && (
              <div className="flex flex-col gap-2 border-t pt-3">
                <Label htmlFor={`manage-photo-role-${owner.id}`}>Role of photo {viewIndex + 1}</Label>
                <Select id={`manage-photo-role-${owner.id}`} value={viewing.role} disabled={busy} onChange={(e) => void edit(viewing.id, { role: e.target.value as ImageRole })}>
                  <PhotoRoleOptions />
                </Select>
                <div className="flex flex-wrap gap-2">
                  <Button type="button" size="sm" variant="outline" disabled={busy || !canMove(viewIndex, -1)} onClick={() => void move(viewIndex, -1)}>
                    <span>Move earlier{" "}<span className="sr-only">(photo {viewIndex + 1})</span></span>
                  </Button>
                  <Button type="button" size="sm" variant="outline" disabled={busy || !canMove(viewIndex, 1)} onClick={() => void move(viewIndex, 1)}>
                    <span>Move later{" "}<span className="sr-only">(photo {viewIndex + 1})</span></span>
                  </Button>
                  {!viewing.is_primary && <Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => void edit(viewing.id, { is_primary: true })}>Make main photo</Button>}
                </div>
                <div className="flex flex-wrap gap-2">
                  {canAskAboutPhoto && (
                    <Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => setModal({ kind: "image", view: viewing, label: `${roleLabel(viewing.role).toLowerCase()} photo` })}>
                      <Sparkles className="size-4" aria-hidden /> Ask AI to suggest details
                    </Button>
                  )}
                  <Button type="button" size="sm" variant="danger" disabled={busy} onClick={() => {
                    management.reset();
                    setModal({ kind: "delete", id: viewing.id, back: "view" });
                  }}>Delete photo</Button>
                </div>
              </div>
            )}
          </div>
        )}
      </Sheet>

      <Dialog open={active && canWrite && askAi !== null} onClose={closeModal} title={askAi?.kind === "image" ? "Ask AI to suggest details" : "Describe it to AI"} className="max-w-2xl">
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

      <Dialog open={active && canWrite && !!deleting} onClose={cancelDelete} title="Delete this photo?" fallbackFocus={addPhoto}>
        <p className="text-sm">This removes the photo from this {where}. It cannot be undone.</p>
        {management.error && <Alert variant="danger" data-testid="photo-notice">{management.error}</Alert>}
        <div className="flex flex-wrap justify-end gap-2">
          <Button type="button" variant="outline" onClick={cancelDelete} data-autofocus disabled={busy}>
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
