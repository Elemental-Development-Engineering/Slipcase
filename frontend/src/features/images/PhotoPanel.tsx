import { useEffect, useRef, useState } from "react";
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
const ownerQueryKey = (o: ImageOwner) => [o.kind.toLowerCase(), o.id] as const;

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
  status: "uploading" | "error";
  progress: number;
  error: string | null;
  /** True when the response never arrived: retrying reuses the key so it cannot double-add. */
  lost: boolean;
  /** The server said this key was used with a different form: the photo may already exist, so no retry is offered. */
  maybeAdded: boolean;
}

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
  const [failed, setFailed] = useState(false);
  /** Polling gave up while the job was not failed (pending, a backlog, or jobs off): no failure to act on. */
  const [stalled, setStalled] = useState(false);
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
      setFailed(true);
      onFailedRef.current();
    };
    const tick = async () => {
      try {
        const v = await imageApi.get(view.id);
        if (stop) return;
        if (hasVariant(v, 320)) return onReadyRef.current(v);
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
        if (stop || (e instanceof ApiError && e.status === 404)) return;
      }
      if (Date.now() - began > PHOTO_POLL.maxMs) return setStalled(true);
      timer = setTimeout(() => void tick(), Math.min(PHOTO_POLL.cap, Math.round(PHOTO_POLL.base * 1.5 ** attempt++)));
    };
    timer = setTimeout(() => void tick(), PHOTO_POLL.first);
    return () => {
      stop = true;
      clearTimeout(timer);
    };
  }, [pending, view.id, view.variants_job_id]);

  const alt = `${roleLabel(view.role)} photo`;
  if (pending && stalled) {
    return (
      <div className="relative flex aspect-[2/3] w-full items-center justify-center overflow-hidden rounded-md border bg-muted p-2 text-center text-xs text-muted-foreground" role="status">
        Still preparing the preview — reload later
      </div>
    );
  }
  if (pending && failed) {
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
export function PhotoPanel({ owner, images, canWrite }: { owner: ImageOwner; images: ImagesSummary; canWrite: boolean }) {
  const qc = useQueryClient();
  const [uploads, setUploads] = useState<Upload[]>([]);
  const [role, setRole] = useState<ImageRole>("COVER");
  const [primary, setPrimary] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [confirming, setConfirming] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const aiStatus = useAiStatus();
  /** The "ask AI" dialog: one photo, or a typed description. */
  const [askAi, setAskAi] = useState<{ kind: "image"; view: ImageView; label: string } | { kind: "text" } | null>(null);
  /** Views fetched by polling, shown until the owner query catches up. */
  const [fresh, setFresh] = useState<Record<string, ImageView>>({});
  /** Blob previews of photos uploaded in this session, by image id. */
  const [previewOf, setPreviewOf] = useState<Record<string, string>>({});
  const camera = useRef<HTMLInputElement>(null);
  const library = useRef<HTMLInputElement>(null);
  const replacer = useRef<HTMLInputElement>(null);
  const replaceTarget = useRef<ImageView | null>(null);
  /** Photos whose variants job FAILED or was CANCELLED: no preview will come. */
  const [failed, setFailed] = useState<Record<string, true>>({});
  const chain = useRef<Promise<void>>(Promise.resolve());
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

  const refresh = () => qc.invalidateQueries({ queryKey: ownerQueryKey(owner) });
  const patchUpload = (id: string, p: Partial<Upload>) => setUploads((u) => u.map((x) => (x.id === id ? { ...x, ...p } : x)));

  async function run(u: Upload) {
    const position = u.position ?? Math.min(999, countRef.current);
    patchUpload(u.id, { status: "uploading", progress: 0, error: null, position });
    try {
      const fields = { owner, role: u.role, is_primary: u.primary, position, ...(u.replaces && { replaces_image_id: u.replaces }) };
      const res = await uploadImage(u.file, fields, u.key, (p) => patchUpload(u.id, { progress: p }));
      if (u.preview) setPreviewOf((p) => ({ ...p, [res.id]: u.preview! }));
      setUploads((x) => x.filter((y) => y.id !== u.id));
      if (!u.replaces) countRef.current += 1;
      await refresh();
      setNotice(u.replaces ? "Photo replaced." : `Photo added (${roleLabel(u.role).toLowerCase()}).`);
    } catch (e) {
      if (e instanceof ApiError && e.code === "IDEMPOTENCY_MISMATCH") {
        // This key already did something with a different form, so the photo may well exist. Never
        // mint a fresh key here (that could add it twice): show what the owner has now instead.
        await refresh();
        patchUpload(u.id, {
          status: "error",
          error: "This photo may already have been added. The photos below are up to date; check them before adding it again.",
          lost: false,
          maybeAdded: true,
        });
        return;
      }
      const lost = !(e instanceof ApiError);
      // A definitive server answer ends this attempt: a retry is a new attempt with a new key.
      patchUpload(u.id, { status: "error", error: describeImageError(e), lost, key: lost ? u.key : newUuid() });
    }
  }

  function enqueue(u: Upload) {
    chain.current = chain.current.then(() => run(u));
  }

  /** `target`: replace that photo, keeping its role, main-photo flag and position. */
  function onFiles(list: FileList | null, target?: ImageView) {
    if (!list) return;
    for (const [n, file] of Array.from(list).entries()) {
      const form = target
        ? { role: target.role, primary: target.is_primary, position: target.position, replaces: target.id }
        : // "Use as the main photo" means one photo: the first of a multi-select, not the last to finish.
          { role, primary: primary && n === 0, position: null, replaces: null };
      const base = { id: newUuid(), file, ...form, key: newUuid(), progress: 0, lost: false, maybeAdded: false } as const;
      if (file.size > IMAGE_MAX_BYTES) {
        // Checked before any bytes are sent; the server enforces the same limit (413).
        setUploads((u) => [...u, { ...base, preview: undefined, status: "error", error: `“${file.name}” is ${(file.size / 1024 / 1024).toFixed(1)} MB. The limit is 15 MB per photo; use a smaller photo or lower the camera quality.` }]);
        continue;
      }
      const preview = makePreview(file);
      if (preview) previews.current.push(preview);
      const u: Upload = { ...base, preview, status: "uploading", error: null };
      setUploads((x) => [...x, u]);
      enqueue(u);
    }
    if (!target) setPrimary(false);
  }

  function startReplace(view: ImageView) {
    replaceTarget.current = view;
    replacer.current?.click();
  }

  async function edit(id: string, patch: Parameters<typeof imageApi.patch>[1]) {
    setBusy(true);
    setNotice(null);
    try {
      await imageApi.patch(id, patch);
      setFresh({});
      await refresh();
    } catch (e) {
      setNotice(describeImageError(e));
    } finally {
      setBusy(false);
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
    setBusy(true);
    setNotice(null);
    try {
      for (const { it, position } of changes) await imageApi.patch(it.view.id, { position });
      setFresh({});
      await refresh();
    } catch (e) {
      setNotice(describeImageError(e));
    } finally {
      setBusy(false);
    }
  };

  async function remove(id: string) {
    setBusy(true);
    try {
      await imageApi.remove(id);
      await refresh();
      setNotice("Photo deleted.");
    } catch (e) {
      setNotice(describeImageError(e));
    } finally {
      setBusy(false);
      setConfirming(null);
    }
  }

  const viewing = items.find((i) => i.view.id === open);
  const deleting = items.find((i) => i.view.id === confirming);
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
          <Button type="button" variant="outline" onClick={() => setAskAi({ kind: "text" })}>
            <Sparkles className="size-4" aria-hidden /> Describe it to AI
          </Button>
        </div>
      )}

      {notice && <Alert data-testid="photo-notice">{notice}</Alert>}

      {uploads.length > 0 && (
        <ul className="flex flex-col gap-2" aria-label="Uploads">
          {uploads.map((u) => (
            <li key={u.id} className="flex flex-col gap-1 rounded-md border bg-card p-3 text-sm" data-testid="upload">
              <p className="break-all font-medium">{u.file.name}</p>
              {u.status === "uploading" ? (
                <>
                  <progress className="w-full" max={1} value={u.progress} aria-label={`Uploading ${u.file.name}`} />
                  <p className="text-xs text-muted-foreground">Uploading… {Math.round(u.progress * 100)}%</p>
                </>
              ) : (
                <>
                  <p role="alert" className="text-danger">
                    {u.error}
                  </p>
                  <div className="flex gap-2">
                    {u.file.size <= IMAGE_MAX_BYTES && !u.maybeAdded && (
                      <Button type="button" size="sm" variant="outline" onClick={() => enqueue(u)}>
                        Try again
                      </Button>
                    )}
                    <Button type="button" size="sm" variant="ghost" onClick={() => setUploads((x) => x.filter((y) => y.id !== u.id))}>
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
                item={it}
                label={`${roleLabel(it.view.role).toLowerCase()} photo ${i + 1} of ${items.length}`}
                onOpen={() => setOpen(it.view.id)}
                onReady={(v) => {
                  setFresh((f) => ({ ...f, [v.id]: v }));
                  void refresh();
                }}
                onFailed={() => setFailed((f) => ({ ...f, [it.view.id]: true }))}
              />
              {canWrite && failed[it.view.id] && !hasVariant(it.view, 320) && (
                <div className="flex flex-wrap gap-1" data-testid="photo-failed">
                  <Button type="button" size="sm" variant="outline" aria-label={`Replace photo ${i + 1}`} disabled={busy} onClick={() => startReplace(it.view)}>
                    Replace
                  </Button>
                  <Button type="button" size="sm" variant="ghost" aria-label={`Delete photo ${i + 1}`} disabled={busy} onClick={() => setConfirming(it.view.id)}>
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
                  onClick={() => setAskAi({ kind: "image", view: it.view, label: `${roleLabel(it.view.role).toLowerCase()} photo` })}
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
                    {!(failed[it.view.id] && !hasVariant(it.view, 320)) && (
                      <Button type="button" size="sm" variant="ghost" aria-label={`Delete photo ${i + 1}`} disabled={busy} onClick={() => setConfirming(it.view.id)}>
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

      <Dialog open={!!viewing} onClose={() => setOpen(null)} title={viewing ? `${roleLabel(viewing.view.role)} photo` : "Photo"} className="max-w-3xl">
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
        <Button type="button" variant="outline" className="self-end" onClick={() => setOpen(null)} data-autofocus>
          Close
        </Button>
      </Dialog>

      <Dialog open={askAi !== null} onClose={() => setAskAi(null)} title={askAi?.kind === "image" ? "Ask AI to suggest details" : "Describe it to AI"} className="max-w-2xl">
        {askAi && (
          <AiAssist
            key={askAi.kind === "image" ? askAi.view.id : "text"}
            source={askAi.kind === "image" ? { kind: "image", imageId: askAi.view.id, label: askAi.label } : { kind: "text" }}
            onClose={() => setAskAi(null)}
            renderResult={(analysis) => (
              <AiExistingReview
                analysis={analysis}
                target={{ workId: owner.kind === "WORK" ? owner.id : undefined, releaseId: owner.kind === "RELEASE" ? owner.id : undefined }}
                onClose={() => setAskAi(null)}
              />
            )}
          />
        )}
      </Dialog>

      <Dialog open={!!deleting} onClose={() => setConfirming(null)} title="Delete this photo?">
        <p className="text-sm">This removes the photo from this {where}. It cannot be undone.</p>
        <div className="flex justify-end gap-2">
          <Button type="button" variant="outline" onClick={() => setConfirming(null)} data-autofocus disabled={busy}>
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
