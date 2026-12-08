import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { AuthProvider } from "@/features/auth/auth";
import { HoldingFields, emptyHoldingForm } from "@/features/library/holding-fields";
import { resetSessionForTests } from "@/features/scan/session";
import { adminUser, apiError, loggedIn, meBody, mockApi, renderApp, settingsBody, type MockReply } from "./helpers";
import { holdingView, referenceData, releaseSummary, workDetail } from "./fixtures";

vi.mock("@/lib/scanner/decoder", () => ({
  loadDecoder: async () => ({ label: "fake", native: false, decode: async () => [] }),
}));

const input = { raw: "x", symbology: null, addon: null, media_hint: null, scheme: null };
const classification = { input_scheme: "EAN_13", scheme: "ISBN_13", normalized_value: "x", validation_state: "VALID", isbn_10: null };

function resolved(over: Record<string, unknown>): MockReply {
  return {
    body: { input, classification, normalized_identifiers: [], match_status: "NONE", matches: [], candidates: [], needs_review: false, warnings: [], ...over },
  };
}

const releaseMatch = (id: string, label: string, owned: number, over: Record<string, unknown> = {}) => ({
  kind: "RELEASE",
  release_id: id,
  work_ids: ["w1"],
  label,
  metadata_state: "VERIFIED",
  confidence: "EXACT_IDENTIFIER",
  source: "local",
  identifier_id: "i1",
  scheme: "ISBN_13",
  normalized_value: "9780000000026",
  owned_holding_count: owned,
  ui_url: `https://x/releases/${id}`,
  ...over,
});

const committed = (over: Record<string, unknown> = {}): MockReply => ({
  status: 201,
  body: {
    work: { id: "w9", type: "BOOK", title: "Fresh Title", metadata_state: "PROVISIONAL", revision: 1, ui_url: "/works/w9" },
    additional_works: [],
    release: { id: "r9", label: "Paperback", metadata_state: "PROVISIONAL", revision: 1, ui_url: "/releases/r9" },
    holding: { id: "h9", ownership_kind: "PHYSICAL", status: "OWNED", revision: 1, ui_url: "/holdings/h9" },
    identifier: {},
    created: { work: true, release: true, holding: true, additional_works: [], identifier: true },
    warnings: [],
    ...over,
  },
});

async function enter(user: ReturnType<typeof userEvent.setup>, code: string) {
  const box = await screen.findByLabelText("Enter code");
  await user.clear(box);
  await user.type(box, code);
  await user.click(screen.getByRole("button", { name: "Look up" }));
}

