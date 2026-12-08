/**
 * Image routes (api-contract 11.6, ADR-0007). Types come from the generated schema; the JSON routes go
 * through the typed client like the rest of `src/lib/api`. `uploadImage` stays on XHR because
 * openapi-fetch (fetch) cannot report upload progress.
 */
import { ApiError, NetworkError, api, getCsrfToken, refreshCsrfToken, setHostBlocked, notifyUnauthorized, ok, type Schemas } from "./client";

export type ImageView = Schemas["ImageView"];
export type ImageResponse = Schemas["ImageResponse"];
export type ImageVariant = Schemas["ImageVariantView"];
export type ImagePatch = Schemas["ImagePatch"];
export type ImagesSummary = Schemas["ImagesSummary"];
export type ImageRole = ImageView["role"];
export type ImageOwnerKind = Schemas["ImageOwner"]["kind"];
export type ImageOwner = Schemas["ImageOwner"];
export interface ImageUploadFields {
  owner: ImageOwner;
  role: ImageRole;
  /** Sent as the multipart string "true" or "false". */
  is_primary: boolean;
  position: number;
  replaces_image_id?: string;
}

/** `IMAGE_MAX_BYTES` in the backend: 15 MB per file (`413 UPLOAD_TOO_LARGE`). */
export const IMAGE_MAX_BYTES = 15 * 1024 * 1024;
export const IMAGE_ROLES: { value: ImageRole; label: string }[] = [
  { value: "COVER", label: "Cover (front)" },
  { value: "BACK", label: "Back" },
  { value: "SPINE", label: "Spine" },
  { value: "PACKAGING", label: "Packaging" },
  { value: "CONDITION", label: "Condition" },
  { value: "OTHER", label: "Other" },
];

/** The server-provided `variants[].url` for a size (authenticated; cookie auth works in an <img>). */
export function variantSrc(img: Pick<ImageView, "variants">, size: 320 | 1200): string | undefined {
  return sameOriginImageSrc(img.variants.find((v) => v.size === size)?.url);
}

export function sameOriginImageSrc(raw: string | null | undefined): string | undefined {
  if (!raw) return undefined;
  try {
    const url = new URL(raw, window.location.origin);
    if (url.origin !== window.location.origin || (url.protocol !== "https:" && url.protocol !== "http:")) return undefined;
    if (url.pathname.startsWith("//")) return undefined;
    return url.pathname + url.search;
  } catch {
    /* Unusable variant URL. */
  }
  return undefined;
}
export const hasVariant = (img: Pick<ImageView, "variants">, size: 320 | 1200): boolean => variantSrc(img, size) !== undefined;

function errorFrom(status: number, statusText: string, text: string, retryAfter: string | null): ApiError {
  let envelope: Schemas["ErrorEnvelope"]["error"] | null = null;
  try {
    envelope = (JSON.parse(text) as Partial<Schemas["ErrorEnvelope"]>).error ?? null;
  } catch {
    /* non-JSON error body */
  }
  const ra = Number(retryAfter);
  if (status === 400 && envelope?.code === "HOST_NOT_ALLOWED") setHostBlocked(true);
  if (status === 401) notifyUnauthorized();
  return new ApiError(status, envelope, statusText, Number.isFinite(ra) && ra > 0 ? ra : null);
}

export const images = {
  get: (id: string) => ok(api.GET("/api/v1/images/{id}", { params: { path: { id } } })),
  patch: (id: string, body: ImagePatch) => ok(api.PATCH("/api/v1/images/{id}", { params: { path: { id } }, body })),
  remove: (id: string) => ok(api.DELETE("/api/v1/images/{id}", { params: { path: { id } } })),
};

/**
 * `POST /api/v1/images` as multipart with upload progress (XHR: fetch cannot report it). The caller owns
 * the Idempotency-Key: use one key per upload attempt, reused only to retry the same attempt after the
 * response was lost.
 */
