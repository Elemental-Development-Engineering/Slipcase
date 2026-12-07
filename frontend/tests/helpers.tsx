import { render, screen } from "@testing-library/react";
import type { UserEvent } from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { vi } from "vitest";
import { App } from "@/app/App";
import { resetHostBlocked, setCsrfToken, type Schemas } from "@/lib/api/client";
import { referenceData } from "./fixtures";

export interface RecordedCall {
  method: string;
  path: string;
  query: URLSearchParams;
  headers: Headers;
  body: unknown;
}

export interface MockReply {
  status?: number;
  body?: unknown;
  headers?: Record<string, string>;
}

type Handler = MockReply | ((call: RecordedCall) => MockReply);

/** Stub global fetch with a `"METHOD /path"` -> reply table. Unmatched calls fail the test loudly. */
export function mockApi(routes: Record<string, Handler>) {
  const calls: RecordedCall[] = [];
  const table = new Map(Object.entries(routes));
  const fn = vi.fn(async (input: Request | string) => {
    const req = input instanceof Request ? input : new Request(input);
    const url = new URL(req.url, "http://localhost");
    let body: unknown = undefined;
    if ((req.headers.get("content-type") ?? "").startsWith("multipart/form-data")) {
      // A multipart body (a photo analysis, see nodeMultipart): text parts as strings, a file as {name, size, type}.
      // Read from the FormData itself: streaming a Node File back out of a Request can stall under jsdom.
      const form = lastForm ?? (await req.clone().formData());
      lastForm = null;
      body = Object.fromEntries([...form.entries()].map(([k, v]) => [k, typeof v === "string" ? v : { name: v.name, size: v.size, type: v.type }]));
    } else {
      const text = await req.clone().text();
      if (text) body = JSON.parse(text);
    }
    const call: RecordedCall = { method: req.method, path: url.pathname, query: url.searchParams, headers: req.headers, body };
    calls.push(call);
    const handler = table.get(`${req.method} ${url.pathname}`);
    if (!handler) throw new Error(`Unmocked request: ${req.method} ${url.pathname}`);
    const reply = typeof handler === "function" ? handler(call) : handler;
    const status = reply.status ?? 200;
    return new Response(status === 204 ? null : JSON.stringify(reply.body ?? {}), {
      status,
      headers: { "Content-Type": "application/json", ...reply.headers },
    });
  });
  vi.stubGlobal("fetch", fn);
  return {
    calls,
    set(key: string, h: Handler) {
      table.set(key, h);
    },
    callsTo: (key: string) => calls.filter((c) => `${c.method} ${c.path}` === key),
  };
}

/** The FormData most recently built under nodeMultipart (one multipart request at a time). */
let lastForm: FormData | null = null;
const remember = (f: FormData) => {
  lastForm = f;
};

/**
 * Let a test post a multipart body through the fetch stub. Node's Request cannot serialise jsdom's
 * FormData or File, so this swaps in (a recording subclass of) Node's FormData for the test and
 * returns a factory for Node Files; mockApi then records the parts. Call `vi.unstubAllGlobals()` after.
 */
export async function nodeMultipart() {
  const probe = await new Response("a=1", { headers: { "Content-Type": "application/x-www-form-urlencoded" } }).formData();
  const NodeFormData = probe.constructor as typeof FormData;
  lastForm = null;
  vi.stubGlobal(
    "FormData",
    class RecordingFormData extends NodeFormData {
      constructor() {
        super();
        remember(this);
      }
    },
  );
  const { File: NodeFile } = await import("node:buffer");
  return (bytes: Uint8Array<ArrayBuffer>, name: string, type: string) => new NodeFile([bytes], name, { type }) as unknown as File;
}

export function renderApp(route: string) {
  setCsrfToken(null);
  resetHostBlocked();
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  const result = render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[route]}>
        <App />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  /** `qc` lets a test refetch as a background refresh would. */
  return Object.assign(result, { qc });
}

export const adminUser = { id: "u1", username: "ada", display_name: "Ada", role: "admin" as const, can_review: false, person_id: "p1" };

export const meBody = {
  actor: { kind: "user", id: "u1", label: "user:ada" },
  user: adminUser,
  csrf_token: "csrf-abc",
  effective_scopes: ["catalog:read", "catalog:write", "admin"],
  profiles: [],
};