beforeEach(() => {
  vi.spyOn(window, "isSecureContext", "get").mockReturnValue(false);
  resetSessionForTests();
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

async function openRecent(user: ReturnType<typeof userEvent.setup>, count: number) {
  await user.click(await screen.findByRole("button", { name: `Recent (${count})` }));
  const sheet = await screen.findByRole("dialog", { name: "Recent scans" });
  return within(sheet).getByTestId("recent-list");
}

describe("guided intake states", () => {
  it("shows four visually distinct states", async () => {
    const api = mockApi({ ...loggedIn, "POST /api/v1/intake/resolve": resolved({}) });
    const user = userEvent.setup();
    renderApp("/scan");
    await screen.findByLabelText("Enter code");

    api.set("POST /api/v1/intake/resolve", resolved({ match_status: "OWNED", matches: [releaseMatch("r1", "Paperback", 2)] }));
    await enter(user, "9780000000026");
    const owned = await screen.findByTestId("state-owned");
    expect(owned).toHaveTextContent("Already owned");
    expect(owned).toHaveTextContent("2 owned");
    expect(within(owned).getByRole("button", { name: "Add another copy" })).toBeInTheDocument();
    expect(within(owned).getByRole("link", { name: "Edit existing" })).toHaveAttribute("href", "/releases/r1");
    await user.click(screen.getByRole("button", { name: "Skip" }));

    api.set("POST /api/v1/intake/resolve", resolved({ match_status: "KNOWN_RELEASE", matches: [releaseMatch("r2", "Hardcover", 0)] }));
    await enter(user, "9780000000033");
    expect(await screen.findByTestId("state-known")).toHaveTextContent("Matching release");
    expect(screen.getByRole("button", { name: "Add this copy" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Skip" }));

    api.set(
      "POST /api/v1/intake/resolve",
      resolved({ match_status: "CANDIDATES", needs_review: true, matches: [{ ...releaseMatch("", "The Lantern Keeper", 0), kind: "WORK", release_id: null, work_ids: ["w1"] }] }),
    );
    await enter(user, "9780000000040");
    expect(await screen.findByTestId("state-possible")).toHaveTextContent("Possible match");
    expect(screen.getByRole("button", { name: "Add my edition to this title" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Skip" }));

    api.set("POST /api/v1/intake/resolve", resolved({}));
    await enter(user, "9780000000057");
    expect(await screen.findByTestId("state-none")).toHaveTextContent("No match");
    expect(screen.getByRole("button", { name: "Create manually" })).toBeInTheDocument();
  });

  it("explains in the No match card that online lookups are off, with a link to the settings", async () => {
    mockApi({
      ...loggedIn,
      "POST /api/v1/intake/resolve": resolved({ warnings: [{ code: "PROVIDERS_OFF", message: "m", details: { reason: "none_enabled" } }] }),
    });
    const user = userEvent.setup();
    renderApp("/scan");
    await enter(user, "9780000000057");
    const card = await screen.findByTestId("state-none");
    expect(within(card).getByTestId("providers-off")).toHaveTextContent("Online lookups are off, so only your own library was checked.");
    expect(within(card).getByRole("link", { name: "Settings → Metadata sources" })).toHaveAttribute("href", "/settings#metadata-sources");
    expect(screen.queryByText("m")).not.toBeInTheDocument();
  });

  it("says offline mode paused the lookups when the reason is offline", async () => {
    mockApi({
      ...loggedIn,
      "POST /api/v1/intake/resolve": resolved({ warnings: [{ code: "PROVIDERS_OFF", message: "m", details: { reason: "offline" } }] }),
    });
    const user = userEvent.setup();
    renderApp("/scan");
    await enter(user, "9780000000057");
    expect(await screen.findByTestId("providers-off")).toHaveTextContent("Online lookups are paused (offline mode)");
  });

  it("says TMDB refused the key, with a link to fix it, instead of the raw provider warning", async () => {
    mockApi({
      ...loggedIn,
      "POST /api/v1/intake/resolve": resolved({
        warnings: [{ code: "PROVIDER_UNAVAILABLE", message: "tmdb: The Movie Database (TMDB) refused the API key (401)", details: { provider: "tmdb", reason: "invalid_credentials" } }],
      }),
    });
    const user = userEvent.setup();
    renderApp("/scan");
    await enter(user, "9780000000057");
    const notice = await screen.findByTestId("key-rejected");
    expect(notice).toHaveTextContent("TMDB refused the API key. Check it in Settings → Metadata sources.");
    expect(within(notice).getByRole("link", { name: "Settings → Metadata sources" })).toHaveAttribute("href", "/settings#metadata-sources");
    expect(screen.queryByText(/\(401\)/)).not.toBeInTheDocument();
  });

  const disc = resolved({ classification: { ...classification, scheme: "UPC_A", normalized_value: "883929041404" } });
  const tmdbWith = (over: Record<string, unknown>) => {
    const b = settingsBody("https://catalog.example.lan", "database");
    return { body: { ...b, providers: b.providers.map((p) => (p.name === "tmdb" ? { ...p, ...over } : p)) } };
  };

  it("disc advice names a button that exists: Find metadata is on the title's page, reached by Open title under Recent", async () => {
    mockApi({
      ...loggedIn,
      "GET /api/v1/settings": tmdbWith({ enabled: true, credentials_configured: true, credentials_source: "settings", usable: true, reason: null }),
      "POST /api/v1/intake/resolve": disc,
      "POST /api/v1/intake/commit": committed({ work: { id: "w9", type: "FILM", title: "The Dark Knight", metadata_state: "PROVISIONAL", revision: 1, ui_url: "/works/w9" } }),
    });
    const user = userEvent.setup();
    renderApp("/scan");
    await enter(user, "883929041404");
    const note = await screen.findByTestId("disc-barcode-note");
    expect(note).toHaveTextContent("Then use Find metadata on the title's page: Open title under Recent takes you there.");
    expect(note).not.toHaveTextContent(/on its page|switched on/);
    await user.click(screen.getByRole("button", { name: "Create manually" }));
    const form = await screen.findByRole("form", { name: "Confirm add" });
    await user.type(within(form).getByLabelText("Title"), "The Dark Knight");
    await user.click(within(form).getByRole("button", { name: "Add this copy" }));
    const recent = await openRecent(user, 1);
    expect(await within(recent).findByRole("link", { name: "Open title" })).toHaveAttribute("href", "/works/w9");
  });

  it.each([
    ["no key", { enabled: false, credentials_configured: false, usable: false, reason: "not_enabled" }, "add a TMDB key in Settings → Metadata sources"],
    ["a key, switched off", { enabled: false, credentials_configured: true, credentials_source: "settings", usable: false, reason: "not_enabled" }, "switch TMDB on in Settings → Metadata sources"],
  ])("disc advice when TMDB is not usable (%s) says what to do in Settings, with a link", async (_label, over, expected) => {
    mockApi({ ...loggedIn, "GET /api/v1/settings": tmdbWith(over), "POST /api/v1/intake/resolve": disc });
    const user = userEvent.setup();
    renderApp("/scan");
    await enter(user, "883929041404");
    const note = await screen.findByTestId("disc-barcode-note");
    await waitFor(() => expect(note).toHaveTextContent(expected));
    expect(within(note).getByRole("link", { name: "Settings → Metadata sources" })).toHaveAttribute("href", "/settings#metadata-sources");
    expect(note).not.toHaveTextContent("Find metadata");
  });

  it("tells a disc scan to search by title, but not a book scan", async () => {
    const api = mockApi({
      ...loggedIn,
      "POST /api/v1/intake/resolve": resolved({ classification: { ...classification, scheme: "UPC_A", normalized_value: "012345678905" } }),
    });
    const user = userEvent.setup();
    renderApp("/scan");
    await enter(user, "012345678905");
    expect(await screen.findByTestId("disc-barcode-note")).toHaveTextContent("Disc barcodes identify a retail package, not a title");
    expect(screen.getByRole("button", { name: "Create manually" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Skip" }));

    api.set("POST /api/v1/intake/resolve", resolved({}));
    await enter(user, "9780000000057");
    await screen.findByTestId("state-none");
    expect(screen.queryByTestId("disc-barcode-note")).not.toBeInTheDocument();
  });

  it("lists every release when several match and never picks one for you", async () => {
    const api = mockApi({
      ...loggedIn,
      "POST /api/v1/intake/resolve": resolved({ match_status: "KNOWN_RELEASE", needs_review: true, matches: [releaseMatch("r1", "Paperback", 0), releaseMatch("r2", "Hardcover", 0)] }),
      "POST /api/v1/intake/commit": committed(),
    });
    const user = userEvent.setup();
    renderApp("/scan");
    await enter(user, "9780000000026");
    const rows = await screen.findAllByRole("listitem", { name: /^Release / });
    expect(rows).toHaveLength(2);
    expect(screen.getByText(/More than one edition/)).toBeInTheDocument();
    expect(api.callsTo("POST /api/v1/intake/commit")).toHaveLength(0);
    await user.click(within(rows[1]!).getByRole("button", { name: "Add this copy" }));
    const form = await screen.findByRole("form", { name: "Confirm add" });
    await user.click(within(form).getByRole("button", { name: "Add this copy" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/intake/commit")).toHaveLength(1));
    expect((api.callsTo("POST /api/v1/intake/commit")[0]!.body as { release: unknown }).release).toEqual({ mode: "existing", release_id: "r2" });
  });

  it("never commits on decode: a result only resolves until the user confirms", async () => {
    const api = mockApi({
      ...loggedIn,
      "POST /api/v1/intake/resolve": resolved({ match_status: "KNOWN_RELEASE", matches: [releaseMatch("r1", "Paperback", 0)] }),
      "POST /api/v1/intake/commit": committed(),
    });
    const user = userEvent.setup();
    renderApp("/scan");
    await enter(user, "9780000000026");
    await screen.findByTestId("state-known");
    await user.click(screen.getByRole("button", { name: "Add this copy" }));
    await screen.findByRole("form", { name: "Confirm add" });
    expect(api.callsTo("POST /api/v1/intake/commit")).toHaveLength(0);
    expect(screen.getByTestId("added-count")).toHaveTextContent("0");
  });

  it("creates manually with the scanned code, remembers location and format for the next item, counts items", async () => {
    const api = mockApi({ ...loggedIn, "POST /api/v1/intake/resolve": resolved({}), "POST /api/v1/intake/commit": committed() });
    const user = userEvent.setup();
    renderApp("/scan");
    const titles = ["One", "Two", "Three", "Four", "Five"];
    for (const [i, t] of titles.entries()) {
      await enter(user, `978000000000${i}`);
      await user.click(await screen.findByRole("button", { name: "Create manually" }));
      const form = await screen.findByRole("form", { name: "Confirm add" });
      expect(within(form).getByText(/Scanned code/)).toBeInTheDocument();
      await user.type(within(form).getByLabelText("Title"), t);
      if (i === 0) {
        await user.click(within(form).getByRole("button", { name: "Add format" }));
        await user.selectOptions(within(form).getByLabelText("Location"), "L2");
      } else {
        expect(within(form).getByLabelText("Location")).toHaveValue("L2");
        expect(within(form).getByLabelText("Format 1")).toBeInTheDocument();
      }
      await user.click(within(form).getByRole("button", { name: "Add this copy" }));
      await waitFor(() => expect(screen.getByTestId("added-count")).toHaveTextContent(String(i + 1)));
      expect(screen.queryByRole("dialog", { name: "Scan result" })).not.toBeInTheDocument();
      expect(screen.getByTestId("toast")).toHaveTextContent("Added: Fresh Title");
    }
    const commits = api.callsTo("POST /api/v1/intake/commit");
    expect(commits).toHaveLength(5);
    expect(new Set(commits.map((c) => c.headers.get("Idempotency-Key"))).size).toBe(5);
    expect(commits[0]!.body).toMatchObject({
      scan: { raw_code: "9780000000000", accept_invalid: false },
      work: { mode: "new", title: "One" },
      holding: { location_id: "L2" },
    });
    expect(within(await openRecent(user, 5)).getAllByRole("listitem")).toHaveLength(5);
  });

  it("keeps the session list and count across route navigation (sessionStorage)", async () => {
    mockApi({ ...loggedIn, "POST /api/v1/intake/resolve": resolved({}), "POST /api/v1/intake/commit": committed() });
    const user = userEvent.setup();
    const first = renderApp("/scan");
    await enter(user, "9780000000026");
    await user.click(await screen.findByRole("button", { name: "Create manually" }));
    await user.type(await screen.findByLabelText("Title"), "Kept");
    await user.click(screen.getByRole("button", { name: "Add this copy" }));
    await waitFor(() => expect(screen.getByTestId("added-count")).toHaveTextContent("1"));
    first.unmount();
    renderApp("/scan");
    expect(await screen.findByTestId("added-count")).toHaveTextContent("1");
    expect(within(await openRecent(user, 1)).getByText("Fresh Title")).toBeInTheDocument();
  });
});

describe("invalid and unverifiable codes", () => {
  it("shows the expected check digit, offers rescan and an explicit keep as unverified", async () => {
    const api = mockApi({
      ...loggedIn,
      "POST /api/v1/intake/resolve": apiError(400, "INVALID_IDENTIFIER", "The check digit is wrong (expected 6). Rescan the barcode.", { expected_check_digit: "6", warnings: [] }),
      "POST /api/v1/intake/commit": committed(),
    });
    const user = userEvent.setup();
    renderApp("/scan");
    await enter(user, "9780000000020");
    expect(await screen.findByTestId("expected-check-digit")).toHaveTextContent("6");
    // It was typed, not scanned: say to check the number, not to rescan a barcode.
    const panel = screen.getByTestId("state-invalid");
    expect(panel).toHaveTextContent("Check the number you typed against the one printed under the barcode.");
    expect(panel).not.toHaveTextContent("Rescan the barcode");
    expect(screen.getByRole("button", { name: "Rescan" })).toBeInTheDocument();
    expect(api.callsTo("POST /api/v1/intake/commit")).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: "Keep as unverified code" }));
    await user.type(await screen.findByLabelText("Title"), "Odd");
    await user.click(screen.getByRole("button", { name: "Add this copy" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/intake/commit")).toHaveLength(1));
    expect(api.callsTo("POST /api/v1/intake/commit")[0]!.body).toMatchObject({ scan: { accept_invalid: true } });
  });

  it("does not offer to keep a code that is unsupported rather than mis-summed", async () => {
    mockApi({ ...loggedIn, "POST /api/v1/intake/resolve": apiError(400, "INVALID_IDENTIFIER", "Unsupported length.", { warnings: [{ code: "UNSUPPORTED_LENGTH" }] }) });
    const user = userEvent.setup();
    renderApp("/scan");
    await enter(user, "123456");
    expect(await screen.findByTestId("state-invalid")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Keep as unverified code" })).not.toBeInTheDocument();
  });

  it("prompts for the ISBN inside the cover on TRY_INSIDE_ISBN", async () => {
    mockApi({ ...loggedIn, "POST /api/v1/intake/resolve": resolved({ warnings: [{ code: "TRY_INSIDE_ISBN", message: "m", details: {} }] }) });
    const user = userEvent.setup();
    renderApp("/scan");
    await enter(user, "072000000001");
    expect(await screen.findByText("Scan the ISBN barcode inside the cover.")).toBeInTheDocument();
  });
});

describe("commit failures", () => {
  it("drops duplicate actions when the draft changes or validation fails", async () => {
    const route = "POST /api/v1/intake/commit";
    const api = mockApi({ ...loggedIn, "POST /api/v1/intake/resolve": resolved({}), [route]: apiError(409, "POSSIBLE_DUPLICATE", "Duplicate", { matches: [{ release_id: "r7" }] }) });
    const user = userEvent.setup();
    renderApp("/scan");
    await enter(user, "9780000000026");
    await user.click(await screen.findByRole("button", { name: "Create manually" }));
    const title = await screen.findByLabelText("Title");
    await user.type(title, "First");
    const save = screen.getByRole("button", { name: "Add this copy" });
    await user.click(save);
    await screen.findByRole("link", { name: "Open the existing edition" });
    await user.type(title, " edition");
    expect(screen.queryByRole("link", { name: "Open the existing edition" })).not.toBeInTheDocument();
    await user.click(save);
    await screen.findByRole("link", { name: "Open the existing edition" });
    api.set(route, apiError(422, "VALIDATION_FAILED", "Please review the title."));
    await user.click(save);
    await screen.findByText("Please review the title.");
    expect(screen.queryByRole("link", { name: "Open the existing edition" })).not.toBeInTheDocument();
  });

  it("POSSIBLE_DUPLICATE: add a copy to the existing release, or acknowledge a different edition", async () => {
    const dup = apiError(409, "POSSIBLE_DUPLICATE", "Another edition has this code.", { matches: [{ release_id: "r7", owned_count: 1 }] });
    let n = 0;
    const api = mockApi({
      ...loggedIn,
      "POST /api/v1/intake/resolve": resolved({}),
      "POST /api/v1/intake/commit": () => (n++ < 2 ? dup : committed()),
    });
    const user = userEvent.setup();
    renderApp("/scan");
    await enter(user, "9780000000026");
    await user.click(await screen.findByRole("button", { name: "Create manually" }));
    await user.type(await screen.findByLabelText("Title"), "Dup");
    await user.click(screen.getByRole("button", { name: "Add this copy" }));
    const box = await screen.findByTestId("possible-duplicate");
    expect(within(box).getByRole("link", { name: "Open the existing edition" })).toHaveAttribute("href", "/releases/r7");

    await user.click(within(box).getByRole("button", { name: "Add a copy to it instead" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/intake/commit")).toHaveLength(2));
    expect(api.callsTo("POST /api/v1/intake/commit")[1]!.body).toMatchObject({ release: { mode: "existing", release_id: "r7" }, acknowledge_duplicates: false });

    await user.click(await within(await screen.findByTestId("possible-duplicate")).findByRole("button", { name: "It's a different edition" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/intake/commit")).toHaveLength(3));
    expect(api.callsTo("POST /api/v1/intake/commit")[2]!.body).toMatchObject({ acknowledge_duplicates: true, work: { mode: "new" } });
    await waitFor(() => expect(screen.getByTestId("added-count")).toHaveTextContent("1"));
  });

  it("a network failure retries with the same Idempotency-Key and closing preserves the retry", async () => {
    let n = 0;
    const api = mockApi({
      ...loggedIn,
      "POST /api/v1/intake/resolve": resolved({}),
      "POST /api/v1/intake/commit": () => {
        n++;
        if (n <= 2) throw new TypeError("network down");
        return committed();
      },
    });
    const user = userEvent.setup();
    renderApp("/scan");
    await enter(user, "9780000000026");
    await user.click(await screen.findByRole("button", { name: "Create manually" }));
    await user.type(await screen.findByLabelText("Title"), "Flaky");
    await user.click(screen.getByRole("button", { name: "Add this copy" }));
    expect(await screen.findByText(/Could not reach the server/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Add this copy" }));
    await waitFor(() => expect(api.callsTo("POST /api/v1/intake/commit")).toHaveLength(2));
    const [a, b] = api.callsTo("POST /api/v1/intake/commit");
    expect(a!.headers.get("Idempotency-Key")).toBe(b!.headers.get("Idempotency-Key"));

    await screen.findByRole("button", { name: "Save for later" });
    const sheet = screen.getByRole("dialog", { name: "Scan result" });
    await user.click(within(sheet).getByRole("button", { name: "Close" }));
    expect(sheet).not.toBeInTheDocument();
    const list = await openRecent(user, 1);
    expect(within(list).getByText(/Not confirmed/)).toBeInTheDocument();
    await user.click(within(list).getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.getByTestId("added-count")).toHaveTextContent("1"));
    const third = api.callsTo("POST /api/v1/intake/commit")[2]!;
    expect(third.headers.get("Idempotency-Key")).toBe(a!.headers.get("Idempotency-Key"));
  });
});

/* ---- M2 review R2-04 carry-over ---- */

const editorMe = { ...meBody, user: { ...adminUser, role: "editor" }, effective_scopes: ["catalog:read", "catalog:write"] };
const viewerMe = { ...meBody, user: { ...adminUser, role: "viewer" }, effective_scopes: ["catalog:read"] };

describe("R2-04 carry-over", () => {
  it("HoldingPage: move a copy to another release of the same work", async () => {
    const api = mockApi({
      ...loggedIn,
      "GET /api/v1/holdings/h1": { body: holdingView() },
      "GET /api/v1/works/w1": { body: workDetail({ releases: [releaseSummary(), releaseSummary({ id: "r2", label: "Hardcover" })] }) },
      "PATCH /api/v1/holdings/h1": { body: { ...holdingView({ release: { id: "r2", label: "Hardcover" }, revision: 4 }), warnings: [] } },
    });
    const user = userEvent.setup();
    renderApp("/holdings/h1");
    await user.click(await screen.findByRole("button", { name: "Edit copy" }));
    const form = screen.getByRole("form", { name: "Edit copy" });
    await user.selectOptions(await within(form).findByLabelText("Move to another release"), "r2");
    await user.click(within(form).getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(api.callsTo("PATCH /api/v1/holdings/h1")).toHaveLength(1));
    expect(api.callsTo("PATCH /api/v1/holdings/h1")[0]!.body).toEqual({ release_id: "r2" });
  });

  function renderFields(me: unknown) {
    mockApi({ ...loggedIn, "GET /api/v1/reference-data": { body: referenceData({ locations: [] }) }, "GET /api/v1/auth/me": { body: me as object } });
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <AuthProvider>
            <HoldingFields value={emptyHoldingForm} onChange={() => undefined} errors={{}} />
          </AuthProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );
  }

  it("HoldingFields links to Places when there are no locations (editor only)", async () => {
    renderFields(editorMe);
    expect(await screen.findByRole("link", { name: "Add one under Places" })).toHaveAttribute("href", "/places");
  });

  it("HoldingFields hides the Places link from a viewer", async () => {
    renderFields(viewerMe);
    await screen.findByText(/No locations yet/);
    expect(screen.queryByRole("link", { name: "Add one under Places" })).not.toBeInTheDocument();
  });

  it("Places notes when only part of the list is shown", async () => {
    const loc = (i: number) => ({ id: `L${i}`, name: `Shelf ${i}`, parent_id: null, depth: 1, holding_count: 0, child_count: 0, total_holding_count: 0 });
    mockApi({
      ...loggedIn,
      "GET /api/v1/auth/me": { body: editorMe },
      "GET /api/v1/locations": { body: { items: [loc(1), loc(2)], total: 7, limit: 2, offset: 0 } },
    });
    renderApp("/places");
    expect(await screen.findByText("Showing 2 of 7")).toBeInTheDocument();
  });
});
