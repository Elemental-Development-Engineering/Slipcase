import createClient, { type Middleware } from "openapi-fetch";
import type { components, paths } from "./schema";

export type Schemas = components["schemas"];

// Enumerations and aliases derived from the generated schema (never hand-written).
export type WorkType = Schemas["WorkSummary"]["type"];
export type MetadataState = Schemas["WorkSummary"]["metadata_state"];
export type OwnershipKind = Schemas["HoldingView"]["ownership_kind"];
export type HoldingStatus = Schemas["HoldingView"]["status"];
export type Condition = NonNullable<Schemas["HoldingView"]["condition"]>;
export type Work = Schemas["WorkDetail"];
export type Release = Schemas["ReleaseDetail"];
export type Holding = Schemas["HoldingView"];
export type Warning = Schemas["WarningModel"];

export interface FieldIssue {
  /** Dotted path below `body`, e.g. "holding.condition". */
  field: string;
  code: string;
  message: string;
}

/** Typed form of the contract's error envelope (api-contract section 3). */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: Record<string, unknown>;
  readonly hint: string | null;
  readonly requestId: string | null;
  /** Seconds from a `Retry-After` header (429/503), when the server sent one. */
  readonly retryAfter: number | null;

  constructor(status: number, envelope: Partial<Schemas["ErrorEnvelope"]["error"]> | null, fallback?: string, retryAfter: number | null = null) {
    super(envelope?.message ?? fallback ?? `Request failed (${status})`);
    this.name = "ApiError";
    this.status = status;
    this.code = envelope?.code ?? `HTTP_${status}`;
    this.details = (envelope?.details as Record<string, unknown> | null | undefined) ?? {};
    this.hint = envelope?.hint ?? null;
    this.requestId = envelope?.request_id ?? null;
    this.retryAfter = retryAfter;
  }

  /** 409 REVISION_CONFLICT: someone else changed the resource (details.current_revision). */
  get isConflict(): boolean {
    return this.status === 409 && this.code === "REVISION_CONFLICT";
  }

  /** 428 PRECONDITION_REQUIRED: the write carried no revision (details.current_revision). */
  get isPreconditionRequired(): boolean {
    return this.status === 428 && this.code === "PRECONDITION_REQUIRED";
  }

  /** Field-level errors of a 422 VALIDATION_FAILED. */
  get fieldIssues(): FieldIssue[] {
    const errors = this.details["errors"];
    if (!Array.isArray(errors)) return [];
    return errors.map((e: { loc?: unknown[]; code?: string; message?: string }) => {
      const loc = Array.isArray(e.loc) ? e.loc.map(String) : [];
      const path = loc[0] === "body" ? loc.slice(1) : loc;
      return { field: path.join("."), code: e.code ?? "invalid", message: e.message ?? "Invalid value" };
    });
  }
}

/** The request never produced an HTTP response (offline, connection reset, response lost). */
export class NetworkError extends Error {
  constructor(cause?: unknown) {
    super("Could not reach the server.");
    this.name = "NetworkError";
    this.cause = cause;
  }
}

/**
 * RFC 4122 version 4 UUID. `crypto.randomUUID` only exists in secure contexts, so plain
 * `http://<LAN-IP>` (spec degraded mode) needs `getRandomValues`, which is always available.
 */
export function newUuid(): string {
  const c = globalThis.crypto;
  if (typeof c.randomUUID === "function") return c.randomUUID();
  const b = c.getRandomValues(new Uint8Array(16));
  b[6] = (b[6]! & 0x0f) | 0x40; // version 4
  b[8] = (b[8]! & 0x3f) | 0x80; // variant 10xx
  const h = Array.from(b, (x) => x.toString(16).padStart(2, "0"));
  return `${h.slice(0, 4).join("")}-${h.slice(4, 6).join("")}-${h.slice(6, 8).join("")}-${h.slice(8, 10).join("")}-${h.slice(10).join("")}`;
}

let csrfToken: string | null = null;
export function setCsrfToken(token: string | null): void {
  csrfToken = token;
}
export function getCsrfToken(): string | null {
  return csrfToken;
}

let onUnauthorized: (() => void) | null = null;
/** Called on a 401 from any route except login/setup (session expired). */
export function setUnauthorizedHandler(fn: (() => void) | null): void {
  onUnauthorized = fn;
}

