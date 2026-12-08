import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { apiError, loggedIn, meBody, mockApi, renderApp, settingsBody } from "./helpers";
import { releaseDetail, workDetail } from "./fixtures";
import { api as client, getCsrfToken, newUuid, ok, retryTiming } from "@/lib/api/client";

const UUID_V4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

const entry = {
  status: 201,
  body: {
    work: { id: "w1", type: "BOOK", title: "Dune", metadata_state: "PROVISIONAL", revision: 1, ui_url: "/works/w1" },
    release: { id: "r1", label: "Paperback", metadata_state: "PROVISIONAL", revision: 1, ui_url: "/releases/r1" },
    holding: { id: "h1", ownership_kind: "PHYSICAL", status: "OWNED", revision: 1, ui_url: "/holdings/h1" },
    created: { work: true, release: true, holding: true },
    warnings: [],
  },
};
const lost = (): never => {
  throw new TypeError("Failed to fetch");
};

afterEach(() => vi.unstubAllGlobals());

describe("R1-04 UUID fallback outside secure contexts", () => {
  it("produces RFC 4122 v4 UUIDs with getRandomValues when randomUUID is missing", () => {
    const real = globalThis.crypto;
    vi.stubGlobal("crypto", { getRandomValues: real.getRandomValues.bind(real) });
    expect((globalThis.crypto as Crypto).randomUUID).toBeUndefined();
    const ids = new Set(Array.from({ length: 50 }, newUuid));
    expect(ids.size).toBe(50);
    for (const id of ids) expect(id).toMatch(UUID_V4);
  });

  it("sets version and variant bits even for all-ones and all-zeros entropy", () => {
    for (const fill of [0x00, 0xff]) {
      vi.stubGlobal("crypto", { getRandomValues: (a: Uint8Array) => a.fill(fill) });
      expect(newUuid()).toMatch(UUID_V4);
    }
  });

  it("a write still sends an Idempotency-Key with randomUUID deleted", async () => {
    const real = globalThis.crypto;
    const api = mockApi({ ...loggedIn, "POST /api/v1/catalog-entries": entry });
    vi.stubGlobal("crypto", { getRandomValues: real.getRandomValues.bind(real) });
    const user = userEvent.setup();
    renderApp("/add");
    await user.type(await screen.findByLabelText("Title"), "Dune");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("heading", { name: "Added" })).toBeInTheDocument();
    expect(api.callsTo("POST /api/v1/catalog-entries")[0]!.headers.get("Idempotency-Key")).toMatch(UUID_V4);
  });
});