export function apiError(status: number, code: string, message: string, details: Record<string, unknown> = {}): MockReply {
  return { status, body: { error: { code, message, details, hint: null, request_id: "req_1" } } };
}

/** Real `GET /settings` shape (SettingsResponse): one object per setting, not an `items` list. */
export function settingsBody(baseUrl: string | null, source: "env" | "database" | "default" | "unset" = "default") {
  return {
    base_url: { value: baseUrl, source, read_only: source === "env", env_var: "BASE_URL" },
    timezone: { value: "UTC", source: "default", read_only: false, env_var: "TZ" },
    mcp_enabled: { value: false, source: "default", read_only: false, env_var: "MCP_ENABLED" },
    ai_enabled: { value: false, source: "default", read_only: false, env_var: "AI_ENABLED" },
    allowed_hosts: { value: [] as string[], source: "default" as "default" | "database", env_value: [] as string[], env_var: "ALLOWED_HOSTS", https_hosts: [] as string[] },
    ai: {
      enabled: false, usable: false, reason: "disabled" as const, endpoint_host: null, endpoint_scheme: null, endpoint_port: null, model: null,
      api_key_configured: false, api_key_env: null, image_transfer: "confirm" as const, max_image_bytes: 4194304, timeout_seconds: 60,
      allow_private_endpoint: false, response_format: "json_schema" as const, read_only: true as const, warnings: [],
    } as Schemas["AiSettingView"],
    first_run_exemption: false,
    providers: [
      {
        name: "openlibrary", display_name: "Open Library", media_types: ["BOOK"], enabled: true, source: "database" as const,
        read_only: false, env_var: "PROVIDERS_ENABLED", credentials_required: false, credentials_env: null, credentials_configured: true, credentials_source: null,
        usable: true, reason: null, attribution: "Data from Open Library (openlibrary.org)", terms_url: "https://openlibrary.org/developers/api",
      },
      {
        name: "tmdb", display_name: "The Movie Database (TMDB)", media_types: ["FILM", "TV_SERIES"], enabled: false, source: "default" as const,
        read_only: false, env_var: "PROVIDERS_ENABLED", credentials_required: true, credentials_env: "TMDB_API_KEY", credentials_configured: false, credentials_source: null,
        usable: false, reason: "not_enabled" as const, attribution: "This product uses the TMDB API but is not endorsed or certified by TMDB.",
        terms_url: "https://www.themoviedb.org/api-terms-of-use",
      },
    ] as Schemas["ProviderSetting"][],
  };
}

export const aiStatusOff = { enabled: false, usable: false, reason: "disabled", endpoint_host: null, model: null, image_transfer: "confirm", max_image_bytes: 4194304, plain_http: false, notice: "AI assistance is off." };

/** `GET /api/v1/admin/backups` (api-contract §15.1): no backup yet, daily, keep 7. */
export function backupStatus(over: Partial<Schemas["BackupStatus"]> = {}): Schemas["BackupStatus"] {
  return {
    destination: "/backups",
    shares_data_disk: false,
    schedule: "daily",
    schedule_source: "default",
    retention: 7,
    retention_source: "default",
    next_due_at: null,
    maintenance_in_progress: false,
    active: null,
    last_success: null,
    last_failure: null,
    archives: [],
    archive_count: 0,
    warnings: [],
    ...over,
  };
}

export const loggedIn: Record<string, Handler> = {
  "GET /api/v1/reference-data": { body: referenceData() },
  "GET /api/v1/series-groups": { body: { items: [], total: 0, limit: 200, offset: 0 } },
  "GET /api/v1/locations": { body: { items: [], total: 0, limit: 200, offset: 0 } },
  "GET /api/v1/digital-providers": { body: { items: [], total: 0, limit: 200, offset: 0 } },
  "GET /api/v1/media-formats": { body: { items: [], total: 0, limit: 200, offset: 0 } },
  "GET /api/v1/setup": { body: { setup_required: false } },
  "GET /api/v1/connection": { body: { auto_https: false, https_port: null } },
  "GET /api/v1/auth/me": { body: meBody },
  "GET /api/v1/ai/status": { body: aiStatusOff },
  "GET /api/v1/settings": { body: settingsBody("https://catalog.example.lan", "database") },
  "GET /api/v1/admin/backups": { body: backupStatus() },
};