/**
 * `400 HOST_NOT_ALLOWED` (api-contract section 3): the server no longer answers at the address in the
 * address bar (for example it was just removed under Settings → Other addresses). Every later request
 * fails the same way, so the app says so once, app-wide, instead of each page's generic error.
 */
let hostBlocked = false;
const hostBlockedListeners = new Set<() => void>();
export function subscribeHostBlocked(fn: () => void): () => void {
  hostBlockedListeners.add(fn);
  return () => hostBlockedListeners.delete(fn);
}
export function isHostBlocked(): boolean {
  return hostBlocked;
}
export function setHostBlocked(value: boolean): void {
  if (hostBlocked === value) return;
  hostBlocked = value;
  for (const fn of hostBlockedListeners) fn();
}
/** Tests start each render with the address allowed. */
export function resetHostBlocked(): void {
  setHostBlocked(false);
}

/** For callers outside openapi-fetch (image upload) that see a 401. */
export function notifyUnauthorized(): void {
  onUnauthorized?.();
}

const UNSAFE = new Set(["POST", "PUT", "PATCH", "DELETE"]);
/**
 * Routes that must not carry Idempotency-Key (contract section 5), including the password-bearing
 * `POST /users` and `POST /auth/password` (section 12, A20). `PATCH /users/{id}` is idempotent as usual.
 */
const NO_IDEMPOTENCY = ["/api/v1/setup", "/api/v1/auth/login", "/api/v1/auth/logout", "/api/v1/users", "/api/v1/auth/password", "/api/v1/agent-tokens"];
/** Secret-bearing routes with a path parameter (contract section 5): token rotation, provider keys. */
const NO_IDEMPOTENCY_PATTERNS = [/^\/api\/v1\/agent-tokens\/[^/]+\/rotate$/, /^\/api\/v1\/settings\/providers\/[^/]+\/credential$/];

function pathOf(url: string): string {
  return new URL(url, "http://localhost").pathname;
}

function refusesIdempotency(path: string): boolean {
  return NO_IDEMPOTENCY.includes(path) || NO_IDEMPOTENCY_PATTERNS.some((p) => p.test(path));
}

const middleware: Middleware = {
  onRequest({ request }) {
    if (UNSAFE.has(request.method)) {
      if (csrfToken) request.headers.set("X-CSRF-Token", csrfToken);
      if (!refusesIdempotency(pathOf(request.url)) && !request.headers.has("Idempotency-Key")) {
        request.headers.set("Idempotency-Key", newUuid());
      }
    }
    return request;
  },
  async onResponse({ response, request }) {
    if (response.ok) return undefined;
    let envelope: Schemas["ErrorEnvelope"]["error"] | null = null;
    try {
      const body = (await response.clone().json()) as Partial<Schemas["ErrorEnvelope"]>;
      envelope = body.error ?? null;
    } catch {
      /* non-JSON error body (proxy page etc.) */
    }
    const path = pathOf(request.url);
    if (response.status === 400 && envelope?.code === "HOST_NOT_ALLOWED") setHostBlocked(true);
    if (response.status === 401 && path !== "/api/v1/auth/login" && path !== "/api/v1/setup" && path !== "/api/v1/auth/me") {
      onUnauthorized?.();
    }
    const ra = Number(response.headers.get("Retry-After"));
    throw new ApiError(response.status, envelope, response.statusText, Number.isFinite(ra) && ra > 0 ? ra : null);
  },
};

/** Re-read the CSRF token from `/auth/me` (e.g. after a re-login in another tab). */
export async function refreshCsrfToken(previous: string | null, signal?: AbortSignal): Promise<boolean> {
  try {
    const res = await globalThis.fetch(new Request(new URL("/api/v1/auth/me", baseUrl()), { credentials: "same-origin", signal }));
    if (!res.ok) return false;
    const body = (await res.json()) as { csrf_token?: string | null };
    if (!body.csrf_token || body.csrf_token === previous) return false;
    csrfToken = body.csrf_token;
    return true;
  } catch {
    return false;
  }
}

function baseUrl(): string {
  return typeof location === "undefined" ? "http://localhost" : location.origin;
}

/**
 * Network failures become `NetworkError`; one 403 CSRF_FAILED on an unsafe request triggers a single
 * token refresh and one retry (same Idempotency-Key, so a replay can never double-apply).
 */