describe("R1-08 network failures and idempotency keys", () => {
  it("Add: shows a network error, reuses the key on retry, new key for a changed payload and after success", async () => {
    let fail = true;
    const api = mockApi({
      ...loggedIn,
      "POST /api/v1/catalog-entries": () => (fail ? lost() : entry),
    });
    const user = userEvent.setup();
    renderApp("/add");
    await user.type(await screen.findByLabelText("Title"), "Dune");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText(/Could not reach the server/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/catalog-entries")).toHaveLength(2));
    const [a, b] = api.callsTo("POST /api/v1/catalog-entries");
    expect(b!.headers.get("Idempotency-Key")).toBe(a!.headers.get("Idempotency-Key"));

    // Changed payload: new key.
    await user.type(screen.getByLabelText("Title"), "!");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/catalog-entries")).toHaveLength(3));
    const c = api.callsTo("POST /api/v1/catalog-entries")[2]!;
    expect(c.headers.get("Idempotency-Key")).not.toBe(a!.headers.get("Idempotency-Key"));

    // Same payload retried until success keeps the key; the next submission after success gets a new one.
    fail = false;
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("heading", { name: "Added" })).toBeInTheDocument();
    const d = api.callsTo("POST /api/v1/catalog-entries")[3]!;
    expect(d.headers.get("Idempotency-Key")).toBe(c.headers.get("Idempotency-Key"));
    await user.click(screen.getByRole("button", { name: "Add another" }));
    await user.type(screen.getByLabelText("Title"), "Dune!");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await screen.findByRole("heading", { name: "Added" });
    const e = api.callsTo("POST /api/v1/catalog-entries")[4]!;
    expect(e.headers.get("Idempotency-Key")).not.toBe(d.headers.get("Idempotency-Key"));
  });

  describe("work detail forms", () => {
    const baseWork = workDetail();
    const release = releaseDetail();
    const routes = { ...loggedIn, "GET /api/v1/works/w1": { body: baseWork }, "GET /api/v1/releases/r1": { body: release } };

    it("Edit work: network error is shown and the retry carries the same key", async () => {
      let fail = true;
      const api = mockApi({ ...routes, "PATCH /api/v1/works/w1": () => (fail ? lost() : { body: { ...baseWork, title: "X", revision: 3 } }) });
      const user = userEvent.setup();
      renderApp("/works/w1");
      await user.click(await screen.findByRole("button", { name: "Edit work" }));
      const form = screen.getByRole("form", { name: "Edit work" });
      await user.type(within(form).getByLabelText("Title"), "!");
      await user.click(within(form).getByRole("button", { name: "Save changes" }));
      expect(await screen.findByText(/Could not reach the server/)).toBeInTheDocument();
      fail = false;
      await user.click(within(form).getByRole("button", { name: "Save changes" }));
      await waitFor(() => expect(api.callsTo("PATCH /api/v1/works/w1")).toHaveLength(2));
      const [a, b] = api.callsTo("PATCH /api/v1/works/w1");
      expect(a!.headers.get("Idempotency-Key")).toMatch(UUID_V4);
      expect(b!.headers.get("Idempotency-Key")).toBe(a!.headers.get("Idempotency-Key"));
    });

    it("Add copy: network error shown, retry reuses the key", async () => {
      let fail = true;
      const api = mockApi({
        ...routes,
        "POST /api/v1/holdings": () => (fail ? lost() : { status: 201, body: { id: "h9", warnings: [] } }),
      });
      const user = userEvent.setup();
      renderApp("/works/w1");
      await user.click(await screen.findByRole("tab", { name: /^Editions/ }));
      await user.click(screen.getByRole("button", { name: "Add another copy" }));
      const form = screen.getByRole("form", { name: "Add a copy" });
      await user.click(within(form).getByRole("button", { name: "Add copy" }));
      expect(await screen.findByText(/Could not reach the server/)).toBeInTheDocument();
      fail = false;
      await user.click(within(form).getByRole("button", { name: "Add copy" }));
      await waitFor(() => expect(api.callsTo("POST /api/v1/holdings")).toHaveLength(2));
      const [a, b] = api.callsTo("POST /api/v1/holdings");
      expect(b!.headers.get("Idempotency-Key")).toBe(a!.headers.get("Idempotency-Key"));
    });

    it("Edit release: invalid year blocks the request and shows a field error; empty clears with null", async () => {
      const api = mockApi({ ...routes, "PATCH /api/v1/releases/r1": { body: { ...release, release_year: null, revision: 2 } } });
      const user = userEvent.setup();
      renderApp("/releases/r1");
      await user.click(await screen.findByRole("button", { name: "Edit release" }));
      const year = screen.getByLabelText("Edition year");
      await user.clear(year);
      await user.type(year, "19x4");
      await user.click(screen.getByRole("button", { name: "Save changes" }));
      expect(await screen.findByText(/whole year between 1 and 9999/)).toBeInTheDocument();
      expect(api.callsTo("PATCH /api/v1/releases/r1")).toHaveLength(0);

      await user.clear(year);
      await user.click(screen.getByRole("button", { name: "Save changes" }));
      await waitFor(() => expect(api.callsTo("PATCH /api/v1/releases/r1")).toHaveLength(1));
      expect(api.callsTo("PATCH /api/v1/releases/r1")[0]!.body).toEqual({ release_year: null });
    });

    it("Edit work: invalid year never sends null; out-of-range is rejected; valid edit sends the number", async () => {
      const api = mockApi({ ...routes, "PATCH /api/v1/works/w1": { body: { ...baseWork, original_year: 2001, revision: 3 } } });
      const user = userEvent.setup();
      renderApp("/works/w1");
      await user.click(await screen.findByRole("button", { name: "Edit work" }));
      const year = screen.getByLabelText("Year");
      for (const bad of ["abc", "0", "10000", "19.5", "-4"]) {
        await user.clear(year);
        await user.type(year, bad);
        await user.click(screen.getByRole("button", { name: "Save changes" }));
        expect(await screen.findByText(/whole year between 1 and 9999/)).toBeInTheDocument();
      }
      expect(api.callsTo("PATCH /api/v1/works/w1")).toHaveLength(0);
      await user.clear(year);
      await user.type(year, "2001");
      await user.click(screen.getByRole("button", { name: "Save changes" }));
      await waitFor(() => expect(api.callsTo("PATCH /api/v1/works/w1")).toHaveLength(1));
      expect(api.callsTo("PATCH /api/v1/works/w1")[0]!.body).toEqual({ original_year: 2001 });
    });
  });

  it("Settings: network error shown, retry reuses the key", async () => {
    let fail = true;
    const api = mockApi({
      ...loggedIn,
      "GET /api/v1/settings": { body: settingsBody(null, "unset") },
      "PATCH /api/v1/settings": () => (fail ? lost() : { body: { ...settingsBody("https://x.example.org", "database"), warnings: [] } }),
    });
    const user = userEvent.setup();
    renderApp("/settings");
    await screen.findByLabelText("Base URL");
    await user.click(screen.getByRole("button", { name: "Save base URL" }));
    expect(await screen.findByText(/Could not reach the server/)).toBeInTheDocument();
    fail = false;
    await user.click(screen.getByRole("button", { name: "Save base URL" }));
    expect(await screen.findByText("Base URL saved.")).toBeInTheDocument();
    const [a, b] = api.callsTo("PATCH /api/v1/settings");
    expect(b!.headers.get("Idempotency-Key")).toBe(a!.headers.get("Idempotency-Key"));
  });

  it("Login shows the network error instead of throwing", async () => {
    mockApi({
      "GET /api/v1/setup": { body: { setup_required: false } },
      "GET /api/v1/auth/me": apiError(401, "UNAUTHENTICATED", "no", { reason: "missing" }),
      "POST /api/v1/auth/login": () => lost(),
    });
    const user = userEvent.setup();
    renderApp("/login");
    await user.type(await screen.findByLabelText("Username"), "ada");
    await user.type(screen.getByLabelText("Password"), "pw");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByText(/Could not reach the server/)).toBeInTheDocument();
  });

  it("Setup shows the network error", async () => {
    mockApi({
      "GET /api/v1/setup": { body: { setup_required: true } },
      "GET /api/v1/auth/me": apiError(401, "UNAUTHENTICATED", "no", { reason: "missing" }),
      "POST /api/v1/setup": () => lost(),
    });
    const user = userEvent.setup();
    renderApp("/setup");
    await user.type(await screen.findByLabelText("Setup code"), "7KQ2-M9XA-4VTD");
    await user.type(screen.getByLabelText("Display name"), "Ada");
    await user.type(screen.getByLabelText("Username"), "ada");
    await user.type(screen.getByLabelText("Password"), "correct horse battery staple");
    await user.click(screen.getByRole("button", { name: "Create account" }));
    expect(await screen.findByText(/Could not reach the server/)).toBeInTheDocument();
  });
});

