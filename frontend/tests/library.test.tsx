import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, useNavigate } from "react-router";
import { App } from "@/app/App";
import { queryKeys } from "@/lib/api/query-keys";
import { applyFilterChange, WorkCard } from "@/features/library/LibraryPage";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";
import { apiError, loggedIn, meBody, mockApi, renderApp } from "./helpers";
import { holdingView, page, workDetail, workSummary } from "./fixtures";

const searchRoute = "GET /api/v1/search";
const withProfiles = {
  ...loggedIn,
  "GET /api/v1/auth/me": {
    body: {
      ...meBody,
      effective_scopes: [...meBody.effective_scopes, "activity:read"],
      profiles: [
        { person_id: "p2", display_name: "Ben", permission: "edit" },
        { person_id: "p1", display_name: "Ada", permission: "view" },
      ],
    },
  },
};

describe("library search", () => {
  afterEach(() => localStorage.removeItem("slipcase.display.v1"));

  it("restores all facets, search, sort, and view while the sheet stays open on Back and Forward", async () => {
    const api = mockApi({ ...withProfiles, [searchRoute]: { body: page([]) } });
    const user = userEvent.setup();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
    const routes = [
      "/library?q=First&type=FILM&format=DVD&owned=true&ownership_kind=PHYSICAL&location_id=L2&creator=Ada&identifier=111&year_from=1900&year_to=1910&missing=identifiers&sort=-year&offset=50&view=list",
      "/library?q=Second&type=BOOK&owned_formats_only=PAPERBACK&ownership_kind=OWNED_FILE&digital_provider_id=P1&metadata_state=VERIFIED&series_id=s1&activity_person_id=p2&activity_state=COMPLETED&creator=Bea&identifier=222&year_from=2000&year_to=2010&sort=relevance&view=table",
    ];
    function History() {
      const navigate = useNavigate();
      return <><button onClick={() => void navigate(-1)}>Back</button><button onClick={() => void navigate(1)}>Forward</button></>;
    }
    render(<QueryClientProvider client={client}><MemoryRouter initialEntries={routes}><History /><App /></MemoryRouter></QueryClientProvider>);
    const search = await screen.findByRole("searchbox", { name: "Search the library" });
    expect(search).toHaveValue("Second");
    await user.click(screen.getByRole("button", { name: /^Filters/ }));
    const sheet = within(screen.getByRole("dialog", { name: "Filter and sort" }));
    expect(sheet.getByLabelText("Creator")).toHaveValue("Bea");
    for (const [button, route] of [["Back", routes[0]!], ["Forward", routes[1]!]] as const) {
      await user.click(screen.getByRole("button", { name: button }));
      const expected = new URL(route, "http://localhost").searchParams;
      expect(search).toHaveValue(expected.get("q"));
      for (const [label, key] of [
        ["Type", "type"], ["Creator", "creator"], ["Identifier (barcode, ISBN, ID)", "identifier"],
        ["Year from", "year_from"], ["Year to", "year_to"], ["Sort by", "sort"], ["Location", "location_id"],
        ["Digital provider", "digital_provider_id"], ["Series", "series_id"], ["Ownership", "owned"],
        ["Kind of copy", "ownership_kind"], ["How well known", "metadata_state"], ["Activity of", "activity_person_id"],
      ]) {
        expect(sheet.getByLabelText(label!)).toHaveValue(expected.get(key!) ?? "");
      }
      if (button === "Back") {
        expect(within(sheet.getByRole("group", { name: "Has an edition in format" })).getByLabelText("DVD")).toBeChecked();
        expect(sheet.getByLabelText("Identifiers")).toBeChecked();
        expect(sheet.queryByLabelText("Their status")).not.toBeInTheDocument();
        expect(screen.getByRole("button", { name: "List", pressed: true })).toBeInTheDocument();
      } else {
        expect(within(sheet.getByRole("group", { name: "Owned only in format" })).getByLabelText("Paperback")).toBeChecked();
        expect(sheet.getByLabelText("Identifiers")).not.toBeChecked();
        expect(sheet.getByLabelText("Their status")).toHaveValue("COMPLETED");
        expect(screen.getByRole("button", { name: "Table", pressed: true })).toBeInTheDocument();
      }
      expected.delete("view");
      expected.set("limit", "50");
      if (!expected.has("offset")) expected.set("offset", "0");
      await waitFor(() => {
        const latest = api.callsTo(searchRoute).at(-1)!.query;
        expect(Object.fromEntries(latest)).toEqual(Object.fromEntries(expected));
      });
    }
  });

  it("toggles quick filters, resolves ownership conflicts, and clears quick facets in one tap", async () => {
    const api = mockApi({ ...withProfiles, [searchRoute]: { body: page([workSummary()]) } });
    const user = userEvent.setup();
    renderApp("/library?creator=Ada&location_id=L2&owned_formats_only=DVD");
    const rail = within(await screen.findByRole("group", { name: "Quick filters" }));
    const chip = (name: string) => rail.getByRole("button", { name });
    expect(chip("All")).toHaveAttribute("aria-pressed", "true");

    for (const [label, key, value] of [
      ["Books", "type", "BOOK"], ["Films", "type", "FILM"], ["TV", "type", "TV_SERIES"],
      ["Owned", "owned", "true"], ["Not owned", "owned", "false"],
      ["Needs check", "metadata_state", "NEEDS_VERIFICATION"], ["In progress", "activity_state", "READING,WATCHING"],
    ]) {
      await user.click(chip(label!));
      expect(chip(label!)).toHaveAttribute("aria-pressed", "true");
      await waitFor(() => expect(api.callsTo(searchRoute).at(-1)?.query.get(key!)).toBe(value));
    }
    const filtered = api.callsTo(searchRoute).at(-1)!.query;
    expect(filtered.get("activity_person_id")).toBe("p1");
    expect(filtered.has("location_id")).toBe(false);
    expect(filtered.has("owned_formats_only")).toBe(false);

    await user.click(chip("TV"));
    expect(chip("TV")).toHaveAttribute("aria-pressed", "false");
    await user.click(chip("All"));
    expect(chip("All")).toHaveAttribute("aria-pressed", "true");
    await waitFor(() => expect(Object.fromEntries(api.callsTo(searchRoute).at(-1)!.query)).toEqual({ creator: "Ada", limit: "50", offset: "0" }));
  });

  it("shows deep filter pills and removes one without clearing the others", async () => {
    const api = mockApi({ ...loggedIn, [searchRoute]: { body: page([]) } });
    const user = userEvent.setup();
    renderApp("/library?type=FILM&location_id=L2&creator=Ada&sort=-year");
    expect(await screen.findByText("0 works")).toHaveAttribute("aria-live", "polite");
    const pills = within(screen.getByRole("group", { name: "Active filters" }));
    expect(pills.getAllByRole("button")).toHaveLength(3);
    expect(screen.queryByRole("button", { name: "In progress" })).not.toBeInTheDocument();
    await user.click(pills.getByRole("button", { name: "Remove Location: Office › Bookcase 1 filter" }));
    await waitFor(() => expect(Object.fromEntries(api.callsTo(searchRoute).at(-1)!.query)).toEqual({
      type: "FILM", creator: "Ada", sort: "-year", limit: "50", offset: "0",
    }));
    expect(pills.getByRole("button", { name: "Remove Sort: Newest first filter" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Clear all" }));
    expect(screen.queryByRole("group", { name: "Active filters" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "All", pressed: true })).toBeInTheDocument();
  });

  it("keeps sheet edits on close, and clears filters without changing the selected view", async () => {
    const api = mockApi({ ...loggedIn, [searchRoute]: { body: page([workSummary()]) } });
    const user = userEvent.setup();
    renderApp("/library?view=table");
    const opener = await screen.findByRole("button", { name: "Filters" });
    expect(opener).toHaveAttribute("aria-haspopup", "dialog");
    expect(screen.queryByRole("dialog", { name: "Filter and sort" })).not.toBeInTheDocument();
    await user.click(opener);
    const dialog = screen.getByRole("dialog", { name: "Filter and sort" });
    const sheet = within(dialog);
    await user.selectOptions(sheet.getByLabelText("Type"), "FILM");
    await user.selectOptions(sheet.getByLabelText("Sort by"), "-year");
    await user.click(await sheet.findByRole("button", { name: "Show 1 work" }));
    expect(dialog).not.toBeInTheDocument();
    expect(opener).toHaveFocus();
    expect(opener).toHaveAccessibleName(/2 active/);
    await user.click(opener);
    const reopened = within(screen.getByRole("dialog", { name: "Filter and sort" }));
    expect(reopened.getByLabelText("Type")).toHaveValue("FILM");
    expect(reopened.getByLabelText("Sort by")).toHaveValue("-year");
    await user.click(reopened.getByRole("button", { name: "Clear filters" }));
    expect(reopened.getByLabelText("Type")).toHaveValue("");
    expect(reopened.getByLabelText("Sort by")).toHaveValue("title");
    await waitFor(() => expect(Object.fromEntries(api.callsTo(searchRoute).at(-1)!.query)).toEqual({ limit: "50", offset: "0" }));
    await user.click(await reopened.findByRole("button", { name: "Show 1 work" }));
    expect(screen.getByRole("table", { name: "Works" })).toBeInTheDocument();
  });

  it("switches between Cozy, Compact, List and Table and persists the view preference", async () => {
    const user = userEvent.setup();
    const api = mockApi({ ...loggedIn, [searchRoute]: { body: page([workSummary()]) } });
    localStorage.setItem("slipcase.display.v1", JSON.stringify({ libraryView: "list" }));
    const app = renderApp("/library?creator=Mira&offset=50");
    const list = await screen.findByRole("list", { name: "Works" });
    expect(list).toHaveClass("flex-col");
    expect(screen.getByRole("button", { name: "List", pressed: true })).toBeInTheDocument();
    const switcher = within(screen.getByRole("group", { name: "View" }));
    for (const [label, layout] of [["Cozy", "grid-cols-2"], ["Compact", "grid-cols-3"], ["List", "flex-col"]] as const) {
      await user.click(switcher.getByRole("button", { name: label }));
      expect(switcher.getByRole("button", { name: label, pressed: true })).toBeInTheDocument();
      expect(screen.getByRole("list", { name: "Works" })).toHaveClass(layout);
      expect(screen.getByRole("link", { name: /The Lantern Keeper/ })).toHaveAttribute("href", "/works/w1");
    }

    await user.click(switcher.getByRole("button", { name: "Table" }));
    expect(switcher.getByRole("button", { name: "Table", pressed: true })).toBeInTheDocument();
    expect(screen.getByRole("table", { name: "Works" })).toBeInTheDocument();
    expect(JSON.parse(localStorage.getItem("slipcase.display.v1")!).libraryView).toBe("table");
    expect(Object.fromEntries(api.callsTo(searchRoute).at(-1)!.query)).toEqual({ creator: "Mira", limit: "50", offset: "50" });

    app.unmount();
    renderApp("/library?view=grid");
    expect(await screen.findByRole("list", { name: "Works" })).toHaveClass("grid-cols-2");
    expect(screen.getByRole("button", { name: "Cozy", pressed: true })).toBeInTheDocument();
  });

  it("keeps the card and URL filter helper available to callers", () => {
    const params = new URLSearchParams("location_id=L2&offset=50&view=compact");
    expect(applyFilterChange(params, { owned: "false" }).toString()).toBe("view=compact&owned=false");
    render(
      <MemoryRouter>
        <ul><WorkCard work={workSummary({ owned_holding_count: 0, metadata_state: "PROVISIONAL" })} names={new Map()} /></ul>
      </MemoryRouter>,
    );
    const link = screen.getByRole("link", { name: /The Lantern Keeper/ });
    expect(link).toHaveAttribute("href", "/works/w1");
    expect(link).toHaveAccessibleName(/Not owned.*Provisional/);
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

    const work = await screen.findByRole("link", { name: /The Lantern Keeper/ });
    expect(work).toHaveAccessibleName(/Owned: 3.*Mira Example/);

    await user.type(screen.getByRole("searchbox", { name: "Search the library" }), "lantern");
    expect(await screen.findByRole("link", { name: /Found: lantern/ })).toBeInTheDocument();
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
    await user.click(screen.getByRole("button", { name: /^Edition & series details/ }));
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

  it("discloses edition, identifiers and copy details independently and keeps their values", async () => {
    mockApi(loggedIn);
    const user = userEvent.setup();
    renderApp("/add");
    const edition = await screen.findByRole("button", { name: /^Edition & series details/ });
    const ids = screen.getByRole("button", { name: /^Barcodes & IDs/ });
    const details = screen.getByRole("button", { name: "Owner, dates & purchase" });
    for (const trigger of [edition, ids, details]) expect(trigger).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByLabelText("Owner")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Location")).toBeVisible();

    await user.click(ids);
    await user.click(screen.getByRole("button", { name: "Add barcode or ID" }));
    await user.type(screen.getByLabelText("Identifier 1 code"), "9780000000026");
    await user.click(ids);
    expect(ids).toHaveTextContent("1 code entered");
    expect(screen.queryByLabelText("Identifier 1 code")).not.toBeInTheDocument();
    await user.click(ids);
    expect(screen.getByLabelText("Identifier 1 code")).toHaveValue("9780000000026");
    await user.click(details);
    expect(screen.getByLabelText("Owner")).toBeVisible();
    await user.selectOptions(screen.getByLabelText("Type"), "TV_SERIES");
    expect(edition).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("button", { name: "Add season" })).toBeVisible();
    await user.click(edition);
    expect(screen.queryByRole("button", { name: "Add season" })).not.toBeInTheDocument();
  });

  it("opens collapsed sections with 422 errors and focuses the first invalid field", async () => {
    mockApi({
      ...loggedIn,
      "POST /api/v1/catalog-entries": apiError(422, "VALIDATION_FAILED", "Invalid", {
        errors: [
          { loc: ["body", "release", "edition_name"], code: "invalid", message: "Review the edition name." },
          { loc: ["body", "holding", "notes"], code: "invalid", message: "Review the copy notes." },
        ],
      }),
    });
    const user = userEvent.setup();
    renderApp("/add");
    await user.type(await screen.findByLabelText("Title"), "Dune");
    expect(screen.queryByLabelText("Edition")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save" }));
    const edition = await screen.findByLabelText("Edition");
    expect(edition).toHaveAccessibleDescription("Review the edition name.");
    expect(edition).toHaveFocus();
    expect(screen.getByLabelText("Notes")).toHaveAccessibleDescription("Review the copy notes.");
    expect(screen.getByRole("button", { name: /^Barcodes & IDs/ })).toHaveAttribute("aria-expanded", "false");
  });

  it("toggles common formats in the existing editor and keeps quantities on other rows", async () => {
    const api = mockApi({ ...loggedIn, "POST /api/v1/catalog-entries": created });
    const user = userEvent.setup();
    renderApp("/add");
    const paperback = await screen.findByRole("button", { name: "Paperback" });
    const hardcover = screen.getByRole("button", { name: "Hardcover" });
    await user.click(paperback);
    await user.click(hardcover);
    await user.type(screen.getByLabelText("Format 2 quantity"), "3");
    expect(paperback).toHaveAttribute("aria-pressed", "true");
    await user.click(paperback);
    expect(paperback).toHaveAttribute("aria-pressed", "false");
    expect(screen.getByLabelText("Format 1")).toHaveValue("HARDCOVER");
    expect(screen.getByLabelText("Format 1 quantity")).toHaveValue("3");
    expect(screen.queryByLabelText("Format 2")).not.toBeInTheDocument();
    await user.type(screen.getByLabelText("Title"), "Dune");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await screen.findByRole("heading", { name: "Added" });
    expect(api.callsTo("POST /api/v1/catalog-entries")[0]!.body).toMatchObject({
      release: { formats: [{ code: "HARDCOVER", quantity: 3 }] },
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
    expect(screen.getByRole("list", { name: "Creators" })).toHaveTextContent("Mira Example");
    const summary = screen.getByRole("region", { name: "Ownership and shelves" });
    expect(within(summary).getByText("Office › Bookcase 1")).toBeVisible();
    await userEvent.click(within(summary).getByRole("button", { name: "View editions" }));
    expect(screen.getByRole("tab", { name: "Editions 1" })).toHaveAttribute("aria-selected", "true");
    expect(screen.queryByRole("region", { name: "Ownership and shelves" })).not.toBeInTheDocument();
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
    const { qc } = renderApp("/works/w1");

    await user.click(await screen.findByRole("button", { name: "Edit work" }));
    const form = within(screen.getByRole("dialog", { name: "Edit work" })).getByRole("form", { name: "Edit work" });
    const title = within(form).getByLabelText("Title");
    await user.clear(title);
    await user.type(title, "The Lantern Keeper (2nd ed.)");
    api.set("GET /api/v1/works/w1", { body: workDetail({ revision: 3, title: "Newer title" }) });
    await act(() => qc.invalidateQueries({ queryKey: queryKeys.work.detail("w1") }));
    expect(title).toHaveValue("The Lantern Keeper (2nd ed.)");
    await user.click(within(form).getByRole("button", { name: "Save changes" }));

    expect(await screen.findByText(/changed elsewhere/i)).toBeInTheDocument();
    expect(within(form).getByRole("button", { name: "Reload latest" })).toHaveFocus();
    const patch = api.callsTo("PATCH /api/v1/works/w1")[0]!;
    expect(patch.headers.get("Idempotency-Key")).toBeTruthy();
    expect(patch.headers.get("If-Match")).toBe('"2"');
    expect(patch.headers.get("X-CSRF-Token")).toBe("csrf-abc");
    expect(patch.body).toEqual({ title: "The Lantern Keeper (2nd ed.)" });

    // The edit stays on screen (never a silent merge); Reload refetches the work.
    expect(within(form).getByLabelText("Title")).toHaveValue("The Lantern Keeper (2nd ed.)");
    const before = api.callsTo("GET /api/v1/works/w1").length;
    await user.click(screen.getByRole("button", { name: "Reload latest" }));
    await waitFor(() => expect(api.callsTo("GET /api/v1/works/w1").length).toBeGreaterThan(before));
    expect(await within(screen.getByRole("dialog", { name: "Edit work" })).findByDisplayValue("Newer title")).toBeVisible();
  });

  it("treats 428 PRECONDITION_REQUIRED like a stale revision (reload prompt)", async () => {
    mockApi({
      ...routes,
      "PATCH /api/v1/works/w1": apiError(428, "PRECONDITION_REQUIRED", "Updating a work needs its current revision.", { current_revision: 2 }),
    });
    const user = userEvent.setup();
    renderApp("/works/w1");
    await user.click(await screen.findByRole("button", { name: "Edit work" }));
    const form = within(screen.getByRole("dialog", { name: "Edit work" })).getByRole("form", { name: "Edit work" });
    await user.type(within(form).getByLabelText("Title"), "!");
    await user.click(within(form).getByRole("button", { name: "Save changes" }));
    expect(await screen.findByText(/changed elsewhere/i)).toBeInTheDocument();
  });

  it("replaces creators as a whole set only when they changed", async () => {
    const api = mockApi({ ...routes, "PATCH /api/v1/works/w1": { body: { ...workDetail(), revision: 3, warnings: [] } } });
    const user = userEvent.setup();
    renderApp("/works/w1");
    await user.click(await screen.findByRole("button", { name: "Edit work" }));
    const form = within(screen.getByRole("dialog", { name: "Edit work" })).getByRole("form", { name: "Edit work" });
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

    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Edit copy" })).not.toBeInTheDocument());
    expect(screen.getByRole("button", { name: "Edit copy" })).toHaveFocus();
    expect(api.callsTo("PATCH /api/v1/holdings/h1")).toHaveLength(1);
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
    await userEvent.click(screen.getByRole("tab", { name: "Photos 0" }));
    expect(screen.getByRole("tabpanel", { name: "Photos 0" })).toBeVisible();
    expect(screen.queryByRole("link", { name: "Office › Bookcase 1" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("tab", { name: "Details" }));
    expect(screen.getByRole("tabpanel", { name: "Details" })).toBeVisible();
  });
});