async function sendWithCsrfRetry(request: Request): Promise<Response> {
  const spare = UNSAFE.has(request.method) ? request.clone() : null;
  let res: Response;
  try {
    res = await globalThis.fetch(request);
  } catch (e) {
    throw new NetworkError(e);
  }
  if (res.status !== 403 || !spare) return res;
  let code: string | undefined;
  try {
    code = ((await res.clone().json()) as Partial<Schemas["ErrorEnvelope"]>).error?.code;
  } catch {
    return res;
  }
  if (code !== "CSRF_FAILED" || !(await refreshCsrfToken(request.headers.get("X-CSRF-Token"), request.signal))) return res;
  spare.headers.set("X-CSRF-Token", csrfToken!);
  try {
    return await globalThis.fetch(spare);
  } catch (e) {
    throw new NetworkError(e);
  }
}

/** Longest `Retry-After` the client waits out by itself before giving the error to the page. */
const MAX_AUTO_RETRY_SECONDS = 15;

/** How the one automatic retry waits (tests replace `sleep`). */
export const retryTiming = {
  sleep: (ms: number): Promise<void> => new Promise((resolve) => setTimeout(resolve, ms)),
};

/**
 * Seconds to wait before retrying a 503 that says "try again in a moment": a backup holding
 * writes (`MAINTENANCE_IN_PROGRESS`) or the database write lock held too long
 * (`STORAGE_UNAVAILABLE`, `reason: database_busy`). Null for any other response.
 */
async function transientRetryAfter(res: Response): Promise<number | null> {
  if (res.status !== 503) return null;
  const seconds = Number(res.headers.get("Retry-After"));
  if (!Number.isFinite(seconds) || seconds <= 0 || seconds > MAX_AUTO_RETRY_SECONDS) return null;
  try {
    const error = ((await res.clone().json()) as Partial<Schemas["ErrorEnvelope"]>).error;
    const reason = (error?.details as Record<string, unknown> | null | undefined)?.["reason"];
    if (error?.code === "MAINTENANCE_IN_PROGRESS" || (error?.code === "STORAGE_UNAVAILABLE" && reason === "database_busy")) {
      return seconds;
    }
  } catch {
    /* not our error envelope */
  }
  return null;
}

/**
 * A change that carries an `Idempotency-Key` and gets one of those 503s is retried **once**,
 * after `Retry-After`, with the same key (so it can never apply twice). Nothing was stored by
 * the refused attempt (api-contract section 3). A second refusal goes to the page as usual.
 */
async function sendWithRetries(request: Request): Promise<Response> {
  const spare = UNSAFE.has(request.method) && request.headers.has("Idempotency-Key") ? request.clone() : null;
  const res = await sendWithCsrfRetry(request);
  if (!spare) return res;
  const wait = await transientRetryAfter(res);
  if (wait === null) return res;
  await retryTiming.sleep(wait * 1000);
  if (csrfToken) spare.headers.set("X-CSRF-Token", csrfToken); // a CSRF refresh may have happened
  return sendWithCsrfRetry(spare);
}

export const api = createClient<paths>({
  // Absolute same-origin base: identical in browsers, and lets Node-based Request parse it in tests.
  baseUrl: typeof location === "undefined" ? "" : location.origin,
  credentials: "same-origin",
  // Resolve fetch lazily so tests can stub globalThis.fetch.
  fetch: sendWithRetries,
});
api.use(middleware);

/** openapi-fetch returns `{data?, error?}`; the middleware throws for errors, so data is present. */
export async function ok<T>(p: Promise<{ data?: T }>): Promise<T> {
  const { data } = await p;
  return data as T;
}

/** Quote a revision for If-Match: `"<revision>"`. */
export function ifMatch(revision: number): { "If-Match": string } {
  return { "If-Match": `"${revision}"` };
}

/** Generic, actionable text for any failure that is not a typed API error. */
export const NETWORK_ERROR_MESSAGE =
  "Could not reach the server, so it is unclear whether your change was saved. Check your connection and press the button again; repeating it will not create a duplicate.";

/**
 * One idempotency key per logical submission: the same payload retried reuses the key,
 * a changed payload or a success starts a new one.
 */
export class SubmissionKey {
  private fingerprint: string | null = null;
  private key: string | null = null;
  for(payload: unknown): { "Idempotency-Key": string } {
    const fp = JSON.stringify(payload);
    if (this.key === null || fp !== this.fingerprint) {
      this.key = newUuid();
      this.fingerprint = fp;
    }
    return { "Idempotency-Key": this.key };
  }
  reset(): void {
    this.key = null;
    this.fingerprint = null;
  }
}