describe("R1-09 Add page year validation", () => {
  it("blocks a non-numeric year with a field error and sends nothing", async () => {
    const api = mockApi({ ...loggedIn, "POST /api/v1/catalog-entries": entry });
    const user = userEvent.setup();
    renderApp("/add");
    await user.type(await screen.findByLabelText("Title"), "Dune");
    await user.click(screen.getByRole("button", { name: /^Edition & series details/ }));
    await user.type(screen.getByLabelText(/Year first published/), "nineteen");
    await user.type(screen.getByLabelText("Edition year"), "12345");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findAllByText(/whole year between 1 and 9999/)).toHaveLength(2);
    expect(api.callsTo("POST /api/v1/catalog-entries")).toHaveLength(0);

    await user.clear(screen.getByLabelText(/Year first published/));
    await user.type(screen.getByLabelText(/Year first published/), "1965");
    await user.clear(screen.getByLabelText("Edition year"));
    await user.click(screen.getByRole("button", { name: "Save" }));
    await screen.findByRole("heading", { name: "Added" });
    const body = api.callsTo("POST /api/v1/catalog-entries")[0]!.body as { work: Record<string, unknown>; release: Record<string, unknown> };
    expect(body.work["original_year"]).toBe(1965);
    expect("release_year" in body.release).toBe(false);
  });
});