export async function uploadImage(file: File, f: ImageUploadFields, idemKey: string, onProgress: (fraction: number) => void, signal?: AbortSignal): Promise<ImageResponse> {
  const csrf = getCsrfToken();
  try {
    return await attempt(csrf);
  } catch (error) {
    if (!(error instanceof ApiError && error.status === 403 && error.code === "CSRF_FAILED")) throw error;
    signal?.throwIfAborted();
    const refreshed = await refreshCsrfToken(csrf, signal);
    signal?.throwIfAborted();
    if (!refreshed) throw error;
    return attempt(getCsrfToken());
  }

  function attempt(token: string | null): Promise<ImageResponse> {
    return new Promise((resolve, reject) => {
      signal?.throwIfAborted();
      const form = new FormData();
      form.set(f.owner.kind === "WORK" ? "work_id" : f.owner.kind === "RELEASE" ? "release_id" : "holding_id", f.owner.id);
      form.set("role", f.role);
      form.set("is_primary", f.is_primary ? "true" : "false");
      form.set("position", String(f.position));
      if (f.replaces_image_id) form.set("replaces_image_id", f.replaces_image_id);
      form.set("file", file, file.name);

      const xhr = new XMLHttpRequest();
      xhr.open("POST", "/api/v1/images");
      xhr.withCredentials = true;
      if (token) xhr.setRequestHeader("X-CSRF-Token", token);
      xhr.setRequestHeader("Idempotency-Key", idemKey);
      xhr.setRequestHeader("Accept", "application/json");
      xhr.upload.onprogress = (e) => {
        if (e.lengthComputable && e.total > 0) onProgress(e.loaded / e.total);
      };
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) {
          try {
            return resolve(JSON.parse(xhr.responseText) as ImageResponse);
          } catch {
            return reject(new NetworkError(new Error("Unreadable response")));
          }
        }
        reject(errorFrom(xhr.status, xhr.statusText, xhr.responseText, xhr.getResponseHeader("Retry-After")));
      };
      xhr.onerror = () => reject(new NetworkError());
      xhr.ontimeout = () => reject(new NetworkError());
      xhr.onabort = () => reject(new DOMException("Upload cancelled", "AbortError"));
      const abort = () => xhr.abort();
      signal?.addEventListener("abort", abort, { once: true });
      xhr.onloadend = () => signal?.removeEventListener("abort", abort);
      xhr.send(form);
    });
  }
}

/** Plain-language text for an upload/edit failure, keyed on the contract's codes (413, 415, 422, 429, 503). */
export function describeImageError(e: unknown): string {
  if (e instanceof NetworkError) return "Could not reach the server. Check your connection and try again; repeating it will not create a duplicate.";
  if (!(e instanceof ApiError)) return "Something went wrong with that photo.";
  const issueCodes = e.fieldIssues.map((i) => i.code);
  const is = (code: string) => e.code === code || issueCodes.includes(code);
  if (e.status === 413 || e.code === "UPLOAD_TOO_LARGE") {
    const limit = e.details["limit_bytes"];
    const mb = typeof limit === "number" ? Math.round(limit / 1024 / 1024) : 15;
    return `That photo is too large. The limit is ${mb} MB per file. Try a smaller photo or lower the camera quality.`;
  }
  if (e.status === 415 || e.code === "UNSUPPORTED_MEDIA_TYPE") return "That file type is not supported. Use a JPEG, PNG, WebP or HEIC photo.";
  if (is("image_decode_failed")) return "That file could not be read as a photo. It may be damaged; try taking it again.";
  if (is("image_too_many_pixels")) return "That photo has too many pixels (over 50 megapixels). Use a smaller size.";
  if (is("image_limit_reached")) return "This item already has the maximum of 50 photos. Delete one first.";
  if (is("image_owner_required") || is("image_owner_mismatch")) return "That photo could not be attached to this item.";
  if (e.status === 429) return `Too many uploads just now. Try again${e.retryAfter ? ` in about ${e.retryAfter} seconds` : " in a minute"}.`;
  if (e.status === 503 && e.code === "MAINTENANCE_IN_PROGRESS") return "The server is in maintenance (a backup is running). Try again in a few minutes.";
  if (e.status === 403) return "You do not have permission to add photos here.";
  if (e.status === 404) return "That item or photo no longer exists.";
  return e.hint ? `${e.message} ${e.hint}` : e.message;
}