type SettingsView = ReturnType<typeof settingsBody>;
type ProviderView = SettingsView["providers"][number];

function providerState(p: ProviderView): ProviderView {
  const reason = !p.enabled ? "not_enabled" : p.credentials_configured ? null : "missing_credentials";
  return { ...p, reason, usable: reason === null };
}

/**
 * The settings routes as the server behaves (api-contract §7, §8.24): a write changes what the next
 * `GET /api/v1/settings` returns. PATCH stores `timezone`, `base_url`, `allowed_hosts` and provider
 * switches (read-only ones refused like the server); PUT of the first key switches a provider on
 * unless PROVIDERS_ENABLED rules; DELETE of the key switches it off. `put` replaces the PUT reply
 * (for a refusal or a KEY_NOT_CHECKED warning) and still applies the save when it is a 200.
 */
export function settingsServer(initial: SettingsView = settingsBody("https://catalog.example.lan", "database")) {
  let state: SettingsView = structuredClone(initial);
  const reply = (warnings: Record<string, unknown>[] = []) => ({ body: { ...state, warnings } });
  const setKey = (name: string, configured: boolean) => {
    state = {
      ...state,
      providers: state.providers.map((p) => {
        if (p.name !== name) return p;
        const first = configured && !p.credentials_configured;
        const switched = p.read_only ? p.enabled : first ? true : configured ? p.enabled : false;
        const source = switched !== p.enabled ? ("database" as const) : p.source;
        return providerState({ ...p, credentials_configured: configured, credentials_source: configured ? "settings" : null, enabled: switched, source });
      }),
    };
  };
  let keyCheck: "valid" | "rejected" | "unchecked" = "valid";
  return {
    get state() {
      return state;
    },
    /** Replace the PUT credential outcome: `"rejected"` (422 invalid_credentials) or `"unchecked"` (200 + KEY_NOT_CHECKED). */
    set keyCheck(value: "valid" | "rejected" | "unchecked") {
      keyCheck = value;
    },
    routes: {
      "GET /api/v1/settings": () => ({ body: state }),
      "PATCH /api/v1/settings": (call: RecordedCall) => {
        const b = call.body as Record<string, unknown>;
        if ("timezone" in b) state = { ...state, timezone: { ...state.timezone, value: b["timezone"] as string, source: "database" } };
        if ("base_url" in b) state = { ...state, base_url: { ...state.base_url, value: b["base_url"] as string | null, source: "database" } };
        if ("allowed_hosts" in b) state = { ...state, allowed_hosts: { ...state.allowed_hosts, value: b["allowed_hosts"] as string[], source: "database" } };
        const providers = b["providers"] as Record<string, { enabled: boolean }> | undefined;
        if (providers) {
          state = { ...state, providers: state.providers.map((p) => (providers[p.name] ? providerState({ ...p, enabled: providers[p.name]!.enabled, source: "database" }) : p)) };
        }
        return reply();
      },
      "PUT /api/v1/settings/providers/tmdb/credential": () => {
        if (keyCheck === "rejected") {
          return apiError(422, "VALIDATION_FAILED", "The request is not valid.", {
            reason: "validation",
            errors: [{ loc: ["body", "api_key"], code: "invalid_credentials", message: "TMDB refused this key. Check that you copied the whole API key (v3) or API Read Access Token (v4) from your TMDB account settings." }],
          });
        }
        setKey("tmdb", true);
        return keyCheck === "unchecked"
          ? reply([{ code: "KEY_NOT_CHECKED", message: "The key was saved but could not be checked, because TMDB did not answer. If lookups later say the key was refused, paste it again.", details: { provider: "tmdb", reason: "unreachable" } }])
          : reply();
      },
      "DELETE /api/v1/settings/providers/tmdb/credential": () => {
        setKey("tmdb", false);
        return reply();
      },
    } satisfies Record<string, Handler>,
  };
}

/** Open the header's compact "More" menu (Places, Settings, Account). */
export async function openMore(user: UserEvent) {
  await user.click(await screen.findByRole("button", { name: "More" }));
}