describe("R1-22 CSRF refresh and setup notice", () => {
  it("on 403 CSRF_FAILED refetches /auth/me once and retries once with the new token and same key", async () => {
    let me: typeof meBody = meBody;
    const api = mockApi({
      ...loggedIn,
      "GET /api/v1/auth/me": () => ({ body: me }),
      "POST /api/v1/catalog-entries": (c) =>
        c.headers.get("X-CSRF-Token") === "csrf-new" ? entry : apiError(403, "CSRF_FAILED", "Bad token.", { reason: "mismatch" }),
    });
    const user = userEvent.setup();
    renderApp("/add");
    await user.type(await screen.findByLabelText("Title"), "Dune");
    me = { ...meBody, csrf_token: "csrf-new" };
    const meCalls = api.callsTo("GET /api/v1/auth/me").length;
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("heading", { name: "Added" })).toBeInTheDocument();

    expect(api.callsTo("GET /api/v1/auth/me").length).toBe(meCalls + 1);
    const posts = api.callsTo("POST /api/v1/catalog-entries");
    expect(posts).toHaveLength(2);
    expect(posts[0]!.headers.get("X-CSRF-Token")).toBe("csrf-abc");
    expect(posts[1]!.headers.get("X-CSRF-Token")).toBe("csrf-new");
    expect(posts[1]!.headers.get("Idempotency-Key")).toBe(posts[0]!.headers.get("Idempotency-Key"));
    expect(getCsrfToken()).toBe("csrf-new");
  });

  it("retries only once: a persistent CSRF_FAILED surfaces as an error", async () => {
    let n = 0;
    const api = mockApi({
      ...loggedIn,
      "GET /api/v1/auth/me": () => ({ body: { ...meBody, csrf_token: `csrf-${++n}` } }),
      "POST /api/v1/catalog-entries": apiError(403, "CSRF_FAILED", "Bad token.", { reason: "origin" }),
    });
    const user = userEvent.setup();
    renderApp("/add");
    await user.type(await screen.findByLabelText("Title"), "Dune");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Bad token.")).toBeInTheDocument();
    expect(api.callsTo("POST /api/v1/catalog-entries")).toHaveLength(2);
  });

  it("setup done screen shows notice.base_url when present", async () => {
    let authed = false;
    mockApi({
      "GET /api/v1/setup": { body: { setup_required: true } },
      "GET /api/v1/auth/me": () => (authed ? { body: meBody } : apiError(401, "UNAUTHENTICATED", "no", { reason: "missing" })),
      "GET /api/v1/settings": loggedIn["GET /api/v1/settings"]!,
      "POST /api/v1/setup": () => {
        authed = true;
        return {
          status: 201,
          body: {
            user: meBody.user,
            csrf_token: "csrf-abc",
            warnings: [],
            notice: { code: "BASE_URL_DERIVED", base_url: "http://192.168.1.20:8080" },
            session: { idle_expires_at: "2026-12-07T00:00:00Z", absolute_expires_at: "2027-02-05T00:00:00Z" },
          },
        };
      },
    });
    const user = userEvent.setup();
    renderApp("/setup");
    await user.type(await screen.findByLabelText("Setup code"), "7KQ2-M9XA-4VTD");
    await user.type(screen.getByLabelText("Display name"), "Ada");
    await user.type(screen.getByLabelText("Username"), "ada");
    await user.type(screen.getByLabelText("Password"), "correct horse battery staple");
    await user.clear(screen.getByLabelText(/Base URL/));
    await user.click(screen.getByRole("button", { name: "Create account" }));
    expect(await screen.findByText("http://192.168.1.20:8080")).toBeInTheDocument();
  });
});

