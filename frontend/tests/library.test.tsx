import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, useNavigate } from "react-router";
import { App } from "@/app/App";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { apiError, loggedIn, mockApi, renderApp } from "./helpers";
import { holdingView, page, workDetail, workSummary } from "./fixtures";

describe("library search", () => {
  it("restores the search fields and request when navigating Back and Forward", async () => {
    const api = mockApi({ ...loggedIn, "GET /api/v1/search": { body: page([]) } });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
    const routes = [
      "/library?q=First&creator=Ada&identifier=111&year_from=1900&year_to=1910",
      "/library?q=Second&creator=Bea&identifier=222&year_from=2000&year_to=2010",
    ];
    function History() {
      const navigate = useNavigate();
      return <><button onClick={() => void navigate(-1)}>Back</button><button onClick={() => void navigate(1)}>Forward</button></>;
    }
    render(<QueryClientProvider client={client}><MemoryRouter initialEntries={routes}><History /><App /></MemoryRouter></QueryClientProvider>);
    const search = await screen.findByRole("searchbox", { name: "Search the library" });
    expect(search).toHaveValue("Second");
    for (const [button, route] of [["Back", routes[0]!], ["Forward", routes[1]!]] as const) {
      await userEvent.click(screen.getByRole("button", { name: button }));
      const expected = new URL(route, "http://localhost").searchParams;
      expect(search).toHaveValue(expected.get("q"));
      expect(screen.getByLabelText("Creator")).toHaveValue(expected.get("creator"));
      expect(screen.getByLabelText(/Identifier \(barcode/)).toHaveValue(expected.get("identifier"));
      expect(screen.getByLabelText("Year from")).toHaveValue(expected.get("year_from"));
      expect(screen.getByLabelText("Year to")).toHaveValue(expected.get("year_to"));
      await waitFor(() => {
        const latest = api.callsTo("GET /api/v1/search").at(-1)?.query;
        for (const [name, value] of expected) expect(latest?.get(name)).toBe(value);
      });
    }
  });

  it("lists works, then renders search results for a query", async () => {
    const api = mockApi({
      ...loggedIn,
      "GET /api/v1/search": (c) => ({
        body: page([workSummary(c.query.get("q") ? { id: "w9", title: `Found: ${c.query.get("q")}`, matched_on: ["title", "creators"] } : {})]),
      }),
    });
    const user = userEvent.setup();
    renderApp("/library");

    expect(await screen.findByText("The Lantern Keeper")).toBeInTheDocument();
    expect(screen.getByText(/Owned: 3/)).toBeInTheDocument();
    expect(screen.getByText(/Mira Example/)).toBeInTheDocument();

    await user.type(screen.getByRole("searchbox", { name: "Search the library" }), "lantern");
    expect(await screen.findByText("Found: lantern")).toBeInTheDocument();
    expect(screen.getByText("Matched on title, creators")).toBeInTheDocument();
    const call = api.callsTo("GET /api/v1/search").at(-1)!;
    expect(call.query.get("q")).toBe("lantern");
  });
});

describe("manual add", () => {
  const created = {
    status: 201,
    body: {
      work: { id: "w1", type: "BOOK", title: "Dune", metadata_state: "PROVISIONAL", revision: 1, ui_url: "/works/w1" },
      additional_works: [],
      release: { id: "r1", label: "Paperback", metadata_state: "PROVISIONAL", revision: 1, ui_url: "/releases/r1" },
      holding: { id: "h1", ownership_kind: "PHYSICAL", status: "OWNED", revision: 1, ui_url: "/holdings/h1" },
      created: { work: true, release: true, holding: true, additional_works: [] },
      warnings: [{ code: "POSSIBLE_DUPLICATE_WORK", message: "A work called Dune may already exist.", details: {} }],
    },
  };

  it("drops duplicate actions when the draft changes or validation fails", async () => {
    const route = "POST /api/v1/catalog-entries";
    const api = mockApi({ ...loggedIn, [route]: apiError(409, "POSSIBLE_DUPLICATE", "Duplicate", { matches: [{ release_id: "r7" }] }) });
    const user = userEvent.setup();
    renderApp("/add");
    const title = await screen.findByLabelText("Title");
    await user.type(title, "First");
    const save = screen.getByRole("button", { name: "Save" });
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

  it("creates an entry with creators, formats and a location, sends CSRF + Idempotency-Key, and shows warnings", async () => {
    const api = mockApi({ ...loggedIn, "POST /api/v1/catalog-entries": created });
    const user = userEvent.setup();
    renderApp("/add");

    await user.type(await screen.findByLabelText("Title"), "Dune");
    await user.type(screen.getByLabelText(/Year first published/), "1965");
    await user.click(screen.getByRole("button", { name: "Add creator" }));
    await user.type(screen.getByLabelText("Creator 1 name"), "Frank Herbert");
    await user.click(screen.getByRole("button", { name: "Add format" }));
    await user.selectOptions(await screen.findByLabelText("Format 1"), "PAPERBACK");
    await user.selectOptions(screen.getByLabelText("Condition"), "GOOD");
    await user.selectOptions(await screen.findByLabelText("Location"), "L2");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByRole("heading", { name: "Added" })).toBeInTheDocument();
    expect(screen.getByText(/may already exist/)).toBeInTheDocument();

    const post = api.callsTo("POST /api/v1/catalog-entries")[0]!;
    expect(post.headers.get("X-CSRF-Token")).toBe("csrf-abc");
    expect(post.headers.get("Idempotency-Key")).toMatch(/^[0-9a-f-]{36}$/);
    expect(post.body).toEqual({
      acknowledge_duplicates: false,
      work: {
        mode: "new", metadata_state: "PROVISIONAL", type: "BOOK", title: "Dune", original_year: 1965,
        creators: [{ name: "Frank Herbert", role: "AUTHOR", role_detail: null }],
      },
      release: {
        mode: "new", content_role: "MAIN", metadata_state: "PROVISIONAL",
        formats: [{ code: "PAPERBACK", quantity: null, description: null, technical_notes: null }],
      },
      holding: { ownership_kind: "PHYSICAL", status: "OWNED", condition: "GOOD", location_id: "L2" },
    });
  });

  it("shows field-level 422 errors next to the fields", async () => {
    mockApi({
      ...loggedIn,
      "POST /api/v1/catalog-entries": apiError(422, "VALIDATION_FAILED", "Invalid", {
        errors: [
          { loc: ["body", "work", "title"], code: "string_too_short", message: "Title must not be empty." },
          { loc: ["body", "holding", "condition"], code: "condition_requires_physical", message: "Condition does not apply." },
        ],
      }),
    });
    const user = userEvent.setup();
    renderApp("/add");
    await user.type(await screen.findByLabelText("Title"), " ");
    await user.click(screen.getByRole("button", { name: "Save" }));

    const title = screen.getByLabelText("Title");
    await waitFor(() => expect(title).toHaveAttribute("aria-invalid", "true"));
    expect(screen.getByText("Title must not be empty.")).toBeInTheDocument();
    expect(screen.getByText("Condition does not apply.")).toBeInTheDocument();
  });
});

describe("work detail", () => {
  const routes = {
    ...loggedIn,
    "GET /api/v1/works/w1": { body: workDetail() },
  };

  it("renders holdings from WorkDetail.holdings without per-release or per-holding fetches", async () => {
    const api = mockApi(routes);
    renderApp("/works/w1");

    expect(await screen.findByRole("heading", { name: "The Lantern Keeper" })).toBeInTheDocument();
    expect(screen.getByText("Mira Example")).toBeInTheDocument();
    const release = screen.getByRole("region", { name: "Release: Paperback" });
    expect(within(release).getByText(/Physical copy · Owned · Condition: Good/)).toBeInTheDocument();
    expect(within(release).getByRole("link", { name: "Office › Bookcase 1" })).toHaveAttribute("href", "/locations/L2");
    expect(within(release).getByRole("link", { name: /Edit copy/ })).toHaveAttribute("href", "/holdings/h1");

    const gets = api.calls.map((c) => `${c.method} ${c.path}`);
    expect(gets).not.toContain("GET /api/v1/releases/r1");
    expect(gets).not.toContain("GET /api/v1/holdings/h1");
  });

  it("shows the TV season summary label without claiming completeness", async () => {
    mockApi({
      ...loggedIn,
      "GET /api/v1/works/w1": {
        body: workDetail({
          type: "TV_SERIES",
          season_summary: {
            seasons: [{ season_number: 0, label: "Specials", best_status: "PARTIAL", verified: false, releases: [{ release_id: "r1", coverage_status: "PARTIAL", verified: false, episode_subset: null }] }],
            owned_release_count: 1,
            releases_not_fully_listed: ["r1"],
            label: "Specials represented in owned releases; 1 owned release with seasons not fully listed",
          },
        }),
      },
    });
    renderApp("/works/w1");
    const section = await screen.findByRole("region", { name: "Season coverage" });
    expect(within(section).getByText(/1 owned release with seasons not fully listed/)).toBeInTheDocument();
    expect(within(section).getByText("Specials")).toBeInTheDocument();
  });

  it("patches with If-Match and revision, and shows the reload prompt on a stale revision", async () => {
    const api = mockApi({
      ...routes,
      "PATCH /api/v1/works/w1": apiError(409, "REVISION_CONFLICT", "Work was modified by another actor.", { current_revision: 3 }),
    });
    const user = userEvent.setup();
    renderApp("/works/w1");

    await user.click(await screen.findByRole("button", { name: "Edit work" }));
    const form = screen.getByRole("form", { name: "Edit work" });
    const title = within(form).getByLabelText("Title");
    await user.clear(title);
    await user.type(title, "The Lantern Keeper (2nd ed.)");
    await user.click(within(form).getByRole("button", { name: "Save changes" }));

    expect(await screen.findByText(/changed elsewhere/i)).toBeInTheDocument();
    const patch = api.callsTo("PATCH /api/v1/works/w1")[0]!;
    expect(patch.headers.get("If-Match")).toBe('"2"');
    expect(patch.headers.get("X-CSRF-Token")).toBe("csrf-abc");
    expect(patch.body).toEqual({ title: "The Lantern Keeper (2nd ed.)" });

    // The edit stays on screen (never a silent merge); Reload refetches the work.
    expect(within(form).getByLabelText("Title")).toHaveValue("The Lantern Keeper (2nd ed.)");
    const before = api.callsTo("GET /api/v1/works/w1").length;
    await user.click(screen.getByRole("button", { name: "Reload latest" }));
    await waitFor(() => expect(api.callsTo("GET /api/v1/works/w1").length).toBeGreaterThan(before));
  });

  it("treats 428 PRECONDITION_REQUIRED like a stale revision (reload prompt)", async () => {
    mockApi({
      ...routes,
      "PATCH /api/v1/works/w1": apiError(428, "PRECONDITION_REQUIRED", "Updating a work needs its current revision.", { current_revision: 2 }),
    });
    const user = userEvent.setup();
    renderApp("/works/w1");
    await user.click(await screen.findByRole("button", { name: "Edit work" }));
    const form = screen.getByRole("form", { name: "Edit work" });
    await user.type(within(form).getByLabelText("Title"), "!");
    await user.click(within(form).getByRole("button", { name: "Save changes" }));
    expect(await screen.findByText(/changed elsewhere/i)).toBeInTheDocument();
  });

  it("replaces creators as a whole set only when they changed", async () => {
    const api = mockApi({ ...routes, "PATCH /api/v1/works/w1": { body: { ...workDetail(), revision: 3, warnings: [] } } });
    const user = userEvent.setup();
    renderApp("/works/w1");
    await user.click(await screen.findByRole("button", { name: "Edit work" }));
    const form = screen.getByRole("form", { name: "Edit work" });
    await user.click(within(form).getByRole("button", { name: "Add creator" }));
    await user.type(within(form).getByLabelText("Creator 2 name"), "Ben Example");
    await user.selectOptions(within(form).getByLabelText("Creator 2 role"), "ILLUSTRATOR");
    await user.click(within(form).getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(api.callsTo("PATCH /api/v1/works/w1")).toHaveLength(1));
    expect(api.callsTo("PATCH /api/v1/works/w1")[0]!.body).toEqual({
      creators: [
        { name: "Mira Example", role: "AUTHOR", role_detail: null },
        { name: "Ben Example", role: "ILLUSTRATOR", role_detail: null },
      ],
    });
  });
});

describe("holding page", () => {
  it("edits a holding with its own revision and sends only the changed fields", async () => {
    const api = mockApi({
      ...loggedIn,
      "GET /api/v1/holdings/h1": { body: holdingView() },
      "PATCH /api/v1/holdings/h1": { body: { ...holdingView({ condition: "FAIR", revision: 4 }), warnings: [] } },
    });
    const user = userEvent.setup();
    renderApp("/holdings/h1");

    await user.click(await screen.findByRole("button", { name: "Edit copy" }));
    await user.selectOptions(screen.getByLabelText("Condition"), "FAIR");
    await user.click(screen.getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(api.callsTo("PATCH /api/v1/holdings/h1")).toHaveLength(1));
    const patch = api.callsTo("PATCH /api/v1/holdings/h1")[0]!;
    expect(patch.headers.get("If-Match")).toBe('"3"');
    expect(patch.body).toEqual({ condition: "FAIR" });
  });

  it("shows every attribute of a copy, including location path, price and owner", async () => {
    mockApi({
      ...loggedIn,
      "GET /api/v1/holdings/h1": {
        body: holdingView({ owner_person: { id: "p1", display_name: "Ada" }, acquired_on: "2026-10-01", purchase_amount_minor: 1899, currency_code: "USD" }),
      },
    });
    renderApp("/holdings/h1");
    expect(await screen.findByRole("link", { name: "Office › Bookcase 1" })).toHaveAttribute("href", "/locations/L2");
    expect(screen.getByText("18.99 USD")).toBeInTheDocument();
    expect(screen.getByText("Ada")).toBeInTheDocument();
    expect(screen.getByText("2026-10-01")).toBeInTheDocument();
    expect(screen.getByText("Good")).toBeInTheDocument();
  });
});