describe("M8 R1A-12 one automatic retry after a transient 503", () => {
  const realSleep = retryTiming.sleep;
  afterEach(() => {
    retryTiming.sleep = realSleep;
  });

  async function save() {
    const user = userEvent.setup();
    renderApp("/add");
    await user.type(await screen.findByLabelText("Title"), "Dune");
    await user.click(screen.getByRole("button", { name: "Save" }));
  }

  it("waits out Retry-After for MAINTENANCE_IN_PROGRESS and retries once with the same key", async () => {
    const waits: number[] = [];
    retryTiming.sleep = async (ms) => {
      waits.push(ms);
    };
    let n = 0;
    const api = mockApi({
      ...loggedIn,
      "POST /api/v1/catalog-entries": () =>
        ++n === 1
          ? { ...apiError(503, "MAINTENANCE_IN_PROGRESS", "A backup is in progress.", { retry_after_seconds: 10 }), headers: { "Retry-After": "10" } }
          : entry,
    });
    await save();
    expect(await screen.findByRole("heading", { name: "Added" })).toBeInTheDocument();
    const posts = api.callsTo("POST /api/v1/catalog-entries");
    expect(posts).toHaveLength(2);
    expect(posts[1]!.headers.get("Idempotency-Key")).toBe(posts[0]!.headers.get("Idempotency-Key"));
    expect(waits).toEqual([10_000]);
  });

  it("retries database_busy once, then shows the error", async () => {
    retryTiming.sleep = async () => {};
    const api = mockApi({
      ...loggedIn,
      "POST /api/v1/catalog-entries": {
        ...apiError(503, "STORAGE_UNAVAILABLE", "The database is busy.", { reason: "database_busy" }),
        headers: { "Retry-After": "1" },
      },
    });
    await save();
    expect(await screen.findByText("The database is busy.")).toBeInTheDocument();
    expect(api.callsTo("POST /api/v1/catalog-entries")).toHaveLength(2);
  });

  it("does not retry other 503s, or without Retry-After", async () => {
    retryTiming.sleep = async () => {};
    const api = mockApi({
      ...loggedIn,
      "POST /api/v1/catalog-entries": {
        ...apiError(503, "STORAGE_UNAVAILABLE", "The disk is full.", { reason: "disk_full" }),
        headers: { "Retry-After": "1" },
      },
    });
    await save();
    expect(await screen.findByText("The disk is full.")).toBeInTheDocument();
    expect(api.callsTo("POST /api/v1/catalog-entries")).toHaveLength(1);
    api.set("POST /api/v1/catalog-entries", apiError(503, "MAINTENANCE_IN_PROGRESS", "No header."));
    await userEvent.setup().click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("No header.")).toBeInTheDocument();
    expect(api.callsTo("POST /api/v1/catalog-entries")).toHaveLength(2);
  });
});


describe("M8 R2-11 a 503 on a request without an Idempotency-Key is never retried", () => {
  const realSleep = retryTiming.sleep;
  afterEach(() => {
    retryTiming.sleep = realSleep;
  });

  const busy = (code: string, details: Record<string, unknown>) => ({
    ...apiError(503, code, "Try again shortly.", details),
    headers: { "Retry-After": "1" },
  });

  it.each([
    ["MAINTENANCE_IN_PROGRESS", { retry_after_seconds: 1 }],
    ["STORAGE_UNAVAILABLE", { reason: "database_busy" }],
  ])("login: %s goes straight to the caller, once", async (code, details) => {
    const slept: number[] = [];
    retryTiming.sleep = async (ms) => {
      slept.push(ms);
    };
    const api = mockApi({ "POST /api/v1/auth/login": busy(code, details) });
    await expect(ok(client.POST("/api/v1/auth/login", { body: { username: "ada", password: "x" } }))).rejects.toMatchObject({ status: 503, code });
    const calls = api.callsTo("POST /api/v1/auth/login");
    expect(calls).toHaveLength(1);
    expect(calls[0]!.headers.has("Idempotency-Key")).toBe(false);
    expect(slept).toEqual([]);
  });

  it("agent token create (secret-bearing, no key) is not retried either", async () => {
    retryTiming.sleep = async () => {
      throw new Error("must not wait");
    };
    const api = mockApi({ "POST /api/v1/agent-tokens": busy("MAINTENANCE_IN_PROGRESS", { retry_after_seconds: 1 }) });
    await expect(
      ok(client.POST("/api/v1/agent-tokens", { body: { name: "hermes", scopes: ["catalog:read"] } as never })),
    ).rejects.toMatchObject({ status: 503, code: "MAINTENANCE_IN_PROGRESS" });
    const calls = api.callsTo("POST /api/v1/agent-tokens");
    expect(calls).toHaveLength(1);
    expect(calls[0]!.headers.has("Idempotency-Key")).toBe(false);
  });
});
